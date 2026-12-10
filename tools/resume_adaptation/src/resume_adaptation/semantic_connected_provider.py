"""#137 one logical authenticated HH + connected-Sheets provider composition.

Not a standalone credential-bearing CLI. The ChatGPT host supplies its
connected Google Drive port and independently authenticated HH implementation.
Production completeness requires actual host calls and after-write receipts.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Protocol

from .batch_execution import StagedReadback
from .semantic_pool import FamilyAssignment, QualifiedJD
from .semantic_sheets_host import ConnectedHSTStage


class AuthorizedHHSource(Protocol):
    """Host must instantiate from current authenticated HH, not local fixture."""

    def pipeline_rows(self, opp: str) -> list[dict[str, object]]: ...
    def applicationlog_contains(self, opp: str) -> bool: ...
    def fresh_qualified_jd(self, opp: str) -> QualifiedJD: ...
    def hh_form(self, opp: str, vacancy_id: str) -> Mapping[str, object]: ...
    def observed_frozen_resume(self, hh_resume_id: str) -> Mapping[str, object]: ...
    def reviewed_cover(self, opp: str, vacancy_id: str) -> tuple[str, Mapping[str, object]]: ...
    def bind_cover(
        self, opp: str, vacancy_id: str, assignment: FamilyAssignment, cover: str,
    ) -> str: ...


@dataclass(slots=True)
class ConnectedSemanticProvider:
    """Production assembly; call semantic_operator.execute **once** per run.

    This class cannot confer 'connected' status on an offline mock; real
    acceptance additionally demands host's authenticated IO receipts.
    """
    source: AuthorizedHHSource
    sheets: ConnectedHSTStage

    def pipeline_rows(self, opp: str) -> list[dict[str, object]]:
        return self.source.pipeline_rows(opp)

    def applicationlog_contains(self, opp: str) -> bool:
        return self.source.applicationlog_contains(opp)

    def fresh_qualified_jd(self, opp: str) -> QualifiedJD:
        return self.source.fresh_qualified_jd(opp)

    def hh_form(self, opp: str, vacancy_id: str) -> Mapping[str, object]:
        return self.source.hh_form(opp, vacancy_id)

    def observed_frozen_resume(self, hh_resume_id: str) -> Mapping[str, object]:
        return self.source.observed_frozen_resume(hh_resume_id)

    def reviewed_cover(
        self, opp: str, vacancy_id: str,
    ) -> tuple[str, Mapping[str, object]]:
        return self.source.reviewed_cover(opp, vacancy_id)

    def bind_cover(
        self, opp: str, vacancy_id: str, assignment: FamilyAssignment, cover: str,
    ) -> str:
        return self.source.bind_cover(opp, vacancy_id, assignment, cover)

    def stage_hst(
        self, row: dict[str, object], date: str, version: str, cover: str,
    ) -> StagedReadback:
        return self.sheets.stage_hst(
            row, date, version, cover,
            applicationlog_contains=self.source.applicationlog_contains,
        )
