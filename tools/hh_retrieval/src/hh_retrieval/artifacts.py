from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Mapping

from .contracts import FailureKind


VACANCY_FIELD_ALLOWLIST = frozenset(
    {
        "vacancy_id",
        "title",
        "company_id",
        "company_name",
        "area",
        "work_format",
        "schedule",
        "salary",
        "published_at",
        "updated_at",
        "exact_url",
        "retrieved_at",
        "source_query_ids",
        "transport",
        "description",
        "is_live",
    }
)
_SAFE_SCALAR_TYPES = (str, int, float, bool, datetime, type(None))


class UnsafeArtifactValue(ValueError):
    """Raised when an allowlisted field still contains an unsafe nested payload."""


@dataclass(frozen=True, slots=True)
class SafeRunReport:
    run_id: str
    scope_revision: str
    generated_at: datetime
    pages_requested: int
    pages_ok: int
    raw_cards: int
    unique_vacancy_ids: int
    failures: tuple[FailureKind, ...] = ()

    def as_safe_dict(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "scope_revision": self.scope_revision,
            "generated_at": self.generated_at,
            "pages_requested": self.pages_requested,
            "pages_ok": self.pages_ok,
            "raw_cards": self.raw_cards,
            "unique_vacancy_ids": self.unique_vacancy_ids,
            "failures": tuple(failure.value for failure in self.failures),
        }


def sanitize_vacancy_fields(fields: Mapping[str, object]) -> dict[str, object]:
    """Return only allowlisted, normalized values safe to leave the local runner."""
    sanitized: dict[str, object] = {}
    for key, value in fields.items():
        if key not in VACANCY_FIELD_ALLOWLIST:
            continue
        if key == "source_query_ids":
            if not isinstance(value, (tuple, list)) or not all(
                isinstance(item, str) for item in value
            ):
                raise UnsafeArtifactValue("source_query_ids must contain only strings")
            sanitized[key] = tuple(value)
            continue
        if not isinstance(value, _SAFE_SCALAR_TYPES):
            raise UnsafeArtifactValue(f"unsafe nested value for allowlisted field: {key}")
        sanitized[key] = value
    return sanitized
