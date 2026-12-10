from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Mapping, Sequence, TextIO
from urllib.parse import urlparse

from .contracts import (
    FailureKind,
    PageCompletion,
    ParsedSearchPage,
    RawVacancyCard,
    SearchRequest,
    TransportResponse,
)
from .runtime import is_allowed_hh_host

INITIAL_STATE_ID = "HH-Lux-InitialState"
MAX_RAW_HTML_BYTES = 16 * 1024 * 1024
MAX_CARDS_PER_PAGE = 200
STRONG_CHALLENGE_MARKERS = (
    "ddos-guard",
    "captcha_key",
    "captchasid",
    "подтвердите, что вы не робот",
    "проверка не пройдена",
)
LOGIN_MARKERS = ('"/account/login"', "hh.ru/account/login", '"accountlogin"')
FORBIDDEN_FIXTURE_KEY_FRAGMENTS = (
    "cookie",
    "hhtoken",
    "xsrf",
    "authorization",
    "session",
    "email",
    "phone",
    "resume",
    "applicant",
    "usertargeting",
    "experiment",
    "feature",
)
_SECRET_VALUE_PATTERNS = (
    re.compile(r"(?i)hhtoken\s*[=:]"),
    re.compile(r"(?i)_xsrf\s*[=:]"),
    re.compile(r"(?i)authorization\s*:\s*bearer"),
    re.compile(r"(?i)cookie\s*:"),
)
_SAFE_METADATA_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SEO_SEARCH_PATH = re.compile(r"^/vacancies/[A-Za-z0-9][A-Za-z0-9_-]{0,127}/?$")
_RAW_CAPTURE_SUFFIXES = (".hhraw.html", ".hhraw.htm")


class Phase2Error(ValueError):
    """Raised when Phase 2 cannot safely produce a sanitized fixture."""


class _InitialStateHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._capture = False
        self._depth = 0
        self._parts: list[str] = []
        self._outside_parts: list[str] = []
        self.found_count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._capture:
            self._depth += 1
            return
        attr_map = {name.lower(): value for name, value in attrs}
        if tag.lower() == "template" and attr_map.get("id") == INITIAL_STATE_ID:
            self._capture = True
            self._depth = 1
            self.found_count += 1
            return
        self._outside_parts.append(tag)
        for name, value in attrs:
            self._outside_parts.append(name)
            if value is not None:
                self._outside_parts.append(value)

    def handle_endtag(self, tag: str) -> None:
        if not self._capture:
            self._outside_parts.append(tag)
            return
        self._depth -= 1
        if self._depth <= 0:
            self._capture = False
            self._depth = 0

    def handle_data(self, data: str) -> None:
        if self._capture:
            self._parts.append(data)
        else:
            self._outside_parts.append(data)

    @property
    def text(self) -> str:
        return "".join(self._parts).strip()

    @property
    def outside_text(self) -> str:
        return " ".join(self._outside_parts)


@dataclass(frozen=True, slots=True)
class SanitizedSearchFixture:
    schema_version: int
    query_id: str
    partition_id: str
    page_index: int
    result_count: int
    cards: tuple[Mapping[str, object], ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "query_id": self.query_id,
            "partition_id": self.partition_id,
            "page_index": self.page_index,
            "result_count": self.result_count,
            "cards": [dict(card) for card in self.cards],
        }


