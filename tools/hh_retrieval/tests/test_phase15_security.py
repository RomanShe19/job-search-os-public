from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from hh_retrieval.phase10 import Phase10GroundTruthStore
from hh_retrieval.phase15 import (
    PHASE15_REVISION,
    PHASE15_STATE_PREFLIGHT,
    Phase15InputError,
    Phase15ProgressStore,
    Phase15SafeReport,
    load_config,
    validate_phase14_input,
)
from hh_retrieval.phase15_bootstrap import Phase15BootstrapError, bootstrap


def _row(vacancy_id: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "integration_revision": "phase14-sourcing-handoff-v1",
        "source": "HH",
        "source_class": "HH",
        "vacancy_id": vacancy_id,
        "company_name": f"Company {vacancy_id}",
        "title": f"Project Manager {vacancy_id}",
        "exact_url": f"https://hh.ru/vacancy/{vacancy_id}",
        "retrieved_at": "2026-08-25T08:00:00Z",
        "verified_at": None,
        "live_status": "UNVERIFIED",
        "area": "Москва",
        "work_format": None,
        "salary": None,
        "published_at": None,
        "updated_at": None,
        "full_jd": None,
        "full_jd_source_kind": None,
        "source_run_id": "phase14-test",
        "retrieval_lineage": [],
        "completeness_context": "MVP_BOUNDED_RETRIEVAL_ACCEPTED_WITH_KNOWN_LIMITATION",
        "geography_eligibility": "PENDING",
        "work_from_russia": "PENDING",
        "scope_eligibility": "PENDING",
        "eligibility": "PENDING",
        "fit": "PENDING",
        "duplicate_check": "PENDING_PIPELINE_HISTORY",
        "cv_adaptation": "PENDING",
        "handoff_state": "NORMALIZED",
    }


