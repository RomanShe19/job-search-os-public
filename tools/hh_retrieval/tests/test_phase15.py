from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import (
    ExactFetchOutcome,
    ExactSourceKind,
    ExactVacancyStatus,
    FullJDEvidence,
    Phase10GroundTruthStore,
)
from hh_retrieval.phase15 import (
    PHASE15_STATE_COMPLETE,
    PHASE15_STATE_PARTIAL,
    PHASE15_STATE_STOPPED,
    Phase15InputError,
    Phase15IntegrityError,
    Phase15ProgressStore,
    load_config,
    validate_phase14_input,
    verify_candidates,
)
from hh_retrieval.phase15_secret import seal_session_secret, unseal_session_secret
from hh_retrieval.runtime import LiveNetworkDenied, RuntimePolicy, require_live_hh_allowed


def _row(vacancy_id: str, *, retrieved_at: str = "2026-08-25T08:00:00Z") -> dict[str, object]:
    return {
        "schema_version": 1,
        "integration_revision": "phase14-sourcing-handoff-v1",
        "source": "HH",
        "source_class": "HH",
        "vacancy_id": vacancy_id,
        "company_name": f"Company {vacancy_id}",
        "title": f"Project Manager {vacancy_id}",
        "exact_url": f"https://hh.ru/vacancy/{vacancy_id}",
        "retrieved_at": retrieved_at,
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


def _write_handoff_pair(tmp_path: Path, rows: list[dict[str, object]]) -> tuple[Path, Path, str]:
    handoff = tmp_path / "handoff.jsonl"
    text = "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for row in rows
    )
    handoff.write_text(text, encoding="utf-8", newline="\n")
    digest = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    report = tmp_path / "safe-report.json"
    report.write_text(
        json.dumps(
            {
                "candidate_count": len(rows),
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
    return handoff, report, digest


def _candidate_pair(tmp_path: Path):
    handoff, report, digest = _write_handoff_pair(tmp_path, [_row("101"), _row("102")])
    candidates, actual = validate_phase14_input(
        handoff_path=handoff,
        safe_report_path=report,
    )
    assert actual == digest
    return candidates, digest


def _evidence(candidate, status: ExactVacancyStatus, when: datetime) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id=candidate.vacancy_id,
        exact_url=candidate.exact_url,
        title=candidate.title,
        company_name=candidate.company_name,
        description="<p>Full JD</p>",
        retrieved_at=when,
        vacancy_status=status,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
    )


@dataclass
class _Circuit:
    is_open: bool = False
    failure: FailureKind | None = None


class _Fetcher:
    def __init__(self, outcomes: list[ExactFetchOutcome]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[str] = []
        self.circuit = _Circuit()

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        outcome = self.outcomes.pop(0)
        if outcome.failure in {
            FailureKind.SESSION_EXPIRED,
            FailureKind.SESSION_INVALID,
            FailureKind.SESSION_CHALLENGED,
            FailureKind.RATE_LIMITED,
        }:
            self.circuit.is_open = True
            self.circuit.failure = outcome.failure
        return outcome


def test_runtime_allows_explicit_self_hosted_actions_only_with_github_runner_environment() -> None:
    policy = RuntimePolicy(
        execution_mode="self_hosted_actions",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
        self_hosted_actions_allowed=True,
    )
    require_live_hh_allowed(
        policy,
        environ={
            "CI": "true",
            "GITHUB_ACTIONS": "true",
            "RUNNER_ENVIRONMENT": "self-hosted",
        },
    )


def test_runtime_still_rejects_cloud_ci_even_when_live_flags_are_true() -> None:
    policy = RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )
    with pytest.raises(LiveNetworkDenied, match="CI/cloud"):
        require_live_hh_allowed(
            policy,
            environ={"CI": "true", "GITHUB_ACTIONS": "true"},
        )


def test_runtime_rejects_self_hosted_mode_without_github_runner_environment() -> None:
    policy = RuntimePolicy(
        execution_mode="self_hosted_actions",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
        self_hosted_actions_allowed=True,
    )
    with pytest.raises(LiveNetworkDenied, match="self-hosted runner environment"):
        require_live_hh_allowed(
            policy,
            environ={"CI": "true", "GITHUB_ACTIONS": "true"},
        )


def test_runtime_rejects_github_hosted_runner_even_with_spoofed_legacy_marker() -> None:
    policy = RuntimePolicy(
        execution_mode="self_hosted_actions",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
        self_hosted_actions_allowed=True,
    )
    with pytest.raises(LiveNetworkDenied, match="self-hosted runner environment"):
        require_live_hh_allowed(
            policy,
            environ={
                "CI": "true",
                "GITHUB_ACTIONS": "true",
                "RUNNER_ENVIRONMENT": "github-hosted",
                "HH_RUNNER_ENVIRONMENT": "self-hosted",
            },
        )


def test_phase15_validates_phase14_digest_and_candidate_contract(tmp_path: Path) -> None:
    handoff, report, digest = _write_handoff_pair(tmp_path, [_row("101"), _row("102")])
    candidates, actual = validate_phase14_input(
        handoff_path=handoff,
        safe_report_path=report,
    )
    assert actual == digest
    assert [item.vacancy_id for item in candidates] == ["101", "102"]


def test_phase15_rejects_mutated_phase14_handoff(tmp_path: Path) -> None:
    handoff, report, _ = _write_handoff_pair(tmp_path, [_row("101")])
    handoff.write_text(
        json.dumps(_row("102"), sort_keys=True) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(Phase15IntegrityError, match="digest"):
        validate_phase14_input(handoff_path=handoff, safe_report_path=report)


def test_phase15_rejects_downstream_decision_in_input(tmp_path: Path) -> None:
    row = _row("101")
    row["fit"] = "APPLY"
    handoff, report, _ = _write_handoff_pair(tmp_path, [row])
    with pytest.raises(Phase15InputError, match="downstream decision"):
        validate_phase14_input(handoff_path=handoff, safe_report_path=report)


def test_phase15_complete_run_persists_terminal_evidence_and_counts_requests(tmp_path: Path) -> None:
    candidates, digest = _candidate_pair(tmp_path)
    phase10_store = Phase10GroundTruthStore(tmp_path / "phase10.sqlite3")
    progress = Phase15ProgressStore((tmp_path / "progress.sqlite3").resolve())
    now = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)
    fetcher = _Fetcher(
        [
            ExactFetchOutcome(_evidence(candidates[0], ExactVacancyStatus.LIVE, now), None, 1),
            ExactFetchOutcome(_evidence(candidates[1], ExactVacancyStatus.CLOSED, now), None, 1),
        ]
    )
    sleeps: list[float] = []

    report = verify_candidates(
        candidates=candidates,
        input_candidate_count=2,
        excluded_count=0,
        input_digest=digest,
        phase10_store=phase10_store,
        progress_store=progress,
        fetcher=fetcher,
        reuse_ttl=timedelta(hours=24),
        inter_request_delay_seconds=2.0,
        clock=lambda: now,
        sleeper=sleeps.append,
    )

    assert report.state == PHASE15_STATE_COMPLETE
    assert report.live_count == 1
    assert report.closed_count == 1
    assert report.archived_count == 0
    assert report.terminal_count == 2
    assert report.network_requests_performed == 2
    assert report.pipeline_write_count == 0
    assert report.ready_write_count == 0
    assert sleeps == [2.0]
    assert phase10_store.latest_evidence("101") is not None
    assert progress.latest(input_digest=digest, vacancy_id="102") is not None


def test_phase15_resume_reuses_fresh_progress_without_network(tmp_path: Path) -> None:
    candidates, digest = _candidate_pair(tmp_path)
    phase10_store = Phase10GroundTruthStore(tmp_path / "phase10.sqlite3")
    progress = Phase15ProgressStore((tmp_path / "progress.sqlite3").resolve())
    now = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)
    for candidate in candidates:
        evidence = _evidence(candidate, ExactVacancyStatus.LIVE, now)
        phase10_store.store_evidence(evidence)
        progress.record(input_digest=digest, evidence=evidence)

    fetcher = _Fetcher([])
    report = verify_candidates(
        candidates=candidates,
        input_candidate_count=2,
        excluded_count=0,
        input_digest=digest,
        phase10_store=phase10_store,
        progress_store=progress,
        fetcher=fetcher,
        reuse_ttl=timedelta(hours=24),
        inter_request_delay_seconds=2.0,
        clock=lambda: now + timedelta(hours=1),
        sleeper=lambda _: None,
    )

    assert report.state == PHASE15_STATE_COMPLETE
    assert report.reused_count == 2
    assert report.network_requests_performed == 0
    assert fetcher.calls == []


def test_phase15_stale_progress_is_refetched(tmp_path: Path) -> None:
    candidates, digest = _candidate_pair(tmp_path)
    candidate = candidates[0]
    phase10_store = Phase10GroundTruthStore(tmp_path / "phase10.sqlite3")
    progress = Phase15ProgressStore((tmp_path / "progress.sqlite3").resolve())
    old = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)
    evidence = _evidence(candidate, ExactVacancyStatus.LIVE, old)
    phase10_store.store_evidence(evidence)
    progress.record(input_digest=digest, evidence=evidence)

    new = old + timedelta(hours=25)
    fetcher = _Fetcher(
        [ExactFetchOutcome(_evidence(candidate, ExactVacancyStatus.CLOSED, new), None, 1)]
    )
    report = verify_candidates(
        candidates=[candidate],
        input_candidate_count=2,
        excluded_count=1,
        input_digest=digest,
        phase10_store=phase10_store,
        progress_store=progress,
        fetcher=fetcher,
        reuse_ttl=timedelta(hours=24),
        inter_request_delay_seconds=2.0,
        clock=lambda: new,
        sleeper=lambda _: None,
    )

    assert report.state == PHASE15_STATE_COMPLETE
    assert report.reused_count == 0
    assert report.closed_count == 1
    assert report.network_requests_performed == 1


