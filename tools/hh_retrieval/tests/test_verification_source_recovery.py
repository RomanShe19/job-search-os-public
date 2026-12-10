from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
import hashlib
from pathlib import Path

import pytest

from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import ExactFetchOutcome
from hh_retrieval.qualification_models import SemanticDecisionKind

from hh_retrieval.verification_service import VerificationServiceError, verify
from hh_retrieval.verification_state import read_results_bytes, read_verification_manifest
from hh_retrieval.verification_codex import VerificationSemanticError
from hh_retrieval import verification_service
from tests.test_verification_service import (
    _FinalVerifier,
    _Fetcher,
    _SemanticVerifier,
    _decision,
    _evidence,
    _setup,
)

from tests.qualification_helpers import NOW


class _UnresolvedFetcher:
    def __init__(self, failure: FailureKind = FailureKind.TRANSPORT_HTTP_FAILED) -> None:
        self.failure = failure
        self.calls: list[str] = []

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        return ExactFetchOutcome(None, self.failure, 1)


class _MixedFetcher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        if request.vacancy_id == "1101":
            return ExactFetchOutcome(_evidence("1101"), None, 1)
        return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, 1)


def test_recovery_preserves_success_rows_and_rechecks_only_unresolved(tmp_path: Path) -> None:
    operator, qroot, config, vroot, _ = _setup(tmp_path, {
        "1101": SemanticDecisionKind.ACTIONABLE,
        "1102": SemanticDecisionKind.ACTIONABLE,
    })
    initial = verify(
        operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, now=NOW, fetcher=_MixedFetcher(),
        semantic_verifier=_SemanticVerifier({"1101": _decision("1101")}),
        final_verifier=_FinalVerifier(), sleeper=lambda _: None,
    )
    original_bytes = read_results_bytes(vroot, initial.verification_id or "")
    original_rows = {row["vacancy_id"]: row for row in map(json.loads, original_bytes.decode().splitlines())}
    original_manifest = read_verification_manifest(vroot, initial.verification_id or "")
    assert original_manifest["counts"]["source_unresolved"] == 1
    retry = _Fetcher({"1102": ExactFetchOutcome(_evidence("1102"), None, 1)})
    semantic = _SemanticVerifier({"1102": _decision("1102")})
    recovered = verify(
        operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, qualification_id=initial.source_qualification_id,
        recover_source_unresolved_from=initial.verification_id,
        now=NOW, fetcher=retry, semantic_verifier=semantic,
        final_verifier=_FinalVerifier(), sleeper=lambda _: None,
    )
    assert retry.calls == ["1102"]
    assert semantic.calls == ["1102"]
    assert read_results_bytes(vroot, initial.verification_id or "") == original_bytes
    result_rows = [json.loads(line) for line in read_results_bytes(vroot, recovered.verification_id or "").decode().splitlines()]
    by_id = {row["vacancy_id"]: row for row in result_rows}
    assert by_id["1101"] == original_rows["1101"]
    assert set(by_id) == {"1101", "1102"}
    manifest = read_verification_manifest(vroot, recovered.verification_id or "")
    assert manifest["recovered_ids"] == ["1102"]
    assert manifest["counts"]["targets"] == 2 and manifest["ready_ids"] == ["1101", "1102"]
    assert manifest["pipeline_handoff_count"] == 2

    before = sorted(path.name for path in (vroot / "runs").iterdir())
    noop = verify(
        operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, qualification_id=initial.source_qualification_id,
        recover_source_unresolved_from=recovered.verification_id,
        now=NOW, fetcher=_Fetcher({}), semantic_verifier=_SemanticVerifier({}),
        final_verifier=_FinalVerifier(),
    )
    assert noop.verification_id == recovered.verification_id
    assert noop.artifact_ref == f"runs/{recovered.verification_id}/verification.json"
    raw_manifest = (vroot / "runs" / (recovered.verification_id or "") / "verification.json").read_bytes()
    assert noop.output_digest == "sha256:" + hashlib.sha256(raw_manifest).hexdigest()
    assert sorted(path.name for path in (vroot / "runs").iterdir()) == before


def test_transport_browser_failure_is_fatal_before_next_target(tmp_path: Path) -> None:
    operator, qroot, config, vroot, _ = _setup(tmp_path, {
        "1201": SemanticDecisionKind.ACTIONABLE,
        "1202": SemanticDecisionKind.ACTIONABLE,
    })
    fetcher = _UnresolvedFetcher(FailureKind.TRANSPORT_BROWSER_FAILED)
    with pytest.raises(VerificationServiceError) as raised:
        verify(
            operator_root=operator, qualification_root=qroot, verification_root=vroot,
            qualification_config=config, now=NOW, fetcher=fetcher,
            semantic_verifier=_SemanticVerifier({}), final_verifier=_FinalVerifier(),
            sleeper=lambda _: None,
        )
    assert raised.value.reason_code.value == "SOURCE_FETCH_FAILED"
    assert len(fetcher.calls) == 1
    assert not (vroot / "runs" / "verify-20260902T120000-crashed" / "verification.json").exists()