def parse_search_response(
    response: TransportResponse,
    *,
    retrieved_at: datetime | None = None,
    transport: str = "local_html",
) -> ParsedSearchPage:
    """Parse exactly HH-Lux-InitialState.vacancySearchResult.vacancies.

    A valid empty list is PAGE_OK. Missing schema, malformed JSON, or any malformed vacancy card is
    PARSE_DRIFT, never a partial/empty success.
    """
    lowered = response.body.lower()
    if response.status_code == 429:
        return _failed(response.request, FailureKind.RATE_LIMITED)
    if response.status_code == 403:
        return _failed(response.request, FailureKind.SESSION_CHALLENGED)
    if response.status_code != 200:
        return _failed(response.request, FailureKind.TRANSPORT_HTTP_FAILED)
    if not _is_hh_search_url(response.request.url):
        return _failed(response.request, FailureKind.TRANSPORT_HTTP_FAILED)
    if not _same_hh_host(response.final_url, response.request.url):
        return _failed(response.request, FailureKind.TRANSPORT_HTTP_FAILED)

    state, outside_text = _extract_initial_state(response.body)
    if state is None:
        return _classify_unstructured_200(response.request, lowered)
    if any(marker in outside_text.lower() for marker in STRONG_CHALLENGE_MARKERS):
        return _failed(response.request, FailureKind.SESSION_CHALLENGED)

    search = state.get("vacancySearchResult")
    if not isinstance(search, Mapping):
        return _classify_missing_search_schema(response.request, lowered)
    vacancies = search.get("vacancies")
    if not isinstance(vacancies, list) or len(vacancies) > MAX_CARDS_PER_PAGE:
        return _classify_missing_search_schema(response.request, lowered)

    observed_at = _ensure_utc(retrieved_at or datetime.now(UTC))
    cards: list[RawVacancyCard] = []
    cards_by_id: dict[str, RawVacancyCard] = {}
    for raw in vacancies:
        card = _normalize_card(raw, response.request, observed_at, transport)
        if card is None:
            return _failed(response.request, FailureKind.PARSE_DRIFT)
        previous = cards_by_id.get(card.vacancy_id)
        if previous is not None:
            if previous != card:
                return _failed(response.request, FailureKind.PARSE_DRIFT)
            continue
        cards_by_id[card.vacancy_id] = card
        cards.append(card)

    return ParsedSearchPage(
        request=response.request,
        cards=tuple(cards),
        completion=PageCompletion.OK,
        failure=None,
    )


def build_sanitized_fixture(page: ParsedSearchPage) -> SanitizedSearchFixture:
    if page.completion is not PageCompletion.OK or page.failure is not None:
        raise Phase2Error("Only PAGE_OK results may be exported as sanitized fixtures.")
    _validate_fixture_metadata(page.request)
    fixture = SanitizedSearchFixture(
        schema_version=1,
        query_id=page.request.query_id,
        partition_id=page.request.partition_id,
        page_index=page.request.page_index,
        result_count=len(page.cards),
        cards=tuple(_safe_card_dict(card) for card in page.cards),
    )
    scan_sanitized_fixture(fixture.as_dict())
    return fixture


def scan_sanitized_fixture(value: object) -> None:
    def visit(node: object, path: str) -> None:
        if isinstance(node, Mapping):
            for key, item in node.items():
                key_text = str(key).lower()
                if any(fragment in key_text for fragment in FORBIDDEN_FIXTURE_KEY_FRAGMENTS):
                    raise Phase2Error(f"Forbidden fixture key detected at {path}.{key}.")
                visit(item, f"{path}.{key}")
            return
        if isinstance(node, (list, tuple)):
            for index, item in enumerate(node):
                visit(item, f"{path}[{index}]")
            return
        if isinstance(node, str):
            for pattern in _SECRET_VALUE_PATTERNS:
                if pattern.search(node):
                    raise Phase2Error(f"Potential credential material detected at {path}.")

    visit(value, "$fixture")