def test_phase15_circuit_failure_stops_remaining_candidates(tmp_path: Path) -> None:
    candidates, digest = _candidate_pair(tmp_path)
    phase10_store = Phase10GroundTruthStore(tmp_path / "phase10.sqlite3")
    progress = Phase15ProgressStore((tmp_path / "progress.sqlite3").resolve())
    fetcher = _Fetcher([ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, 1)])
    report = verify_candidates(
        candidates=candidates,
        input_candidate_count=2,
        excluded_count=0,
        input_digest=digest,
        phase10_store=phase10_store,
        progress_store=progress,
        fetcher=fetcher,
        reuse_ttl=timedelta(hours=24),
        inter_request_delay_seconds=2.0,
        clock=lambda: datetime(2026, 8, 25, 9, 0, tzinfo=UTC),
        sleeper=lambda _: None,
    )

    assert report.state == PHASE15_STATE_STOPPED
    assert report.unresolved_count == 1
    assert report.remaining_unattempted_count == 1
    assert report.circuit_open is True
    assert report.circuit_failure == FailureKind.SESSION_CHALLENGED.value
    assert fetcher.calls == ["101"]


def test_phase15_non_circuit_failure_remains_partial_but_continues(tmp_path: Path) -> None:
    candidates, digest = _candidate_pair(tmp_path)
    phase10_store = Phase10GroundTruthStore(tmp_path / "phase10.sqlite3")
    progress = Phase15ProgressStore((tmp_path / "progress.sqlite3").resolve())
    now = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)
    fetcher = _Fetcher(
        [
            ExactFetchOutcome(None, FailureKind.PARSE_DRIFT, 1),
            ExactFetchOutcome(_evidence(candidates[1], ExactVacancyStatus.ARCHIVED, now), None, 1),
        ]
    )
    report = verify_candidates(
        candidates=candidates,
        input_candidate_count=2,
        excluded_count=0,
        input_digest=digest,
        phase10_store=phase10_store,
        progress_store=progress,
        fetcher=fetcher,
        reuse_ttl=timedelta(hours=24),
        inter_request_delay_seconds=2.0,
        clock=lambda: now,
        sleeper=lambda _: None,
    )

    assert report.state == PHASE15_STATE_PARTIAL
    assert report.archived_count == 1
    assert report.unresolved_count == 1
    assert report.remaining_unattempted_count == 0
    assert report.failure_counts == {FailureKind.PARSE_DRIFT.value: 1}
    assert fetcher.calls == ["101", "102"]


