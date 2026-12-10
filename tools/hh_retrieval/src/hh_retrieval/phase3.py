from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.request import Request

from .bootstrap import SessionInputError, SessionMaterial, parse_session_input
from .contracts import FailureKind, PageCompletion, ParsedSearchPage, SearchRequest, TransportResponse
from .phase1 import (
    DEFAULT_TIMEOUT_SECONDS,
    Phase1InputError,
    _build_cookie_header,
    _build_validation_opener,
    _load_local_secret,
    _validate_timeout,
    _validated_material_host,
    _validated_request_headers,
)
from .phase2 import MAX_RAW_HTML_BYTES, _is_hh_search_url, parse_search_response
from .runtime import LiveNetworkDenied, RuntimePolicy, require_live_hh_allowed

DEFAULT_INTER_REQUEST_DELAY_SECONDS = 2.0
MIN_INTER_REQUEST_DELAY_SECONDS = 2.0
MAX_INTER_REQUEST_DELAY_SECONDS = 30.0
DEFAULT_TRANSIENT_RETRIES = 1
MAX_TRANSIENT_RETRIES = 1
PHASE3_PAGE_COUNT = 3
MAX_SMOKE_OVERLAP_RATIO = 0.50
TRANSIENT_HTTP_STATUSES = frozenset({500, 502, 503, 504})
CIRCUIT_TRIP_FAILURES = frozenset(
    {
        FailureKind.SESSION_EXPIRED,
        FailureKind.SESSION_INVALID,
        FailureKind.SESSION_CHALLENGED,
        FailureKind.RATE_LIMITED,
    }
)
_SAFE_METADATA_ID_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)


class Phase3SmokeState(str, Enum):
    PASS = "PHASE3_SMOKE_PASS"
    FAILED = "PHASE3_SMOKE_FAILED"


class Phase3InputError(ValueError):
    """Raised when the Phase 3 local runner receives unsafe or invalid input."""


class HTTPResponse(Protocol):
    status: int

    def read(self, size: int = -1) -> bytes: ...

    def geturl(self) -> str: ...

    def close(self) -> None: ...


class HTTPTransport(Protocol):
    def open(self, request: Request, *, timeout: float) -> HTTPResponse: ...


@dataclass(frozen=True, slots=True)
class TransportAFetchOutcome:
    page: ParsedSearchPage
    attempts: int


@dataclass(frozen=True, slots=True)
class Phase3PageSummary:
    page_index: int
    completion: str
    failure: str | None
    attempts: int
    card_count: int
    set_digest: str | None
    sequence_digest: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "page_index": self.page_index,
            "completion": self.completion,
            "failure": self.failure,
            "attempts": self.attempts,
            "card_count": self.card_count,
            "set_digest": self.set_digest,
            "sequence_digest": self.sequence_digest,
        }


@dataclass(frozen=True, slots=True)
class Phase3PairwiseOverlap:
    page_a: int
    page_b: int
    overlap_count: int
    overlap_ratio: float
    identical_set: bool
    identical_sequence: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "page_a": self.page_a,
            "page_b": self.page_b,
            "overlap_count": self.overlap_count,
            "overlap_ratio": self.overlap_ratio,
            "identical_set": self.identical_set,
            "identical_sequence": self.identical_sequence,
        }


@dataclass(frozen=True, slots=True)
class Phase3SafeReport:
    state: Phase3SmokeState
    host: str
    path: str
    pages_requested: int
    pages_completed: int
    circuit_open: bool
    circuit_failure: str | None
    stop_failure: str | None
    acceptance_failure: str | None
    pages: tuple[Phase3PageSummary, ...]
    overlaps: tuple[Phase3PairwiseOverlap, ...]

    @property
    def passed(self) -> bool:
        return self.state is Phase3SmokeState.PASS

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "host": self.host,
            "path": self.path,
            "pages_requested": self.pages_requested,
            "pages_completed": self.pages_completed,
            "circuit_open": self.circuit_open,
            "circuit_failure": self.circuit_failure,
            "stop_failure": self.stop_failure,
            "acceptance_failure": self.acceptance_failure,
            "pages": [page.as_dict() for page in self.pages],
            "overlaps": [overlap.as_dict() for overlap in self.overlaps],
        }