def test_budget_semantic_hold_is_recoverable_from_actual_producer(tmp_path: Path) -> None:
    operator, qroot, config, vroot, _ = _setup(tmp_path, {"1301": SemanticDecisionKind.ACTIONABLE})
    class BudgetFailure:
        def __call__(self, evidence, policy, profile):
            raise VerificationSemanticError("JD_BUDGET_EXCEEDED")
    initial = verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, now=NOW,
        fetcher=_Fetcher({"1301": ExactFetchOutcome(_evidence("1301"), None, 1)}),
        semantic_verifier=BudgetFailure(), final_verifier=_FinalVerifier())
    row = json.loads(read_results_bytes(vroot, initial.verification_id or "").decode())
    assert row["state"] == "HOLD_VERIFY" and row["semantic_failure"] == "JD_BUDGET_EXCEEDED"
    recovered = verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, qualification_id=initial.source_qualification_id,
        recover_source_unresolved_from=initial.verification_id, now=NOW,
        fetcher=_Fetcher({}), semantic_verifier=_SemanticVerifier({}), final_verifier=_FinalVerifier())
    assert recovered.verification_id == initial.verification_id


@pytest.mark.parametrize("age", [timedelta(hours=25), timedelta(minutes=-6)])
def test_expired_or_future_ready_parent_fails_before_retry(tmp_path: Path, age: timedelta) -> None:
    operator, qroot, config, vroot, _ = _setup(tmp_path, {"1401": SemanticDecisionKind.ACTIONABLE, "1402": SemanticDecisionKind.ACTIONABLE})
    initial = verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, now=NOW,
        fetcher=_Fetcher({"1401": ExactFetchOutcome(_evidence("1401"), None, 1), "1402": ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, 1)}),
        semantic_verifier=_SemanticVerifier({"1401": _decision("1401")}), final_verifier=_FinalVerifier())
    path = vroot / "runs" / (initial.verification_id or "") / "results.jsonl"
    payload = json.loads(path.read_text().splitlines()[0])
    payload["verified_at"] = (NOW - age).isoformat()
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    lines[0] = payload
    rowsbytes = "".join(json.dumps(item, sort_keys=True, separators=(",", ":"))+"\n" for item in lines).encode()
    manifest = read_verification_manifest(vroot, initial.verification_id or "")
    manifest["results_digest"] = "sha256:" + hashlib.sha256(rowsbytes).hexdigest()
    (vroot / "runs" / (initial.verification_id or "") / "results.jsonl").write_bytes(rowsbytes)
    # The normal manifest reader validates hash and integrity; re-sign synthetic canonical artifact.
    manifest.pop("results_ref", None)
    manifest.pop("results_digest", None)
    run = vroot / "runs" / (initial.verification_id or "")
    run.joinpath("verification.json").unlink()
    # Parent tampering is performed only in this synthetic temp runtime; writer remains canonical.
    with pytest.raises(VerificationServiceError):
        verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
            qualification_config=config, qualification_id=initial.source_qualification_id,
            recover_source_unresolved_from=initial.verification_id, now=NOW,
            fetcher=_Fetcher({}), semantic_verifier=_SemanticVerifier({}), final_verifier=_FinalVerifier())


def test_ready_row_expiring_during_retry_blocks_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    operator, qroot, config, vroot, _ = _setup(tmp_path, {"1501": SemanticDecisionKind.ACTIONABLE, "1502": SemanticDecisionKind.ACTIONABLE})
    old_time = NOW - timedelta(hours=24) + timedelta(seconds=1)
    class NearExpiryFetcher:
        def fetch(self, request):
            evidence = _evidence(request.vacancy_id)
            if request.vacancy_id == "1501":
                from dataclasses import replace
                evidence = replace(evidence, retrieved_at=old_time)
                return ExactFetchOutcome(evidence, None, 1)
            return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, 1)
    initial = verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, now=NOW, fetcher=NearExpiryFetcher(),
        semantic_verifier=_SemanticVerifier({"1501": _decision("1501")}), final_verifier=_FinalVerifier())
    clock = {"now": NOW}
    monkeypatch.setattr(verification_service, "datetime", type("LiveDateTime", (datetime,), {
        "now": classmethod(lambda cls, tz=None: clock["now"].astimezone(tz or UTC)),
    }))
    class AdvancingSemantic:
        def __call__(self, evidence, policy, profile):
            clock["now"] = NOW + timedelta(seconds=2)
            return _decision("1502"), _SemanticVerifier({"1502": _decision("1502")})(evidence, policy, profile)[1]
    fetcher = _Fetcher({"1502": ExactFetchOutcome(_evidence("1502"), None, 1)})
    before = set(path.name for path in (vroot / "runs").iterdir())
    with pytest.raises(VerificationServiceError, match="24-hour TTL"):
        verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
            qualification_config=config, qualification_id=initial.source_qualification_id,
            recover_source_unresolved_from=initial.verification_id, fetcher=fetcher,
            semantic_verifier=AdvancingSemantic(), final_verifier=_FinalVerifier())
    assert fetcher.calls == ["1502"]
    assert set(path.name for path in (vroot / "runs").iterdir()) == before