def sanitize_html_text(
    raw_html: str,
    *,
    request: SearchRequest,
    final_url: str,
    retrieved_at: datetime | None = None,
) -> str:
    if len(raw_html.encode("utf-8")) > MAX_RAW_HTML_BYTES:
        raise Phase2Error("Raw HTML exceeds the local Phase 2 size limit.")
    _validate_fixture_metadata(request)
    page = parse_search_response(
        TransportResponse(request=request, status_code=200, body=raw_html, final_url=final_url),
        retrieved_at=retrieved_at,
    )
    if page.completion is not PageCompletion.OK:
        failure = page.failure.value if page.failure else FailureKind.PARSE_DRIFT.value
        raise Phase2Error(f"Search page cannot be sanitized safely: {failure}.")
    payload = build_sanitized_fixture(page).as_dict()
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def sanitize_local_html_file(
    input_path: Path,
    output_path: Path,
    *,
    query_id: str,
    partition_id: str,
    page_index: int,
    source_url: str,
) -> ParsedSearchPage:
    _validate_raw_capture_path(input_path)
    if input_path.is_symlink() or not input_path.is_file():
        raise Phase2Error("Input HTML path must be a regular non-symlink file.")
    _validate_new_output_path(output_path)
    try:
        if input_path.resolve() == output_path.resolve():
            raise Phase2Error("Raw HTML input and sanitized output must be different files.")
    except OSError as exc:
        raise Phase2Error("Could not resolve local Phase 2 file paths safely.") from exc
    if input_path.stat().st_size > MAX_RAW_HTML_BYTES:
        raise Phase2Error("Raw HTML exceeds the local Phase 2 size limit.")

    request = SearchRequest(query_id, partition_id, source_url, page_index)
    _validate_fixture_metadata(request)
    try:
        raw_html = input_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise Phase2Error("Raw HTML must be valid UTF-8; refusing lossy decoding.") from exc
    if len(raw_html.encode("utf-8")) > MAX_RAW_HTML_BYTES:
        raise Phase2Error("Raw HTML exceeds the local Phase 2 size limit.")

    page = parse_search_response(
        TransportResponse(request=request, status_code=200, body=raw_html, final_url=source_url)
    )
    if page.completion is not PageCompletion.OK:
        return page

    fixture = build_sanitized_fixture(page)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(fixture.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    input_path.unlink()
    return page


def _extract_initial_state(document: str) -> tuple[dict[str, Any] | None, str]:
    parser = _InitialStateHTMLParser()
    try:
        parser.feed(document)
        parser.close()
    except Exception:
        return None, ""
    if parser.found_count != 1 or not parser.text:
        return None, parser.outside_text
    try:
        state = json.loads(parser.text, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError):
        return None, parser.outside_text
    return (state if isinstance(state, dict) else None), parser.outside_text


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant is not allowed: {value}")


def _normalize_card(
    raw: object,
    request: SearchRequest,
    retrieved_at: datetime,
    transport: str,
) -> RawVacancyCard | None:
    if not isinstance(raw, Mapping):
        return None
    vacancy_id = _scalar(raw.get("vacancyId"))
    title = _text(raw.get("name"))
    if vacancy_id is None or title is None or not vacancy_id.isdigit():
        return None

    company_obj = raw.get("company")
    company_name = _nested_text(company_obj, "visibleName") or _nested_text(company_obj, "name") or ""
    company_id = _nested_scalar(company_obj, "id") or _nested_scalar(company_obj, "companyId")
    area = _nested_text(raw.get("area"), "name") or ""
    desktop_url = _nested_text(raw.get("links"), "desktop")
    exact_url = _canonical_vacancy_url(desktop_url, vacancy_id)
    if exact_url is None:
        return None

    return RawVacancyCard(
        vacancy_id=vacancy_id,
        title=title,
        company_name=company_name,
        area=area,
        exact_url=exact_url,
        retrieved_at=retrieved_at,
        source_query_ids=(request.query_id,),
        transport=transport,
        company_id=company_id,
        work_format=_work_formats(raw.get("workFormats")),
        salary=_salary(raw.get("compensation")),
        published_at=_wrapped_datetime(raw.get("publicationTime")),
        updated_at=_wrapped_datetime(raw.get("lastChangeTime")),
    )


def _safe_card_dict(card: RawVacancyCard) -> dict[str, object]:
    """Explicit fixture allowlist; future RawVacancyCard fields do not auto-persist."""
    return {
        "vacancy_id": card.vacancy_id,
        "title": card.title,
        "company_name": card.company_name,
        "area": card.area,
        "exact_url": card.exact_url,
        "retrieved_at": card.retrieved_at.isoformat(),
        "source_query_ids": list(card.source_query_ids),
        "transport": card.transport,
        "company_id": card.company_id,
        "work_format": card.work_format,
        "salary": card.salary,
        "published_at": card.published_at.isoformat() if card.published_at else None,
        "updated_at": card.updated_at.isoformat() if card.updated_at else None,
    }


def _validate_fixture_metadata(request: SearchRequest) -> None:
    if not isinstance(request.query_id, str) or not _SAFE_METADATA_ID.fullmatch(request.query_id):
        raise Phase2Error("query_id must be a short safe identifier.")
    if not isinstance(request.partition_id, str) or not _SAFE_METADATA_ID.fullmatch(
        request.partition_id
    ):
        raise Phase2Error("partition_id must be a short safe identifier.")
    if (
        isinstance(request.page_index, bool)
        or not isinstance(request.page_index, int)
        or request.page_index < 0
    ):
        raise Phase2Error("page_index must be a non-negative integer.")


def _validate_raw_capture_path(path: Path) -> None:
    if not path.name.lower().endswith(_RAW_CAPTURE_SUFFIXES):
        raise Phase2Error(
            "Raw HH capture must use a gitignored .hhraw.html or .hhraw.htm filename."
        )


def _validate_new_output_path(path: Path) -> None:
    if path.is_symlink():
        raise Phase2Error("Output JSON path must not be a symbolic link.")
    if path.exists():
        raise Phase2Error("Refusing to overwrite an existing sanitized fixture.")


def _classify_unstructured_200(request: SearchRequest, lowered: str) -> ParsedSearchPage:
    if any(marker in lowered for marker in LOGIN_MARKERS):
        return _failed(request, FailureKind.SESSION_EXPIRED)
    if any(marker in lowered for marker in STRONG_CHALLENGE_MARKERS):
        return _failed(request, FailureKind.SESSION_CHALLENGED)
    return _failed(request, FailureKind.PARSE_DRIFT)


def _classify_missing_search_schema(request: SearchRequest, lowered: str) -> ParsedSearchPage:
    if any(marker in lowered for marker in STRONG_CHALLENGE_MARKERS):
        return _failed(request, FailureKind.SESSION_CHALLENGED)
    if any(marker in lowered for marker in LOGIN_MARKERS):
        return _failed(request, FailureKind.SESSION_EXPIRED)
    return _failed(request, FailureKind.PARSE_DRIFT)


def _scalar(value: object) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (str, int)):
        text = str(value).strip()
        return text or None
    return None


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _nested_text(value: object, key: str) -> str | None:
    return _text(value.get(key)) if isinstance(value, Mapping) else None


