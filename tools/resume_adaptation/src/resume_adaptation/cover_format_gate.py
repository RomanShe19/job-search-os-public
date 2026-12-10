"""Mandatory Russian outbound cover typography/structure. User correction 2026-10-08.

A strong substantive opening follows a polite standalone greeting; the greeting
is not a vacuous meta-fit opener. Preserve exact multi-paragraph payload.
Historical already-sent letters are IMMUTABLE; this is forward-only.
"""
from __future__ import annotations

import re

CLOSING = "Буду рад обсудить мой опыт и ваши задачи на интервью."
GREETING = "Здравствуйте!"
_BLOCKED_OPENING = re.compile(
    r"^(?:заинтересовала\b|заинтересовал\b|откликаюсь на вакансию\b|"
    r"хочу рассмотреть позицию\b|меня заинтересовала\b)",
    re.IGNORECASE,
)


class CoverFormatError(ValueError):
    """A new letter must not be bound/sent before user-approved formatting."""


def validate_cover_format(text: object) -> str:
    """Validate raw outbound Russian cover bytes; do not silently reformat them.

    Four to six visibly separated paragraphs: standalone greeting, 2-4 factual
    paragraphs and standalone canonical closing. A blank line is required
    between paragraphs so that HH preserves the intended reading rhythm.
    """
    if not isinstance(text, str) or not text.strip():
        raise CoverFormatError("COVER_FORMAT_TEXT_MISSING")
    if "\r" in text:
        raise CoverFormatError("COVER_FORMAT_USE_LF_ONLY")
    if text != text.strip():
        raise CoverFormatError("COVER_FORMAT_OUTER_WHITESPACE")
    if "\t" in text or "\u00a0" in text:
        raise CoverFormatError("COVER_FORMAT_CONTROL_WHITESPACE")
    if "\n\n" not in text:
        raise CoverFormatError("COVER_FORMAT_PARAGRAPHS_MISSING")
    if "\n\n\n" in text:
        raise CoverFormatError("COVER_FORMAT_EXCESS_BLANK_LINES")
    paragraphs = text.split("\n\n")
    if any(not p.strip() or "\n" in p or p != p.strip() for p in paragraphs):
        raise CoverFormatError("COVER_FORMAT_PARAGRAPHS_UNBOUND")
    if paragraphs[0] != GREETING:
        raise CoverFormatError("COVER_FORMAT_GREETING_REQUIRED")
    if paragraphs[-1] != CLOSING:
        raise CoverFormatError("COVER_FORMAT_CANONICAL_CLOSING_REQUIRED")
    body = paragraphs[1:-1]
    if not 2 <= len(body) <= 4:
        raise CoverFormatError("COVER_FORMAT_BODY_PARAGRAPHS_REQUIRED")
    if any(len(p) < 35 or len(p) > 850 for p in body):
        raise CoverFormatError("COVER_FORMAT_PARAGRAPH_LENGTH_UNSUITABLE")
    if _BLOCKED_OPENING.search(body[0]):
        raise CoverFormatError("COVER_FORMAT_SUBSTANTIVE_FIRST_SENTENCE_REQUIRED")
    return text
