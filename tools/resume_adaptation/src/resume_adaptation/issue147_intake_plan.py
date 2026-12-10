"""Pure deterministic sparse-cell planner for issue 147 intake proposals.

This module constructs request data only. It performs no reads, writes, qualification,
executor/authority checks, or evidence acceptance; callers own upstream validation.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from .semantic_sheets_host import PIPELINE_SHEET_ID


@dataclass(frozen=True, slots=True)
class IntakeProposal:
    batch_id: str
    opportunity_id: str
    company: str
    title: str
    exact_hh_url: str
    vacancy_id: str
    checked_date: str
    geography: str
    wfr_status: str
    fit: str
    priority: str
    track: str
    adaptation: str
    next_action: str
    notes: str
    discovery_date: str
    source_scope: str
    source_sha256: str
    review_binding: str
    review_url: str = ""
    critical_unknown: bool = False


class IntakePlanError(ValueError):
    """Proposal is not valid for deterministic intake planning."""


_PROTECTED = frozenset({16, 18, 19, 21, 26, 27, 28, *range(30, 38)})
_OPP_ID = re.compile(r"^OPP-[0-9]{4,}$")
_SOURCE_SHA = re.compile(r"^(?:sha256:)?[0-9a-fA-F]{64}$")


def _iso_date(value: str, name: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise IntakePlanError(f"{name} must be an ISO date")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise IntakePlanError(f"{name} must be a valid calendar date") from exc


def _hh_identity(url: str, opportunity_id: str, vacancy_id: str) -> None:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        valid_authority = (parsed.username is None and parsed.password is None and
                           parsed.port is None and host in {"hh.ru", "www.hh.ru"})
    except ValueError:
        valid_authority = False
        parsed = urlsplit("")
    match = re.fullmatch(r"/vacancy/([0-9]+)", parsed.path)
    if (parsed.scheme != "https" or not valid_authority or not match or parsed.query or
            parsed.fragment or not isinstance(opportunity_id, str) or
            not _OPP_ID.fullmatch(opportunity_id) or not isinstance(vacancy_id, str) or
            not re.fullmatch(r"[0-9]+", vacancy_id) or match.group(1) != vacancy_id):
        raise IntakePlanError("exact HH URL must match vacancy_id; opportunity_id must be literal OPP identity")


def _cell(row: int, column: int, value: Any) -> dict[str, object]:
    if column in _PROTECTED or value is None:
        raise IntakePlanError("unsafe cell in intake plan")
    return {
        "updateCells": {
            "range": {"sheetId": PIPELINE_SHEET_ID, "startRowIndex": row - 1,
                      "endRowIndex": row, "startColumnIndex": column,
                      "endColumnIndex": column + 1},
            "rows": [{"values": [{"userEnteredValue":
                                      {"boolValue": value} if isinstance(value, bool)
                                      else {"stringValue": value}}]}],
            "fields": "userEnteredValue",
        }
    }


def build_intake_plan(proposal: IntakeProposal, target_row: int) -> list[dict[str, object]]:
    """Return one sparse updateCells request per intake-owned cell; never execute them."""
    if not isinstance(proposal, IntakeProposal):
        raise IntakePlanError("proposal must be an explicitly typed IntakeProposal")
    if type(target_row) is not int or target_row < 2:
        raise IntakePlanError("target row must be an integer >= 2")
    for name in ("batch_id", "company", "title", "geography", "track", "next_action",
                 "notes", "source_scope", "review_binding"):
        value = getattr(proposal, name)
        if not isinstance(value, str) or not value.strip():
            raise IntakePlanError(f"{name} is required")
    _hh_identity(proposal.exact_hh_url, proposal.opportunity_id, proposal.vacancy_id)
    _iso_date(proposal.checked_date, "checked_date")
    _iso_date(proposal.discovery_date, "discovery_date")
    if proposal.fit not in {"APPLY", "STRETCH"}:
        raise IntakePlanError("fit must be APPLY or STRETCH")
    if proposal.critical_unknown is not False:
        raise IntakePlanError("critical unknown blocks intake planning")
    if proposal.wfr_status not in {"Не требуется", "Подтверждено"}:
        raise IntakePlanError("WFR status must be explicitly confirmed or not required")
    if proposal.priority not in {"P1", "P2"}:
        raise IntakePlanError("priority must be P1 or P2")
    if proposal.adaptation not in {"Не нужна", "Лёгкая", "Существенная"}:
        raise IntakePlanError("unsupported adaptation value")
    if not isinstance(proposal.source_sha256, str) or not _SOURCE_SHA.fullmatch(proposal.source_sha256):
        raise IntakePlanError("source_sha256 must be a SHA-256 string")
    if proposal.review_url and (not isinstance(proposal.review_url, str) or
                                urlsplit(proposal.review_url).scheme not in {"http", "https"} or
                                not urlsplit(proposal.review_url).netloc):
        raise IntakePlanError("review_url must be blank or an HTTP(S) URL")

    cells: list[tuple[int, Any]] = [
        (0, proposal.batch_id), (1, proposal.company), (2, proposal.title),
        (3, proposal.track), (4, "hh.ru"), (5, "hh.ru"), (6, proposal.exact_hh_url),
        (7, proposal.checked_date), (8, proposal.geography), (9, "Подходит"),
        (10, proposal.wfr_status), (11, "Активна"), (12, "Входит"), (13, "Допущена"),
        (14, "Откликаться" if proposal.fit == "APPLY" else "С натяжкой"),
        (15, "Не дубль"), (17, proposal.adaptation), (20, "К отклику"),
        (22, proposal.next_action), (23, proposal.notes), (24, proposal.opportunity_id),
        (25, proposal.priority), (29, proposal.discovery_date), (38, False),
        (39, proposal.review_url),
    ]
    assert all(column not in _PROTECTED and value is not None for column, value in cells)
    return [_cell(target_row, column, value) for column, value in cells]
