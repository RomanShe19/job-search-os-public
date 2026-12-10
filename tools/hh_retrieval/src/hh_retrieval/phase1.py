from __future__ import annotations

import argparse
import getpass
import json
import math
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import BinaryIO, Protocol, TextIO
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, OpenerDirector, ProxyHandler, Request, build_opener

from .bootstrap import (
    SessionInputError,
    SessionMaterial,
    SessionValidationResult,
    classify_validation_response,
    parse_session_input,
    read_restricted_secret_file,
    read_secret_input,
)
from .contracts import FailureKind, SessionState
from .runtime import LiveNetworkDenied, RuntimePolicy, is_allowed_hh_host, require_live_hh_allowed

VALIDATION_PATH = "/applicant/profile/me"
MAX_VALIDATION_BODY_BYTES = 2 * 1024 * 1024
MAX_COOKIE_HEADER_CHARS = 64 * 1024
MAX_FORWARD_HEADER_CHARS = 32 * 1024
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_TIMEOUT_SECONDS = 30.0
_FORWARDED_HEADER_ALLOWLIST = frozenset(
    {
        "accept",
        "accept-language",
        "cache-control",
        "pragma",
        "priority",
        "sec-ch-ua",
        "sec-ch-ua-mobile",
        "sec-ch-ua-platform",
        "sec-fetch-dest",
        "sec-fetch-mode",
        "sec-fetch-site",
        "sec-fetch-user",
        "upgrade-insecure-requests",
        "user-agent",
    }
)
_LOGIN_BODY_MARKERS = (
    '"/account/login"',
    "hh.ru/account/login",
    "войти в аккаунт",
    '"accountlogin"',
)
_AUTHENTICATED_APPLICANT_MARKERS = (
    "applicantresumes",
    "applicantresumesstatistics",
)
# Generic words such as "captcha" can occur inside normal HH JS/SSR. For HTTP 200
# we only treat dedicated challenge fingerprints as evidence, and authenticated applicant
# SSR takes precedence over incidental challenge-related strings in page assets.
_STRONG_CHALLENGE_BODY_MARKERS = (
    "ddos-guard",
    "ddos_g_",
    "ddg1",
    "captcha_key",
    "captchasid",
    "проверка не пройдена",
    "подтвердите, что вы не робот",
)


class ValidationResponse(Protocol):
    status: int

    def read(self, size: int = -1) -> bytes: ...

    def geturl(self) -> str: ...

    def getcode(self) -> int: ...

    def close(self) -> None: ...


class ValidationTransport(Protocol):
    def open(self, request: Request, *, timeout: float) -> ValidationResponse: ...


class Phase1InputError(ValueError):
    """Raised when the local Phase 1 runner receives unsafe or invalid input."""


@dataclass(frozen=True, slots=True)
class Phase1SafeReport:
    state: SessionState
    failure: FailureKind | None
    host: str
    source_kind: str
    reason: str

    def as_dict(self) -> dict[str, str | None]:
        return {
            "state": self.state.value,
            "failure": self.failure.value if self.failure else None,
            "host": self.host,
            "source_kind": self.source_kind,
            "reason": self.reason,
        }


class _NoRedirectHandler(HTTPRedirectHandler):
    """Keep validation to exactly one outbound GET and never forward session cookies."""

    def redirect_request(  # type: ignore[override]
        self,
        req: Request,
        fp: BinaryIO,
        code: int,
        msg: str,
        headers: Mapping[str, str],
        newurl: str,
    ) -> None:
        return None


def validate_session_once(
    material: SessionMaterial,
    *,
    policy: RuntimePolicy,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    opener: ValidationTransport | None = None,
) -> Phase1SafeReport:
    """Perform one bounded GET to the HH applicant surface and return a safe result."""
    require_live_hh_allowed(policy)
    timeout = _validate_timeout(timeout_seconds)
    host = _validated_material_host(material.host)
    request = _build_validation_request(material, host=host)
    transport = opener if opener is not None else _build_validation_opener()

    try:
        response = transport.open(request, timeout=timeout)
    except HTTPError as exc:
        try:
            result = _classify_http_error(exc, original_host=host)
        finally:
            exc.close()
        return _safe_report(material, result)
    except (URLError, TimeoutError, OSError):
        return _safe_report(
            material,
            SessionValidationResult(
                state=SessionState.UNKNOWN,
                failure=FailureKind.TRANSPORT_HTTP_FAILED,
                reason="Bounded validation transport failed.",
            ),
        )

    try:
        status_code = int(response.status)
        final_url = str(response.geturl())
        body = _read_limited_body(response)
    except (URLError, TimeoutError, OSError):
        return _safe_report(
            material,
            SessionValidationResult(
                state=SessionState.UNKNOWN,
                failure=FailureKind.TRANSPORT_HTTP_FAILED,
                reason="Bounded validation transport failed.",
            ),
        )
    finally:
        response.close()

    if not _same_https_host(final_url, host):
        result = SessionValidationResult(
            state=SessionState.UNKNOWN,
            failure=FailureKind.TRANSPORT_HTTP_FAILED,
            reason="Validation response left the original HTTPS HH host boundary.",
        )
    else:
        result = _classify_live_response(
            status_code=status_code,
            final_url=final_url,
            body=body,
        )
    return _safe_report(material, result)