class TransportACircuitBreaker:
    """Open immediately on auth/protection signals; never auto-close during a smoke run."""

    def __init__(self) -> None:
        self._failure: FailureKind | None = None

    @property
    def is_open(self) -> bool:
        return self._failure is not None

    @property
    def failure(self) -> FailureKind | None:
        return self._failure

    def observe(self, failure: FailureKind | None) -> None:
        if failure in CIRCUIT_TRIP_FAILURES:
            self._failure = failure


class TransportAClient:
    def __init__(
        self,
        material: SessionMaterial,
        *,
        policy: RuntimePolicy,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        retry_delay_seconds: float = DEFAULT_INTER_REQUEST_DELAY_SECONDS,
        transient_retries: int = DEFAULT_TRANSIENT_RETRIES,
        opener: HTTPTransport | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        circuit: TransportACircuitBreaker | None = None,
    ) -> None:
        require_live_hh_allowed(policy)
        self._host = _validated_material_host(material.host)
        self._headers = _build_session_headers(material)
        self._timeout = _validate_timeout(timeout_seconds)
        self._retry_delay = _validate_delay(retry_delay_seconds)
        self._transient_retries = _validate_retries(transient_retries)
        self._opener = opener if opener is not None else _build_validation_opener()
        self._sleeper = sleeper
        self._circuit = circuit if circuit is not None else TransportACircuitBreaker()

    @property
    def circuit(self) -> TransportACircuitBreaker:
        return self._circuit

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        _validate_search_request(request, expected_host=self._host)
        if self._circuit.is_open:
            return TransportAFetchOutcome(_failed_page(request, FailureKind.CIRCUIT_OPEN), 0)

        max_attempts = self._transient_retries + 1
        for attempt in range(1, max_attempts + 1):
            http_request = Request(request.url, headers=dict(self._headers), method="GET")
            try:
                response = self._opener.open(http_request, timeout=self._timeout)
            except HTTPError as exc:
                try:
                    status = int(exc.code)
                    if status in TRANSIENT_HTTP_STATUSES and attempt < max_attempts:
                        self._sleeper(self._retry_delay)
                        continue
                    page = _classify_http_error(exc, request=request, expected_host=self._host)
                finally:
                    exc.close()
                self._circuit.observe(page.failure)
                return TransportAFetchOutcome(page, attempt)
            except (URLError, TimeoutError, OSError):
                if attempt < max_attempts:
                    self._sleeper(self._retry_delay)
                    continue
                return TransportAFetchOutcome(
                    _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED), attempt
                )

            try:
                status = int(response.status)
                final_url = str(response.geturl())
                body, body_failure = _read_bounded_utf8(response)
            finally:
                response.close()

            if body_failure is not None:
                page = _failed_page(request, body_failure)
                self._circuit.observe(page.failure)
                return TransportAFetchOutcome(page, attempt)

            if status in TRANSIENT_HTTP_STATUSES and attempt < max_attempts:
                self._sleeper(self._retry_delay)
                continue

            page = _classify_response(
                request=request,
                status_code=status,
                body=body or "",
                final_url=final_url,
                expected_host=self._host,
            )
            self._circuit.observe(page.failure)
            return TransportAFetchOutcome(page, attempt)

        raise AssertionError("bounded attempt loop exhausted without returning")


def run_transport_a_smoke(
    material: SessionMaterial,
    *,
    base_url: str,
    query_id: str,
    partition_id: str,
    policy: RuntimePolicy,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    inter_request_delay_seconds: float = DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    transient_retries: int = DEFAULT_TRANSIENT_RETRIES,
    opener: HTTPTransport | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> Phase3SafeReport:
    """Run exactly page 0/1/2 for one HH query and return only aggregate safe evidence."""
    _validate_metadata_id(query_id, "query_id")
    _validate_metadata_id(partition_id, "partition_id")
    delay = _validate_delay(inter_request_delay_seconds)
    host, path = _validate_base_url(base_url, material_host=material.host)

    circuit = TransportACircuitBreaker()
    client = TransportAClient(
        material,
        policy=policy,
        timeout_seconds=timeout_seconds,
        retry_delay_seconds=delay,
        transient_retries=transient_retries,
        opener=opener,
        sleeper=sleeper,
        circuit=circuit,
    )

    outcomes: list[TransportAFetchOutcome] = []
    for page_index in range(PHASE3_PAGE_COUNT):
        if page_index > 0:
            sleeper(delay)
        request = SearchRequest(
            query_id=query_id,
            partition_id=partition_id,
            url=build_page_url(base_url, page_index),
            page_index=page_index,
        )
        outcome = client.fetch(request)
        outcomes.append(outcome)
        if outcome.page.completion is not PageCompletion.OK:
            break

    return _build_report(host=host, path=path, outcomes=outcomes, circuit=circuit)


def build_page_url(base_url: str, page_index: int) -> str:
    if isinstance(page_index, bool) or not isinstance(page_index, int) or page_index < 0:
        raise Phase3InputError("page_index must be a non-negative integer.")
    parsed = urlparse(base_url)
    pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() != "page"
    ]
    if page_index > 0:
        pairs.append(("page", str(page_index)))
    return urlunparse(parsed._replace(query=urlencode(pairs, doseq=True), fragment=""))


