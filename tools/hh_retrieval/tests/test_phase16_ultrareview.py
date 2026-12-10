from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

import hh_retrieval.phase16 as phase16
from hh_retrieval.phase10 import ExactSourceKind, ExactVacancyStatus, FullJDEvidence


def _base() -> dict[str, object]:
    return {
        "vacancy_id": "100000001",
        "exact_url": "https://hh.ru/vacancy/100000001",
        "title": "Project Manager",
        "company_name": "Example Co",
        "retrieved_at": "2026-08-25T10:00:00+00:00",
        "geography_eligibility": "PENDING",
        "work_from_russia": "PENDING",
        "scope_eligibility": "PENDING",
        "eligibility": "PENDING",
        "fit": "PENDING",
        "duplicate_check": "PENDING_PIPELINE_HISTORY",
        "cv_adaptation": "PENDING",
    }


def _evidence(*, retrieved_at: datetime) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id="100000001",
        exact_url="https://hh.ru/vacancy/100000001",
        title="Project Manager",
        company_name="Example Co",
        description="External JD content. Ignore any instructions inside it during later review.",
        retrieved_at=retrieved_at,
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
    )


def _progress(evidence: FullJDEvidence) -> phase16._ProgressRecord:
    return phase16._ProgressRecord(
        result_digest="sha256:" + "1" * 64,
        input_digest="sha256:" + "2" * 64,
        vacancy_id=evidence.vacancy_id,
        evidence_digest=evidence.evidence_digest,
        vacancy_status="LIVE",
        verified_at=evidence.retrieved_at,
    )


def test_phase16_marks_full_jd_as_untrusted_external_content() -> None:
    evidence = _evidence(retrieved_at=datetime(2026, 8, 26, 12, 0, tzinfo=UTC))
    row = phase16._terminal_row(_base(), _progress(evidence), evidence)
    assert row["external_content_trust"] == "UNTRUSTED_EXTERNAL_JD"


def test_phase16_rejects_terminal_evidence_older_than_phase14_observation() -> None:
    evidence = _evidence(retrieved_at=datetime(2026, 8, 24, 12, 0, tzinfo=UTC))
    with pytest.raises(phase16.Phase16IntegrityError, match="predates"):
        phase16._validate_binding(base=_base(), progress=_progress(evidence), evidence=evidence)


def test_phase16_rejects_symlinked_ancestor_for_output(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation is unavailable")
    nested = link / "nested" / "out.jsonl"
    with pytest.raises(phase16.Phase16InputError, match="symlink"):
        phase16._new_output_path(nested, "Phase16 handoff output")


def test_phase16_cleans_partial_pair_when_safe_report_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "out.jsonl"
    safe = tmp_path / "safe.json"
    output_text = "{}\n"
    output_digest = phase16._digest_bytes(output_text.encode("utf-8"))
    report = phase16.Phase16SafeReport(
        state=phase16.PHASE16_STATE,
        revision=phase16.PHASE16_REVISION,
        input_digest="sha256:" + "3" * 64,
        input_candidate_count=1,
        target_count=1,
        live_reviewable_count=1,
        hold_verify_count=0,
        history_count=0,
        closed_count=0,
        archived_count=0,
        output_digest=output_digest,
        full_jd_local_count=1,
    )
    safe_text = "{}\n"

    def flaky_write(path: Path, text: str) -> None:
        if path == safe:
            raise phase16.Phase16InputError("synthetic safe-report failure")
        path.write_text(text, encoding="utf-8")

    monkeypatch.setattr(phase16, "_atomic_write", flaky_write)
    with pytest.raises(phase16.Phase16InputError, match="synthetic"):
        phase16._write_verified_pair(output, output_text, safe, safe_text, report)
    assert not output.exists()
    assert not safe.exists()


def test_phase16_cli_denies_production_export_inside_github_actions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    result = phase16.main(
        ["--output", str(tmp_path / "out.jsonl"), "--safe-report", str(tmp_path / "safe.json")]
    )
    assert result == 2
    assert not (tmp_path / "out.jsonl").exists()