def _build_validation_request(material: SessionMaterial, *, host: str) -> Request:
    headers = _validated_request_headers(material.headers)
    cookie_header = _build_cookie_header(material.cookies)
    headers["Cookie"] = cookie_header
    # _validated_request_headers canonicalizes forwarded names to lowercase. Keep defaults
    # in the same key-space so a preserved browser header is never shadowed by a differently
    # cased fallback when urllib normalizes the final Request headers.
    headers.setdefault("accept", "text/html,application/xhtml+xml")
    headers.setdefault("user-agent", "Mozilla/5.0")
    return Request(
        f"https://{host}{VALIDATION_PATH}",
        headers=headers,
        method="GET",
    )


def _build_validation_opener() -> OpenerDirector:
    # Empty ProxyHandler prevents ambient HTTP(S)_PROXY variables from receiving session cookies.
    return build_opener(ProxyHandler({}), _NoRedirectHandler())


def _classify_http_error(exc: HTTPError, *, original_host: str) -> SessionValidationResult:
    status_code = int(exc.code)
    final_url = str(exc.geturl())

    if 300 <= status_code < 400:
        location = exc.headers.get("Location") if exc.headers is not None else None
        if not location:
            return SessionValidationResult(
                state=SessionState.UNKNOWN,
                failure=FailureKind.TRANSPORT_HTTP_FAILED,
                reason="HH returned a redirect without a Location header.",
            )
        redirect_url = urljoin(final_url, location)
        if not _same_https_host(redirect_url, original_host):
            return SessionValidationResult(
                state=SessionState.UNKNOWN,
                failure=FailureKind.TRANSPORT_HTTP_FAILED,
                reason="Validation redirect left the original HTTPS HH host boundary.",
            )
        if urlparse(redirect_url).path.startswith("/applicant/"):
            return SessionValidationResult(
                state=SessionState.UNKNOWN,
                reason=(
                    "Validation redirected within the authenticated applicant area; "
                    "session remains unclassified without an observed authenticated 200."
                ),
            )
        # Preserve the real redirect status. A redirect can prove EXPIRED via login URL,
        # but it can never prove READY because no authenticated 200 was observed.
        return _classify_live_response(
            status_code=status_code,
            final_url=redirect_url,
            body="",
        )

    result = _classify_live_response(
        status_code=status_code,
        final_url=final_url,
        body=_read_limited_body(exc),
    )
    if result.failure is None and status_code >= 400:
        return SessionValidationResult(
            state=SessionState.UNKNOWN,
            failure=FailureKind.TRANSPORT_HTTP_FAILED,
            reason=f"HH validation returned unclassified HTTP {status_code}.",
        )
    return result


def _classify_live_response(
    *,
    status_code: int,
    final_url: str,
    body: str,
) -> SessionValidationResult:
    lowered_body = body.lower()
    if any(marker in lowered_body for marker in _LOGIN_BODY_MARKERS):
        return SessionValidationResult(
            state=SessionState.EXPIRED,
            failure=FailureKind.SESSION_EXPIRED,
            reason="HH login-page marker detected in validation body.",
        )

    # HTTP 200 requires stronger evidence than a generic body keyword. Validate the HH host/path
    # without feeding the broad lower-level challenge scanner, then adjudicate the body here.
    if status_code == 200:
        base_result = classify_validation_response(
            status_code=status_code,
            final_url=final_url,
            body="",
            expected_path_prefix=VALIDATION_PATH,
        )
        if base_result.state is not SessionState.READY:
            return base_result

        has_initial_state = "hh-lux-initialstate" in lowered_body
        has_applicant_state = any(
            marker in lowered_body for marker in _AUTHENTICATED_APPLICANT_MARKERS
        )
        if has_initial_state and has_applicant_state:
            return base_result

        if any(marker in lowered_body for marker in _STRONG_CHALLENGE_BODY_MARKERS):
            return SessionValidationResult(
                state=SessionState.CHALLENGED,
                failure=FailureKind.SESSION_CHALLENGED,
                reason="Strong protection/challenge marker detected in HTTP 200 response.",
            )

        return SessionValidationResult(
            state=SessionState.UNKNOWN,
            reason="Expected authenticated applicant SSR markers were not found in validation body.",
        )

    return classify_validation_response(
        status_code=status_code,
        final_url=final_url,
        body=body,
        expected_path_prefix=VALIDATION_PATH,
    )