def _build_session_headers(material: SessionMaterial) -> Mapping[str, str]:
    headers = _validated_request_headers(material.headers)
    headers["Cookie"] = _build_cookie_header(material.cookies)
    headers.setdefault("accept", "text/html,application/xhtml+xml")
    headers.setdefault("user-agent", "Mozilla/5.0")
    return headers


def _validate_base_url(base_url: str, *, material_host: str) -> tuple[str, str]:
    host = _validated_material_host(material_host)
    parsed = urlparse(base_url)
    if not _is_hh_search_url(base_url):
        raise Phase3InputError("Phase 3 URL must be an allowed HH search surface.")
    if parsed.username is not None or parsed.password is not None:
        raise Phase3InputError("Phase 3 URL must not contain userinfo.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise Phase3InputError("Phase 3 URL contains an invalid port.") from exc
    if port not in {None, 443}:
        raise Phase3InputError("Phase 3 URL must use the default HTTPS port.")
    url_host = (parsed.hostname or "").lower()
    if url_host != host:
        raise Phase3InputError("Phase 3 search URL host must exactly match the session host.")
    return url_host, parsed.path.rstrip("/") or "/"


def _validate_search_request(request: SearchRequest, *, expected_host: str) -> None:
    _validate_metadata_id(request.query_id, "query_id")
    _validate_metadata_id(request.partition_id, "partition_id")
    if (
        isinstance(request.page_index, bool)
        or not isinstance(request.page_index, int)
        or request.page_index < 0
    ):
        raise Phase3InputError("page_index must be a non-negative integer.")
    _validate_base_url(request.url, material_host=expected_host)


def _validate_metadata_id(value: str, label: str) -> None:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise Phase3InputError(f"{label} must be a short safe identifier.")
    if any(char not in _SAFE_METADATA_ID_CHARS for char in value):
        raise Phase3InputError(f"{label} must be a short safe identifier.")


def _validate_delay(delay_seconds: float) -> float:
    delay = float(delay_seconds)
    if (
        not math.isfinite(delay)
        or delay < MIN_INTER_REQUEST_DELAY_SECONDS
        or delay > MAX_INTER_REQUEST_DELAY_SECONDS
    ):
        raise Phase3InputError(
            "Phase 3 delay must be finite and between "
            f"{MIN_INTER_REQUEST_DELAY_SECONDS:g} and {MAX_INTER_REQUEST_DELAY_SECONDS:g} seconds."
        )
    return delay


def _validate_retries(value: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value > MAX_TRANSIENT_RETRIES
    ):
        raise Phase3InputError(
            f"Phase 3 transient retries must be an integer from 0 to {MAX_TRANSIENT_RETRIES}."
        )
    return value


def _classify_http_error(
    exc: HTTPError,
    *,
    request: SearchRequest,
    expected_host: str,
) -> ParsedSearchPage:
    status = int(exc.code)
    final_url = str(exc.geturl())

    if 300 <= status < 400:
        location = exc.headers.get("Location") if exc.headers is not None else None
        if not location:
            return _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED)
        redirect_url = urljoin(final_url, location)
        if not _is_safe_hh_url(redirect_url, expected_host=expected_host, require_search=False):
            return _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED)
        redirect_path = urlparse(redirect_url).path
        if redirect_path.startswith("/account/login") or redirect_path.startswith("/account/signup"):
            return _failed_page(request, FailureKind.SESSION_EXPIRED)
        return _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED)

    if status == 401:
        return _failed_page(request, FailureKind.SESSION_INVALID)
    if status == 403:
        return _failed_page(request, FailureKind.SESSION_CHALLENGED)
    if status == 429:
        return _failed_page(request, FailureKind.RATE_LIMITED)
    if status in TRANSIENT_HTTP_STATUSES:
        return _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED)

    body, body_failure = _read_bounded_utf8(exc)
    if body_failure is not None:
        return _failed_page(request, body_failure)
    return _classify_response(
        request=request,
        status_code=status,
        body=body or "",
        final_url=final_url,
        expected_host=expected_host,
    )