def _write_handoff_pair(tmp_path: Path) -> tuple[Path, Path]:
    handoff = tmp_path / "handoff.jsonl"
    text = json.dumps(
        _row("101"), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ) + "\n"
    handoff.write_text(text, encoding="utf-8", newline="\n")
    digest = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    report = tmp_path / "safe-report.json"
    report.write_text(
        json.dumps(
            {
                "candidate_count": 1,
                "output_digest": digest,
                "pipeline_write_count": 0,
                "ready_write_count": 0,
                "network_requests_performed": 0,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return handoff, report


def _digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _symlink(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation unavailable on this platform: {exc}")


def test_phase15_rejects_symlink_handoff_before_resolving_it(tmp_path: Path) -> None:
    handoff, report = _write_handoff_pair(tmp_path)
    link = tmp_path / "handoff-link.jsonl"
    _symlink(link, handoff)

    with pytest.raises(Phase15InputError, match="non-symlink"):
        validate_phase14_input(handoff_path=link, safe_report_path=report)


def test_phase15_progress_store_rejects_symlink_target(tmp_path: Path) -> None:
    target = (tmp_path / "progress-real.sqlite3").resolve()
    Phase15ProgressStore(target)
    link = tmp_path / "progress-link.sqlite3"
    _symlink(link, target)

    with pytest.raises(Phase15InputError, match="symbolic link"):
        Phase15ProgressStore(link.absolute())


def test_phase15_config_rejects_symlink_safe_report_directory(tmp_path: Path) -> None:
    handoff, report = _write_handoff_pair(tmp_path)
    phase10 = (tmp_path / "phase10.sqlite3").resolve()
    Phase10GroundTruthStore(phase10)
    session = (tmp_path / "session.dpapi").resolve()
    session.write_bytes(b"fake")
    real_reports = (tmp_path / "real-reports").resolve()
    real_reports.mkdir()
    reports_link = tmp_path / "reports-link"
    _symlink(reports_link, real_reports, target_is_directory=True)
    config = (tmp_path / "config.json").resolve()
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "handoff_path": str(handoff.resolve()),
                "phase14_safe_report_path": str(report.resolve()),
                "phase10_store_path": str(phase10),
                "progress_store_path": str((tmp_path / "progress.sqlite3").resolve()),
                "session_secret_path": str(session),
                "safe_report_dir": str(reports_link.absolute()),
                "excluded_vacancy_ids": [],
                "expected_target_count": 1,
                "inter_request_delay_seconds": 2.0,
                "reuse_ttl_hours": 24.0,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(Phase15InputError, match="symbolic link"):
        load_config(config)


def test_phase15_bootstrap_rejects_symlink_config_before_secret_handling(tmp_path: Path) -> None:
    handoff, report = _write_handoff_pair(tmp_path)
    phase10 = (tmp_path / "phase10.sqlite3").resolve()
    Phase10GroundTruthStore(phase10)
    real_config = tmp_path / "real-config.json"
    real_config.write_text("{}", encoding="utf-8")
    config_link = tmp_path / "config-link.json"
    _symlink(config_link, real_config)

    with pytest.raises(Phase15BootstrapError, match="symbolic link"):
        bootstrap(
            runtime_root=tmp_path,
            handoff_path=handoff,
            phase14_safe_report_path=report,
            phase10_store_path=phase10,
            config_path=config_link,
            progress_store_path=tmp_path / "progress.sqlite3",
            session_secret_path=tmp_path / "session.dpapi",
            safe_report_dir=tmp_path / "reports",
            excluded_vacancy_ids=(),
            expected_input_digest=_digest(handoff),
            expected_target_count=1,
            raw_session=None,
            reuse_existing_session_vault=True,
            replace_session_vault=False,
        )


def test_phase15_bootstrap_rejects_symlink_session_vault_before_unseal(tmp_path: Path) -> None:
    handoff, report = _write_handoff_pair(tmp_path)
    phase10 = (tmp_path / "phase10.sqlite3").resolve()
    Phase10GroundTruthStore(phase10)
    real_session = tmp_path / "real-session.dpapi"
    real_session.write_bytes(b"not-a-real-vault")
    session_link = tmp_path / "session-link.dpapi"
    _symlink(session_link, real_session)

    with pytest.raises(Phase15BootstrapError, match="symbolic link"):
        bootstrap(
            runtime_root=tmp_path,
            handoff_path=handoff,
            phase14_safe_report_path=report,
            phase10_store_path=phase10,
            config_path=tmp_path / "config.json",
            progress_store_path=tmp_path / "progress.sqlite3",
            session_secret_path=session_link,
            safe_report_dir=tmp_path / "reports",
            excluded_vacancy_ids=(),
            expected_input_digest=_digest(handoff),
            expected_target_count=1,
            raw_session=None,
            reuse_existing_session_vault=True,
            replace_session_vault=False,
        )


def test_phase15_bootstrap_rejects_input_digest_drift_before_secret_handling(tmp_path: Path) -> None:
    handoff, report = _write_handoff_pair(tmp_path)
    phase10 = (tmp_path / "phase10.sqlite3").resolve()
    Phase10GroundTruthStore(phase10)

    with pytest.raises(Phase15BootstrapError, match="accepted input digest"):
        bootstrap(
            runtime_root=tmp_path,
            handoff_path=handoff,
            phase14_safe_report_path=report,
            phase10_store_path=phase10,
            config_path=tmp_path / "config.json",
            progress_store_path=tmp_path / "progress.sqlite3",
            session_secret_path=tmp_path / "session.dpapi",
            safe_report_dir=tmp_path / "reports",
            excluded_vacancy_ids=(),
            expected_input_digest="sha256:" + "0" * 64,
            expected_target_count=1,
            raw_session=None,
            reuse_existing_session_vault=True,
            replace_session_vault=False,
        )


def test_phase15_bootstrap_rejects_target_count_drift_before_secret_handling(tmp_path: Path) -> None:
    handoff, report = _write_handoff_pair(tmp_path)
    phase10 = (tmp_path / "phase10.sqlite3").resolve()
    Phase10GroundTruthStore(phase10)

    with pytest.raises(Phase15BootstrapError, match="accepted target count"):
        bootstrap(
            runtime_root=tmp_path,
            handoff_path=handoff,
            phase14_safe_report_path=report,
            phase10_store_path=phase10,
            config_path=tmp_path / "config.json",
            progress_store_path=tmp_path / "progress.sqlite3",
            session_secret_path=tmp_path / "session.dpapi",
            safe_report_dir=tmp_path / "reports",
            excluded_vacancy_ids=(),
            expected_input_digest=_digest(handoff),
            expected_target_count=0,
            raw_session=None,
            reuse_existing_session_vault=True,
            replace_session_vault=False,
        )


def test_phase15_safe_report_surface_has_no_vacancy_identity_or_url_fields() -> None:
    report = Phase15SafeReport(
        state=PHASE15_STATE_PREFLIGHT,
        revision=PHASE15_REVISION,
        input_digest="sha256:" + "a" * 64,
        input_candidate_count=484,
        excluded_count=1,
        target_count=483,
        terminal_count=0,
        live_count=0,
        closed_count=0,
        archived_count=0,
        unresolved_count=0,
        remaining_unattempted_count=483,
        reused_count=0,
        network_requests_performed=0,
        session_state="LOCAL_SESSION_PARSED",
        circuit_open=False,
        circuit_failure=None,
        failure_counts={},
    )
    payload = report.as_dict()
    forbidden_fragments = ("vacancy", "exact_url", "cookie", "authorization", "full_jd")
    assert not any(
        fragment in key.casefold()
        for key in payload
        for fragment in forbidden_fragments
    )
    assert report.pipeline_write_count == 0
    assert report.ready_write_count == 0
    assert report.auto_apply_count == 0
