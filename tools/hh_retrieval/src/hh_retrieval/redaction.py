from __future__ import annotations

import re
from collections.abc import Mapping


REDACTED = "<redacted>"
SENSITIVE_HEADER_NAMES = {
    "authorization",
    "cookie",
    "proxy-authorization",
    "x-xsrf-token",
    "x-csrf-token",
}
SENSITIVE_COOKIE_NAMES = {
    "hhtoken",
    "_xsrf",
    "crypted_id",
    "crypted_hhuid",
    "hhuid",
}

_HEADER_RE = re.compile(
    r"(?im)^(authorization|cookie|proxy-authorization|x-xsrf-token|x-csrf-token)\s*:\s*[^\r\n]+"
)
_CURL_COOKIE_ARG_RE = re.compile(
    r'''(?ix)(--cookie|-b)\s+(?:"[^"]*"|'[^']*'|[^\s]+)'''
)
_CURL_SENSITIVE_HEADER_ARG_RE = re.compile(
    r'''(?ix)(--header|-H)\s+(?:
        "(?:cookie|authorization|proxy-authorization|x-xsrf-token|x-csrf-token)\s*:[^"]*"
        |
        '(?:cookie|authorization|proxy-authorization|x-xsrf-token|x-csrf-token)\s*:[^']*'
        |
        (?:cookie|authorization|proxy-authorization|x-xsrf-token|x-csrf-token)\s*:[^\s]+
    )'''
)


def redact_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        key: REDACTED if key.lower() in SENSITIVE_HEADER_NAMES else value
        for key, value in headers.items()
    }


def redact_text(text: str) -> str:
    redacted = _HEADER_RE.sub(lambda match: f"{match.group(1)}: {REDACTED}", text)
    redacted = _CURL_COOKIE_ARG_RE.sub(
        lambda match: f"{match.group(1)} {REDACTED}",
        redacted,
    )
    redacted = _CURL_SENSITIVE_HEADER_ARG_RE.sub(
        lambda match: f"{match.group(1)} {REDACTED}",
        redacted,
    )
    for cookie_name in SENSITIVE_COOKIE_NAMES:
        pattern = re.compile(
            rf"(?i)(?<![A-Za-z0-9_.-])({re.escape(cookie_name)})=([^;\s'\"]+)"
        )
        redacted = pattern.sub(rf"\1={REDACTED}", redacted)
    return redacted


def safe_exception_message(exc: BaseException) -> str:
    return redact_text(str(exc))
