from __future__ import annotations

import json
from datetime import UTC
from pathlib import Path

from hh_retrieval.browser_exact_transport import (
    BrowserExactFetchOutcome,
    ExactTerminalObservation,
)
from hh_retrieval.phase10 import ExactVacancyStatus
from hh_retrieval.qualification_models import SemanticDecisionKind
from hh_retrieval.verification_models import VerificationCandidateState
from hh_retrieval.verification_service import verify
from hh_retrieval.verification_state import (
    phase10_store_path,
    read_results_bytes,
    read_verification_manifest,
    validate_verification_root,
)
from tests.qualification_helpers import NOW
from tests.test_verification_service import _FinalVerifier, _SemanticVerifier, _setup


class _RestrictedFetcher:
    def __init__(self, vacancy_id: str) -> None:
        self.vacancy_id = vacancy_id
        self.calls: list[str] = []

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        assert request.vacancy_id == self.vacancy_id
        return BrowserExactFetchOutcome(
            evidence=None,
            failure=None,
            attempts=1,
            terminal_observation=ExactTerminalObservation(
                vacancy_id=request.vacancy_id,
                exact_url=request.exact_url,
                vacancy_status=ExactVacancyStatus.ARCHIVED,
                observed_at=NOW.astimezone(UTC),
                reason_code="BROWSER_ACCESS_RESTRICTED",
            ),
        )


def test_restricted_exact_terminal_is_archived_skip_without_fake_jd_or_semantic(
    tmp_path: Path,
) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path, {"136937530": SemanticDecisionKind.ACTIONABLE}
    )
    fetcher = _RestrictedFetcher("136937530")
    semantic = _SemanticVerifier({})
    final = _FinalVerifier()

    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        now=NOW,
        fetcher=fetcher,
        semantic_verifier=semantic,
        final_verifier=final,
        sleeper=lambda _: None,
    )

    assert result.counts["skip_closed"] == 1
    assert result.ready_ids == ()
    assert result.hold_ids == ()
    assert result.pipeline_packet_ref is None
    assert semantic.calls == []
    assert final.calls == []

    root = validate_verification_root(vroot)
    manifest = read_verification_manifest(root, result.verification_id or "")
    row = json.loads(read_results_bytes(root, result.verification_id or "").decode().strip())
    assert row["state"] == VerificationCandidateState.SKIP_CLOSED.value
    assert row["vacancy_status"] == ExactVacancyStatus.ARCHIVED.value
    assert row["evidence_digest"] is None
    assert row["source_failure"] == "BROWSER_ACCESS_RESTRICTED"
    assert manifest["pipeline_handoff_count"] == 0
    assert manifest["runtime_summary"]["semantic_calls"] == 0

    # Restricted terminal pages are not laundered into immutable full-JD evidence.
    phase10_path = phase10_store_path(root)
    assert phase10_path.is_file()
    import sqlite3

    with sqlite3.connect(phase10_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM full_jd_evidence").fetchone()[0]
    assert count == 0