def _classify_response(
    *,
    request: SearchRequest,
    status_code: int,
    body: str,
    final_url: str,
    expected_host: str,
) -> ParsedSearchPage:
    parsed_final = urlparse(final_url)
    if not _is_safe_hh_url(final_url, expected_host=expected_host, require_search=False):
        return _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED)
    if parsed_final.path.startswith("/account/login") or parsed_final.path.startswith("/account/signup"):
        return _failed_page(request, FailureKind.SESSION_EXPIRED)
    if not _is_safe_hh_url(final_url, expected_host=expected_host, require_search=True):
        return _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED)
    if status_code == 401:
        return _failed_page(request, FailureKind.SESSION_INVALID)
    return parse_search_response(
        TransportResponse(
            request=request,
            status_code=status_code,
            body=body,
            final_url=final_url,
        ),
        transport="transport_a",
    )


def _is_safe_hh_url(url: str, *, expected_host: str, require_search: bool) -> bool:
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() != expected_host:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port not in {None, 443}:
        return False
    return not require_search or _is_hh_search_url(url)


def _read_bounded_utf8(response: HTTPResponse) -> tuple[str | None, FailureKind | None]:
    data = response.read(MAX_RAW_HTML_BYTES + 1)
    if len(data) > MAX_RAW_HTML_BYTES:
        return None, FailureKind.PAGE_PARTIAL
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, FailureKind.PARSE_DRIFT


def _failed_page(request: SearchRequest, failure: FailureKind) -> ParsedSearchPage:
    return ParsedSearchPage(
        request=request,
        cards=(),
        completion=PageCompletion.FAILED,
        failure=failure,
    )


def _build_report(
    *,
    host: str,
    path: str,
    outcomes: list[TransportAFetchOutcome],
    circuit: TransportACircuitBreaker,
) -> Phase3SafeReport:
    summaries: list[Phase3PageSummary] = []
    id_sequences: list[tuple[str, ...]] = []
    for outcome in outcomes:
        ids = tuple(card.vacancy_id for card in outcome.page.cards)
        id_sequences.append(ids)
        summaries.append(
            Phase3PageSummary(
                page_index=outcome.page.request.page_index,
                completion=outcome.page.completion.value,
                failure=outcome.page.failure.value if outcome.page.failure else None,
                attempts=outcome.attempts,
                card_count=len(ids),
                set_digest=_digest_ids(ids, sort_ids=True) if ids else None,
                sequence_digest=_digest_ids(ids, sort_ids=False) if ids else None,
            )
        )

    overlaps: list[Phase3PairwiseOverlap] = []
    for left_index in range(len(id_sequences)):
        for right_index in range(left_index + 1, len(id_sequences)):
            left = id_sequences[left_index]
            right = id_sequences[right_index]
            left_set, right_set = set(left), set(right)
            overlap_count = len(left_set & right_set)
            denominator = min(len(left_set), len(right_set))
            overlap_ratio = overlap_count / denominator if denominator else 0.0
            overlaps.append(
                Phase3PairwiseOverlap(
                    page_a=summaries[left_index].page_index,
                    page_b=summaries[right_index].page_index,
                    overlap_count=overlap_count,
                    overlap_ratio=overlap_ratio,
                    identical_set=left_set == right_set,
                    identical_sequence=left == right,
                )
            )

    stop_failure = next(
        (summary.failure for summary in summaries if summary.failure is not None), None
    )
    acceptance_failure: str | None = None
    if len(outcomes) != PHASE3_PAGE_COUNT:
        acceptance_failure = "NOT_ALL_THREE_PAGES_COMPLETED"
    elif any(outcome.page.completion is not PageCompletion.OK for outcome in outcomes):
        acceptance_failure = "PAGE_FAILURE"
    elif any(not sequence for sequence in id_sequences):
        acceptance_failure = "EMPTY_PAGE_IN_THREE_PAGE_SMOKE"
    elif any(overlap.identical_set for overlap in overlaps):
        acceptance_failure = "PAGE_SETS_NOT_DISTINGUISHABLE"
    elif any(overlap.overlap_ratio > MAX_SMOKE_OVERLAP_RATIO for overlap in overlaps):
        acceptance_failure = "PAGE_SETS_EXCESSIVE_OVERLAP"

    state = Phase3SmokeState.PASS if acceptance_failure is None else Phase3SmokeState.FAILED
    return Phase3SafeReport(
        state=state,
        host=host,
        path=path,
        pages_requested=PHASE3_PAGE_COUNT,
        pages_completed=len(outcomes),
        circuit_open=circuit.is_open,
        circuit_failure=circuit.failure.value if circuit.failure else None,
        stop_failure=stop_failure,
        acceptance_failure=acceptance_failure,
        pages=tuple(summaries),
        overlaps=tuple(overlaps),
    )