def _safe_report(
    material: SessionMaterial,
    result: SessionValidationResult,
) -> Phase1SafeReport:
    return Phase1SafeReport(
        state=result.state,
        failure=result.failure,
        host=material.host,
        source_kind=material.source_kind.value,
        reason=result.reason,
    )


def _validated_material_host(host: str) -> str:
    if not isinstance(host, str):
        raise Phase1InputError("Session host must be a string.")
    normalized = host.strip().lower().lstrip(".")
    if not is_allowed_hh_host(normalized):
        raise Phase1InputError("Session material must target an allowed non-API HH host.")
    return normalized


def _validated_request_headers(headers: Mapping[str, str]) -> dict[str, str]:
    safe: dict[str, str] = {}
    total_chars = 0
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise Phase1InputError("Session request headers must be strings.")
        _reject_header_controls(name)
        _reject_header_controls(value)
        normalized_name = name.strip().lower()
        if normalized_name not in _FORWARDED_HEADER_ALLOWLIST:
            continue
        normalized_value = value.strip()
        total_chars += len(normalized_name) + len(normalized_value)
        if total_chars > MAX_FORWARD_HEADER_CHARS:
            raise Phase1InputError("Forwarded request headers exceed the local safety size limit.")
        safe[normalized_name] = normalized_value
    return safe


def _build_cookie_header(cookies: Mapping[str, str]) -> str:
    if not cookies:
        raise Phase1InputError("Session material contains no cookies.")

    pairs: list[str] = []
    for name, value in cookies.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise Phase1InputError("Session cookie names and values must be strings.")
        _reject_header_controls(name)
        _reject_header_controls(value)
        if not name or any(char in name for char in ";=, \t"):
            raise Phase1InputError("Cookie name contains unsafe delimiter characters.")
        if ";" in value:
            raise Phase1InputError("Cookie value contains an unsafe delimiter character.")
        pairs.append(f"{name}={value}")

    header = "; ".join(pairs)
    if len(header) > MAX_COOKIE_HEADER_CHARS:
        raise Phase1InputError("Cookie header exceeds the local safety size limit.")
    return header


def _reject_header_controls(value: str) -> None:
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise Phase1InputError("Session material contains unsafe header control characters.")


def _validate_timeout(timeout_seconds: float) -> float:
    timeout = float(timeout_seconds)
    if not math.isfinite(timeout) or timeout <= 0 or timeout > MAX_TIMEOUT_SECONDS:
        raise Phase1InputError(
            f"Validation timeout must be finite, greater than 0 and at most {MAX_TIMEOUT_SECONDS:.0f} seconds."
        )
    return timeout


def _same_https_host(url: str, expected_host: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme.lower() == "https" and (parsed.hostname or "").lower() == expected_host


def _read_limited_body(response: ValidationResponse) -> str:
    data = response.read(MAX_VALIDATION_BODY_BYTES + 1)
    return data[:MAX_VALIDATION_BODY_BYTES].decode("utf-8", errors="replace")


def _load_local_secret(
    *,
    input_file: str | None,
    hidden_cookie_prompt: bool,
    stdin: TextIO,
    secret_prompt: Callable[[str], str] = getpass.getpass,
) -> str:
    if input_file:
        return read_restricted_secret_file(input_file)
    if hidden_cookie_prompt:
        return secret_prompt("Paste one-line HH Cookie header (input hidden): ")
    if stdin.isatty():
        raise SessionInputError(
            "Refusing echoed interactive stdin; use --input-file or --hidden-cookie-prompt."
        )
    return read_secret_input(stdin)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-session-validate",
        description="Run one bounded local HH session-validation GET without persisting credentials.",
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
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--live", action="store_true", help="Explicitly enable the one live GET.")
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
        report = validate_session_once(material, policy=policy, timeout_seconds=args.timeout)
    except (SessionInputError, Phase1InputError) as exc:
        print(f"INPUT_ERROR: {exc}", file=sys.stderr)
        return 2
    except LiveNetworkDenied as exc:
        print(f"RUNTIME_BLOCKED: {exc}", file=sys.stderr)
        return 2
    except Exception:
        # Never serialize unexpected exception text: future transports may carry request context.
        print("UNEXPECTED_ERROR: validation failed safely; no diagnostic payload was emitted.", file=sys.stderr)
        return 1

    print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if report.state is SessionState.READY else 3


if __name__ == "__main__":
    raise SystemExit(main())
