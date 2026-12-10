from __future__ import annotations

import os
import re
import shlex
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import TextIO
from urllib.parse import urlparse

from .contracts import FailureKind, SessionState
from .runtime import is_allowed_hh_host


MAX_SECRET_INPUT_CHARS = 1_000_000
_SAFE_REQUEST_HEADERS = frozenset(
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
_CHALLENGE_MARKERS = (
    "captcha",
    "ddos-guard",
    "access denied",
    "security check",
    "подтвердите, что вы не робот",
)
_LOGIN_URL_MARKERS = (
    "/account/login",
    "/account/signup",
)
_NETSCAPE_HTTPONLY_PREFIX = "#HttpOnly_"
_ANSI_C_SEGMENT = re.compile(r"\$'((?:\\.|[^'])*)'")


class SessionInputKind(str, Enum):
    CURL = "curl"
    COOKIE_HEADER = "cookie_header"
    NETSCAPE_COOKIE_JAR = "netscape_cookie_jar"


class SessionInputError(ValueError):
    """Raised when local session material cannot be parsed safely."""


class SessionMaterial:
    """In-memory session material with deliberately non-secret representations."""

    __slots__ = ("host", "source_kind", "_cookies", "_headers")

    def __init__(
        self,
        *,
        host: str,
        source_kind: SessionInputKind,
        cookies: Mapping[str, str],
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.host = host
        self.source_kind = source_kind
        self._cookies = dict(cookies)
        self._headers = dict(headers or {})

    @property
    def cookies(self) -> Mapping[str, str]:
        return MappingProxyType(self._cookies)

    @property
    def headers(self) -> Mapping[str, str]:
        return MappingProxyType(self._headers)

    def __repr__(self) -> str:
        return (
            "SessionMaterial("
            f"host={self.host!r}, source_kind={self.source_kind.value!r}, "
            f"cookie_count={len(self._cookies)}, header_count={len(self._headers)})"
        )

    def __getstate__(self) -> object:
        raise TypeError("SessionMaterial must not be serialized or persisted.")

    def safe_summary(self) -> dict[str, object]:
        return {
            "host": self.host,
            "source_kind": self.source_kind.value,
            "cookie_count": len(self._cookies),
            "header_names": tuple(sorted(self._headers)),
        }


@dataclass(frozen=True, slots=True)
class SessionValidationResult:
    state: SessionState
    failure: FailureKind | None = None
    reason: str = ""


def read_secret_input(stream: TextIO, *, max_chars: int = MAX_SECRET_INPUT_CHARS) -> str:
    text = stream.read(max_chars + 1)
    if len(text) > max_chars:
        raise SessionInputError("Session input exceeds the local safety size limit.")
    if not text.strip():
        raise SessionInputError("Session input is empty.")
    return text


def read_restricted_secret_file(
    path: str | os.PathLike[str],
    *,
    max_chars: int = MAX_SECRET_INPUT_CHARS,
) -> str:
    if os.name != "posix":
        raise SessionInputError(
            "Restricted-file mode is supported only where POSIX permissions can be verified; use stdin."
        )

    secret_path = Path(path)
    if secret_path.is_symlink():
        raise SessionInputError("Session input file must not be a symbolic link.")
    if not secret_path.is_file():
        raise SessionInputError("Session input path must be a regular file.")

    mode = stat.S_IMODE(secret_path.stat().st_mode)
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SessionInputError(
            "Session input file must not be readable, writable, or executable by group/others."
        )

    with secret_path.open("r", encoding="utf-8") as handle:
        return read_secret_input(handle, max_chars=max_chars)


def parse_session_input(text: str, *, default_host: str = "hh.ru") -> SessionMaterial:
    stripped = text.strip()
    if not stripped:
        raise SessionInputError("Session input is empty.")

    if stripped.startswith("# Netscape HTTP Cookie File") or _looks_like_netscape_cookie_jar(stripped):
        return _parse_netscape_cookie_jar(stripped)

    if _looks_like_curl(stripped):
        return _parse_curl(stripped)

    cookie_text = stripped
    if stripped.lower().startswith("cookie:"):
        cookie_text = stripped.split(":", 1)[1].strip()

    _require_allowed_host(default_host)
    cookies = _parse_cookie_pairs(cookie_text)
    return SessionMaterial(
        host=_normalize_host(default_host),
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies=cookies,
    )


def classify_validation_response(
    *,
    status_code: int,
    final_url: str,
    body: str,
    expected_path_prefix: str | None = None,
) -> SessionValidationResult:
    parsed_url = urlparse(final_url)
    host = (parsed_url.hostname or "").lower()
    if not is_allowed_hh_host(host):
        return SessionValidationResult(
            state=SessionState.UNKNOWN,
            failure=FailureKind.SESSION_INVALID,
            reason="Validation response left the allowed HH host boundary.",
        )

    lowered_url = final_url.lower()
    lowered_body = body.lower()

    if any(marker in lowered_url for marker in _LOGIN_URL_MARKERS):
        return SessionValidationResult(
            state=SessionState.EXPIRED,
            failure=FailureKind.SESSION_EXPIRED,
            reason="Validation ended on an HH login/signup surface.",
        )

    if any(marker in lowered_body for marker in _CHALLENGE_MARKERS):
        return SessionValidationResult(
            state=SessionState.CHALLENGED,
            failure=FailureKind.SESSION_CHALLENGED,
            reason="Protection/challenge marker detected.",
        )

    if status_code == 401:
        return SessionValidationResult(
            state=SessionState.INVALID,
            failure=FailureKind.SESSION_INVALID,
            reason="HH returned HTTP 401.",
        )

    if status_code == 403:
        return SessionValidationResult(
            state=SessionState.CHALLENGED,
            failure=FailureKind.SESSION_CHALLENGED,
            reason="HH returned HTTP 403; treat as protection signal until proven otherwise.",
        )

    if status_code == 429:
        return SessionValidationResult(
            state=SessionState.UNKNOWN,
            failure=FailureKind.RATE_LIMITED,
            reason="HH returned HTTP 429.",
        )

    if status_code == 200:
        if not expected_path_prefix:
            return SessionValidationResult(
                state=SessionState.UNKNOWN,
                reason="HTTP 200 is insufficient without an expected validation path.",
            )
        if not parsed_url.path.startswith(expected_path_prefix):
            return SessionValidationResult(
                state=SessionState.UNKNOWN,
                reason="Validation returned HTTP 200 on an unexpected HH path.",
            )
        return SessionValidationResult(
            state=SessionState.READY,
            reason="Expected HH validation path returned HTTP 200 without login/challenge markers.",
        )

    return SessionValidationResult(
        state=SessionState.UNKNOWN,
        reason=f"Unclassified validation response: HTTP {status_code}.",
    )


def _parse_curl(text: str) -> SessionMaterial:
    normalized_text = _normalize_ansi_c_curl_segments(text)
    try:
        tokens = shlex.split(normalized_text, posix=True)
    except ValueError as exc:
        raise SessionInputError("Copy-as-cURL input is malformed.") from exc

    if not tokens or tokens[0].lower() != "curl":
        raise SessionInputError("Copy-as-cURL input must begin with curl.")

    urls: list[str] = []
    cookies: dict[str, str] = {}
    headers: dict[str, str] = {}

    index = 1
    while index < len(tokens):
        token = tokens[index]

        if token == "--url":
            value, index = _next_value(tokens, index, token)
            urls.append(value)
            continue
        if token.startswith("--url="):
            urls.append(token.split("=", 1)[1])
            index += 1
            continue

        if token in {"--cookie", "-b"}:
            value, index = _next_value(tokens, index, token)
            cookies.update(_parse_cookie_pairs(value))
            continue
        if token.startswith("--cookie="):
            cookies.update(_parse_cookie_pairs(token.split("=", 1)[1]))
            index += 1
            continue

        if token in {"--header", "-H"}:
            value, index = _next_value(tokens, index, token)
            _consume_header(value, headers, cookies)
            continue
        if token.startswith("--header="):
            _consume_header(token.split("=", 1)[1], headers, cookies)
            index += 1
            continue

        if token.startswith("http://") or token.startswith("https://"):
            urls.append(token)

        index += 1

    if not urls:
        raise SessionInputError("Copy-as-cURL input does not contain a URL.")

    hosts = {_normalize_host(url) for url in urls}
    if len(hosts) != 1:
        raise SessionInputError("Copy-as-cURL input must target exactly one HH host.")
    host = hosts.pop()
    _require_allowed_host(host)

    if not cookies:
        raise SessionInputError("No cookies were found in the Copy-as-cURL input.")

    return SessionMaterial(
        host=host,
        source_kind=SessionInputKind.CURL,
        cookies=cookies,
        headers=headers,
    )


def _normalize_ansi_c_curl_segments(text: str) -> str:
    """Normalize Bash/Firefox $'...' Copy-as-cURL segments before shlex parsing."""

    def replace(match: re.Match[str]) -> str:
        decoded = _decode_ansi_c_payload(match.group(1))
        return shlex.quote(decoded)

    return _ANSI_C_SEGMENT.sub(replace, text)


def _decode_ansi_c_payload(payload: str) -> str:
    result: list[str] = []
    index = 0
    common = {
        "a": "\a",
        "b": "\b",
        "e": "\x1b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "v": "\v",
        "\\": "\\",
        "'": "'",
        '"': '"',
    }

    while index < len(payload):
        char = payload[index]
        if char != "\\" or index + 1 >= len(payload):
            result.append(char)
            index += 1
            continue

        next_char = payload[index + 1]
        if next_char == "x" and index + 3 < len(payload):
            digits = payload[index + 2 : index + 4]
            if all(digit in "0123456789abcdefABCDEF" for digit in digits):
                result.append(chr(int(digits, 16)))
                index += 4
                continue

        if next_char in "01234567":
            end = index + 2
            while end < min(index + 5, len(payload)) and payload[end] in "01234567":
                end += 1
            result.append(chr(int(payload[index + 1 : end], 8)))
            index = end
            continue

        replacement = common.get(next_char)
        if replacement is not None:
            result.append(replacement)
            index += 2
            continue

        # Preserve unknown escapes instead of silently changing cookie/header contents.
        result.append("\\")
        result.append(next_char)
        index += 2

    return "".join(result)


def _parse_netscape_cookie_jar(text: str) -> SessionMaterial:
    cookies: dict[str, str] = {}
    hosts: set[str] = set()

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#") and not line.startswith(_NETSCAPE_HTTPONLY_PREFIX):
            continue
        if line.startswith(_NETSCAPE_HTTPONLY_PREFIX):
            line = line[len(_NETSCAPE_HTTPONLY_PREFIX) :]

        parts = line.split("\t")
        if len(parts) != 7:
            raise SessionInputError("Malformed Netscape cookie-jar row.")
        domain, _include_subdomains, _path, _secure, _expires, name, value = parts
        host = domain.lstrip(".").lower()
        _require_allowed_host(host)
        hosts.add(host)
        if not name:
            raise SessionInputError("Cookie name must not be empty.")
        cookies[name] = value

    if not cookies:
        raise SessionInputError("No HH cookies were found in the cookie jar.")

    host = "hh.ru" if "hh.ru" in hosts or any(item.endswith(".hh.ru") for item in hosts) else ""
    _require_allowed_host(host)
    return SessionMaterial(
        host=host,
        source_kind=SessionInputKind.NETSCAPE_COOKIE_JAR,
        cookies=cookies,
    )


def _consume_header(
    header_line: str,
    headers: dict[str, str],
    cookies: dict[str, str],
) -> None:
    if ":" not in header_line:
        return
    name, value = header_line.split(":", 1)
    normalized_name = name.strip().lower()
    normalized_value = value.strip()

    if normalized_name == "cookie":
        cookies.update(_parse_cookie_pairs(normalized_value))
    elif normalized_name in _SAFE_REQUEST_HEADERS:
        headers[normalized_name] = normalized_value


def _parse_cookie_pairs(value: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for raw_part in value.split(";"):
        part = raw_part.strip()
        if not part:
            continue
        if "=" not in part:
            raise SessionInputError("Malformed cookie pair.")
        name, cookie_value = part.split("=", 1)
        name = name.strip()
        if not name:
            raise SessionInputError("Cookie name must not be empty.")
        cookies[name] = cookie_value.strip()

    if not cookies:
        raise SessionInputError("No cookie pairs were found.")
    return cookies


def _next_value(tokens: list[str], index: int, option: str) -> tuple[str, int]:
    value_index = index + 1
    if value_index >= len(tokens):
        raise SessionInputError(f"Missing value for {option}.")
    return tokens[value_index], value_index + 1


def _normalize_host(url_or_host: str) -> str:
    candidate = url_or_host.strip().lower()
    if "://" in candidate:
        candidate = (urlparse(candidate).hostname or "").lower()
    else:
        candidate = candidate.split(":", 1)[0]
    return candidate.lstrip(".")


def _require_allowed_host(url_or_host: str) -> None:
    if not is_allowed_hh_host(url_or_host):
        raise SessionInputError("Session input must target an allowed non-API HH host.")


def _looks_like_curl(text: str) -> bool:
    first_token = text.lstrip().split(maxsplit=1)[0] if text.strip() else ""
    return first_token.lower() == "curl"


def _looks_like_netscape_cookie_jar(text: str) -> bool:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(_NETSCAPE_HTTPONLY_PREFIX):
            stripped = stripped[len(_NETSCAPE_HTTPONLY_PREFIX) :]
        elif stripped.startswith("#"):
            continue
        return len(stripped.split("\t")) == 7
    return False