def _digest_ids(ids: tuple[str, ...], *, sort_ids: bool) -> str:
    values = sorted(ids) if sort_ids else list(ids)
    payload = "\n".join(values).encode("ascii", errors="strict")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _validate_output_path(path: Path) -> None:
    if path.is_symlink():
        raise Phase3InputError("Output report path must not be a symbolic link.")
    if path.exists():
        raise Phase3InputError("Refusing to overwrite an existing Phase 3 report.")


def _write_report(path: Path, report: Phase3SafeReport) -> None:
    _validate_output_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-transport-a-smoke",
        description="Run a bounded local authenticated HH Transport A page-0/1/2 smoke test.",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--input-file",
        help="POSIX 0600 file containing Copy-as-cURL, Cookie header, or Netscape cookie jar.",
    )
    source.add_argument(
        "--hidden-cookie-prompt",
        action="store_true",
        help="Read one-line Cookie header with terminal echo disabled.",
    )
    parser.add_argument("--host", default="hh.ru", help="Host for raw Cookie-header input.")
    parser.add_argument(
        "--url", required=True, help="One allowed HH search URL; query values are not logged."
    )
    parser.add_argument("--query-id", default="phase3-smoke")
    parser.add_argument("--partition-id", default="moscow")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_INTER_REQUEST_DELAY_SECONDS,
        help="Delay between requests/retries; minimum 2 seconds.",
    )
    parser.add_argument(
        "--transient-retries",
        type=int,
        default=DEFAULT_TRANSIENT_RETRIES,
        choices=range(MAX_TRANSIENT_RETRIES + 1),
    )
    parser.add_argument("--output-json", help="Optional new file for the safe aggregate smoke report.")
    parser.add_argument("--live", action="store_true", help="Explicitly enable live HH GETs.")
    parser.add_argument(
        "--ack-platform-risk",
        action="store_true",
        help="Confirm the project-level PLATFORM_RISK_ACKNOWLEDGED decision locally.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    policy = RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=bool(args.live),
        platform_risk_acknowledged=bool(args.ack_platform_risk),
    )

    try:
        raw = _load_local_secret(
            input_file=args.input_file,
            hidden_cookie_prompt=args.hidden_cookie_prompt,
            stdin=sys.stdin,
        )
        material = parse_session_input(raw, default_host=args.host)
        report = run_transport_a_smoke(
            material,
            base_url=args.url,
            query_id=args.query_id,
            partition_id=args.partition_id,
            policy=policy,
            timeout_seconds=args.timeout,
            inter_request_delay_seconds=args.delay,
            transient_retries=args.transient_retries,
        )
        if args.output_json:
            output_path = Path(args.output_json)
            _write_report(output_path, report)
            print(
                json.dumps(
                    {"state": report.state.value, "output": str(output_path)}, sort_keys=True
                )
            )
        else:
            print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    except (SessionInputError, Phase1InputError, Phase3InputError) as exc:
        print(f"INPUT_ERROR: {exc}", file=sys.stderr)
        return 2
    except LiveNetworkDenied as exc:
        print(f"RUNTIME_BLOCKED: {exc}", file=sys.stderr)
        return 2
    except Exception:
        print("UNEXPECTED_ERROR: Phase 3 failed safely; no diagnostic payload was emitted.", file=sys.stderr)
        return 1

    return 0 if report.passed else 3


if __name__ == "__main__":
    raise SystemExit(main())
