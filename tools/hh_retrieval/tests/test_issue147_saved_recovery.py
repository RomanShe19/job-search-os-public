from __future__ import annotations

import json
from functools import wraps
from pathlib import Path

import pytest

from hh_retrieval import issue147_saved_recovery as recovery
from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import ExactFetchOutcome
from hh_retrieval.qualification_models import SemanticDecisionKind
from hh_retrieval import browser_exact_transport

from hh_retrieval.verification_service import verify as real_verify

from hh_retrieval.verification_state import read_results_bytes, validate_verification_root
from hh_retrieval.verification_state import phase10_store_path
from tests.test_verification_service import (
    _Fetcher, _SemanticVerifier, _FinalVerifier, _decision, _evidence, _setup,
)
from tests.qualification_helpers import NOW


def test_recovery_refuses_until_source_recovery_api_lands(monkeypatch: pytest.MonkeyPatch) -> None:
    def verify(**kwargs: object) -> None:
        del kwargs

    monkeypatch.setattr(recovery, "verify", verify)
    with pytest.raises(recovery.RecoveryError, match="RECOVERY_API_UNAVAILABLE"):
        recovery.run_recovery(operation_id="synthetic-op")


def test_cli_rejects_unselected_operation_mode() -> None:
    with pytest.raises(SystemExit):
        recovery.main(["--operation-id", "synthetic-op"])


def test_event_contains_only_safe_metadata(capsys: pytest.CaptureFixture[str]) -> None:
    recovery._event("op", "qual", "verify", "CHUNK", "OK", 0.2)
    event = json.loads(capsys.readouterr().err)
    assert event["source_operation_id"] == "op"
    assert event["reason"] == "OK"
    assert "title" not in event and "url" not in event and "rows" not in event


def test_new_module_does_not_import_retrieval_or_browser_transport() -> None:
    source = Path(recovery.__file__).read_text(encoding="utf-8")
    assert "operational_runtime" not in source
    assert "Phase10ExactFetcher" not in source
    assert "load_session_material" not in source


def test_native_verify_to_recovery_and_idempotent_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    operator, qroot, config, vroot, _ = _setup(
        tmp_path, {"801": SemanticDecisionKind.ACTIONABLE, "802": SemanticDecisionKind.ACTIONABLE}
    )
    fetcher = _Fetcher({
        "801": ExactFetchOutcome(_evidence("801"), None, 1),
        "802": ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, 1),
    })
    semantic = _SemanticVerifier({"801": _decision("801"), "802": _decision("802")})
    final = _FinalVerifier()

    class FakeBrowserNativeExactFetcher(_Fetcher):
        pass

    canonical = FakeBrowserNativeExactFetcher(fetcher.outcomes)
    constructions: list[object] = []
    monkeypatch.setattr(
        "hh_retrieval.browser_exact_transport.BrowserNativeExactFetcher",
        lambda: constructions.append(canonical) or canonical,
    )
    monkeypatch.setattr(browser_exact_transport, "load_session_material",
                        lambda: pytest.fail("session-backed fetcher selected"))
    monkeypatch.setattr(browser_exact_transport, "Phase10ExactFetcher",
                        lambda *args, **kwargs: pytest.fail("direct Phase10 fetcher selected"))

    @wraps(real_verify)
    def actual_verify(**kwargs):
        kwargs.setdefault("now", NOW)
        assert kwargs["fetcher"] is canonical
        kwargs.setdefault("semantic_verifier", semantic)
        kwargs.setdefault("final_verifier", final)
        kwargs.setdefault("sleeper", lambda _: None)
        return real_verify(**kwargs)

    monkeypatch.setattr(recovery, "verify", actual_verify)
    # Seed the native saved verification parent with one successful target and one unresolved.
    parent = actual_verify(operator_root=operator, qualification_root=qroot,
        verification_root=vroot, qualification_config=config,
        qualification_id=next((p.name for p in (qroot / "runs").iterdir())),
        fetcher=canonical)
    parent_id = parent.verification_id
    assert parent_id
    root = validate_verification_root(vroot)
    parent_manifest_path = root / "runs" / parent_id / "verification.json"
    parent_manifest = json.loads(parent_manifest_path.read_text())

    old_bytes = read_results_bytes(root, parent_id)
    canonical.calls.clear()
    operation_id = parent_manifest["source_operation_id"]
    first = recovery.snapshot(operation_id=operation_id, operator_root=operator,
                              qualification_root=qroot, verification_root=vroot)
    assert first["totals"]["targets"] == 2
    assert first["totals"]["source_unresolved"] == 1
    assert first["totals"]["ready"] == 1

    from hh_retrieval import process_service, verification_obligations

    reads = []
    derive = verification_obligations.derive_verification_obligations

    def count_inventory(**kwargs):
        reads.append(kwargs["operation_ids"])
        return derive(**kwargs)

    monkeypatch.setattr(verification_obligations, "derive_verification_obligations", count_inventory)
    monkeypatch.setattr(recovery, "derive_verification_obligations", count_inventory)
    backlog_snapshot = process_service._backlog_snapshot

    def read_backlog(**kwargs):
        backlog = backlog_snapshot(**kwargs)
        reads.clear()  # Count chunk selection, not the independent lifecycle gate.
        return backlog

    monkeypatch.setattr(process_service, "_backlog_snapshot", read_backlog)

    @wraps(real_verify)
    def verify_after_one_inventory(**kwargs):
        assert reads == [(operation_id,)]
        return actual_verify(**kwargs)

    monkeypatch.setattr(recovery, "verify", verify_after_one_inventory)
    canonical.outcomes["802"] = ExactFetchOutcome(_evidence("802"), None, 1)
    result = recovery.run_recovery(operation_id=operation_id, max_chunks=1,
        operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config)
    assert result["chunks_run"] == 1
    assert result["state"] == "COMPLETE"
    assert result["totals"]["targets"] == result["totals"]["attempted"] == 2
    assert result["totals"]["source_unresolved"] == 0
    assert constructions == [canonical]
    assert canonical.calls == ["802"]
    assert read_results_bytes(root, parent_id) == old_bytes
    calls = list(canonical.calls)
    runs_before = set((root / "runs").iterdir())
    again = recovery.run_recovery(operation_id=operation_id,
        operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config)
    assert again["chunks_run"] == 0
    assert canonical.calls == calls
    assert constructions == [canonical]
    assert set((root / "runs").iterdir()) == runs_before
    assert recovery.snapshot(operation_id=operation_id, operator_root=operator,
        qualification_root=qroot, verification_root=vroot)["totals"]["targets"] == 2