def _nested_scalar(value: object, key: str) -> str | None:
    return _scalar(value.get(key)) if isinstance(value, Mapping) else None


def _wrapped_datetime(value: object) -> datetime | None:
    raw = value.get("$") if isinstance(value, Mapping) else value
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return _ensure_utc(parsed)


def _ensure_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _salary(value: object) -> str | None:
    if not isinstance(value, Mapping):
        return None
    lower, upper = value.get("from"), value.get("to")
    if isinstance(lower, bool) or isinstance(upper, bool):
        return None
    if isinstance(lower, float) and not math.isfinite(lower):
        return None
    if isinstance(upper, float) and not math.isfinite(upper):
        return None
    if not isinstance(lower, (int, float)) and not isinstance(upper, (int, float)):
        return None
    parts: list[str] = []
    if isinstance(lower, (int, float)):
        parts.append(f"from {lower:g}")
    if isinstance(upper, (int, float)):
        parts.append(f"to {upper:g}")
    currency = value.get("currencyCode")
    if isinstance(currency, str) and currency.strip():
        parts.append(currency.strip())
    gross = value.get("gross")
    if isinstance(gross, bool):
        parts.append("gross" if gross else "net")
    return " ".join(parts)


def _work_formats(value: object) -> str | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    result: list[str] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        elements = item.get("workFormatsElement")
        if not isinstance(elements, Sequence) or isinstance(elements, (str, bytes)):
            continue
        for element in elements:
            if isinstance(element, str):
                normalized = element.strip().upper()
                if normalized and normalized not in result:
                    result.append(normalized)
    return ",".join(result) or None