def test_phase15_progress_store_rejects_foreign_sqlite(tmp_path: Path) -> None:
    path = (tmp_path / "foreign.sqlite3").resolve()
    import sqlite3

    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE foreign_app(id INTEGER PRIMARY KEY)")
    with pytest.raises(Phase15IntegrityError, match="dedicated"):
        Phase15ProgressStore(path)


def test_phase15_config_rejects_live_material_inside_github_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handoff, report, _ = _write_handoff_pair(workspace, [_row("101")])
    phase10 = workspace / "phase10.sqlite3"
    Phase10GroundTruthStore(phase10)
    secret = workspace / "session.dpapi"
    secret.write_bytes(b"fake")
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "handoff_path": str(handoff.resolve()),
                "phase14_safe_report_path": str(report.resolve()),
                "phase10_store_path": str(phase10.resolve()),
                "progress_store_path": str((tmp_path / "progress.sqlite3").resolve()),
                "session_secret_path": str(secret.resolve()),
                "safe_report_dir": str((tmp_path / "reports").resolve()),
                "excluded_vacancy_ids": [],
                "expected_target_count": 1,
                "inter_request_delay_seconds": 2.0,
                "reuse_ttl_hours": 24.0,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_WORKSPACE", str(workspace.resolve()))
    with pytest.raises(Phase15InputError, match="outside GITHUB_WORKSPACE"):
        load_config(config.resolve())


def test_phase15_secret_vault_roundtrip_uses_injected_crypto_without_plaintext_at_rest(
    tmp_path: Path,
) -> None:
    path = (tmp_path / "session.dpapi").resolve()
    raw = "foo=bar; baz=qux"

    sealed = seal_session_secret(
        raw,
        path=path,
        protector=lambda data: b"cipher:" + data[::-1],
    )
    assert sealed == path
    assert raw.encode("utf-8") not in path.read_bytes()

    unsealed = unseal_session_secret(
        path=path,
        unprotector=lambda data: data.removeprefix(b"cipher:")[::-1],
    )
    assert unsealed == raw