def test_native_recovery_child_to_typed_intake_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "resume_adaptation" / "src"))
    from resume_adaptation import issue147_intake_batch as intake_batch

    operator, qroot, config, vroot, _ = _setup(
        tmp_path, {"801": SemanticDecisionKind.ACTIONABLE, "802": SemanticDecisionKind.ACTIONABLE}
    )
    fetcher = _Fetcher({
        "801": ExactFetchOutcome(_evidence("801"), None, 1),
        "802": ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, 1),
    })
    semantic = _SemanticVerifier({"801": _decision("801"), "802": _decision("802")})
    canonical = fetcher
    monkeypatch.setattr("hh_retrieval.browser_exact_transport.BrowserNativeExactFetcher", lambda: canonical)
    monkeypatch.setattr(browser_exact_transport, "load_session_material",
                        lambda: pytest.fail("session-backed fetcher selected"))
    monkeypatch.setattr(browser_exact_transport, "Phase10ExactFetcher",
                        lambda *args, **kwargs: pytest.fail("direct Phase10 fetcher selected"))

    @wraps(real_verify)
    def actual_verify(**kwargs):
        kwargs.setdefault("now", NOW)
        kwargs.setdefault("fetcher", canonical)
        kwargs.setdefault("semantic_verifier", semantic)
        kwargs.setdefault("final_verifier", _FinalVerifier())
        kwargs.setdefault("sleeper", lambda _: None)
        return real_verify(**kwargs)

    monkeypatch.setattr(recovery, "verify", actual_verify)
    qualification_id = next((qroot / "runs").iterdir()).name
    parent = actual_verify(operator_root=operator, qualification_root=qroot,
        verification_root=vroot, qualification_config=config, qualification_id=qualification_id)
    assert parent.verification_id
    root = validate_verification_root(vroot)
    parent_dir = root / "runs" / parent.verification_id
    parent_bytes = (parent_dir / "results.jsonl").read_bytes()
    parent_manifest = json.loads((parent_dir / "verification.json").read_text())
    operation_id = parent_manifest["source_operation_id"]

    fetcher.outcomes["802"] = ExactFetchOutcome(_evidence("802"), None, 1)
    child = real_verify(operator_root=operator, qualification_root=qroot,
        verification_root=vroot, qualification_config=config,
        qualification_id=qualification_id, recover_source_unresolved_from=parent.verification_id,
        now=NOW, fetcher=fetcher, semantic_verifier=semantic,
        final_verifier=_FinalVerifier(), sleeper=lambda _: None)
    assert child.verification_id
    child_manifest = json.loads((root / "runs" / child.verification_id / "verification.json").read_text())
    assert (parent_dir / "results.jsonl").read_bytes() == parent_bytes

    real_builder = intake_batch.build_verified_intake

    @wraps(real_builder)
    def build_with_fixture_clock(**kwargs):
        assert kwargs["now"] is None
        return real_builder(**{**kwargs, "now": NOW})

    monkeypatch.setattr(intake_batch, "build_verified_intake", build_with_fixture_clock)
    report = intake_batch.prepare_intake_batch(
        operation_id=operation_id, operator_root=operator, qualification_root=qroot,
        verification_root=vroot, phase10_store_path=phase10_store_path(vroot),
        expected_pipeline_digest=child_manifest["pipeline_snapshot_digest"],
        expected_policy_digest=child_manifest["policy_digest"],
        expected_profile_digest=child_manifest["profile_digest"], batch_id="batch-native-recovery",
        priority="P2", track="IT", next_action="Review", known_vacancy_ids=(),
        existing_opportunity_ids=("OPP-0042",),
    )
    assert report.verified_cohort_total == report.positive_count == 2
    assert report.batch_status == "READY" and report.holds == ()
    assert len(report.items) == 2
    assert {item.proposal.vacancy_id for item in report.items} == {"801", "802"}
    assert {item.proposal.opportunity_id for item in report.items} == {"OPP-0043", "OPP-0044"}
    assert all((item.proposal.priority, item.proposal.track, item.proposal.next_action) == ("P2", "IT", "Review") for item in report.items)
    assert len({item.proposal.vacancy_id for item in report.items}) == 2
    assert len({item.proposal.opportunity_id for item in report.items}) == 2
    assert (parent_dir / "results.jsonl").read_bytes() == parent_bytes