def _canonical_vacancy_url(desktop_url: str | None, vacancy_id: str) -> str | None:
    if desktop_url is None:
        return f"https://hh.ru/vacancy/{vacancy_id}"
    parsed = urlparse(desktop_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not is_allowed_hh_host(host):
        return None
    if parsed.path.rstrip("/") != f"/vacancy/{vacancy_id}":
        return None
    return f"https://{host}/vacancy/{vacancy_id}"


def _is_hh_search_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or not is_allowed_hh_host(parsed.hostname or ""):
        return False
    path = parsed.path
    if path.rstrip("/") == "/search/vacancy":
        return True
    return _SEO_SEARCH_PATH.fullmatch(path) is not None


def _same_hh_host(final_url: str, request_url: str) -> bool:
    final, requested = urlparse(final_url), urlparse(request_url)
    final_host = (final.hostname or "").lower()
    requested_host = (requested.hostname or "").lower()
    return (
        final.scheme.lower() == "https"
        and requested.scheme.lower() == "https"
        and final_host == requested_host
        and is_allowed_hh_host(final_host)
    )


def _failed(request: SearchRequest, failure: FailureKind) -> ParsedSearchPage:
    return ParsedSearchPage(
        request=request,
        cards=(),
        completion=PageCompletion.FAILED,
        failure=failure,
    )


def _read_stdin(stdin: TextIO) -> str:
    if stdin.isatty():
        raise Phase2Error("Refusing interactive raw-HTML paste; pipe stdin or use --input-html.")
    text = stdin.read(MAX_RAW_HTML_BYTES + 1)
    if len(text.encode("utf-8")) > MAX_RAW_HTML_BYTES:
        raise Phase2Error("Raw HTML exceeds the local Phase 2 size limit.")
    return text


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-page-sanitize",
        description="Sanitize one local HH search HTML capture into allowlisted vacancy JSON.",
    )
    parser.add_argument(
        "--input-html",
        help="Local raw HH search HTML (.hhraw.html/.hhraw.htm). Deleted after successful export.",
    )
    parser.add_argument("--output-json", required=True)
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--query-id", required=True)
    parser.add_argument("--partition-id", required=True)
    parser.add_argument("--page-index", type=int, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        request = SearchRequest(args.query_id, args.partition_id, args.source_url, args.page_index)
        _validate_fixture_metadata(request)
        if args.input_html:
            page = sanitize_local_html_file(
                Path(args.input_html),
                Path(args.output_json),
                query_id=args.query_id,
                partition_id=args.partition_id,
                page_index=args.page_index,
                source_url=args.source_url,
            )
            if page.completion is not PageCompletion.OK:
                print(
                    json.dumps(
                        {
                            "state": "PAGE_FAILED",
                            "failure": page.failure.value if page.failure else None,
                        },
                        sort_keys=True,
                    )
                )
                return 3
        else:
            output = sanitize_html_text(
                _read_stdin(sys.stdin),
                request=request,
                final_url=args.source_url,
            )
            output_path = Path(args.output_json)
            _validate_new_output_path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(output, encoding="utf-8")
        print(
            json.dumps(
                {"state": "PAGE_OK", "output": str(Path(args.output_json))},
                sort_keys=True,
            )
        )
        return 0
    except Phase2Error as exc:
        print(f"PHASE2_ERROR: {exc}", file=sys.stderr)
        return 3
    except OSError:
        print("PHASE2_ERROR: local file operation failed safely.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE2_ERROR: parser failed safely; raw HTML was not emitted.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())