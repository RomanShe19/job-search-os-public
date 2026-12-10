from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from pathlib import Path

import pytest

from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import ExactFetchOutcome
from hh_retrieval.qualification_models import SemanticDecisionKind
from hh_retrieval.verification_service import VerificationServiceError, verify
from hh_retrieval.verification_state import read_results_bytes
from tests.qualification_helpers import NOW
from tests.test_verification_service import (
    _decision,
    _evidence,
    _Fetcher,
    _FinalVerifier,
    _SemanticVerifier,
    _setup,
)


class _CountingFetcher(_Fetcher):
    pass


def _seed(tmp_path: Path):
    operator, qroot, config, vroot, _ = _setup(
        tmp_path, {"9901": SemanticDecisionKind.ACTIONABLE, "9902": SemanticDecisionKind.ACTIONABLE}
    )
    fetcher = _CountingFetcher({
        "9901": ExactFetchOutcome(_evidence("9901"), None, 1),
        "9902": ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, 1),
    })
    parent = verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, now=NOW, fetcher=fetcher,
        semantic_verifier=_SemanticVerifier({"9901": _decision("9901")}),
        final_verifier=_FinalVerifier(), sleeper=lambda _: None)
    return operator, qroot, config, vroot, parent


def _attempt(operator, qroot, config, vroot, parent, fetcher):
    return verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, qualification_id=parent.source_qualification_id,
        recover_source_unresolved_from=parent.verification_id, now=NOW, fetcher=fetcher,
        semantic_verifier=_SemanticVerifier({}), final_verifier=_FinalVerifier())


def _resign_manifest(path: Path, mutate) -> None:
    payload = json.loads(path.read_text())
    mutate(payload)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def _resign_rows(vroot: Path, parent, mutate) -> None:
    path = vroot / "runs" / str(parent.verification_id) / "results.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    mutate(rows)
    raw = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for row in rows).encode()
    path.write_bytes(raw)
    manifest_path = path.parent / "verification.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["results_digest"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")


@pytest.mark.parametrize("field,value", [
    ("verification_model_ref", "wrong-model"),
    ("verification_contract_digest", "sha256:wrong-prompt"),
    ("profile_digest", "sha256:wrong-profile"),
    ("policy_digest", "sha256:wrong-policy"),
    ("pipeline_snapshot_digest", "sha256:wrong-pipeline"),
    ("source_operation_id", "wrong-operation"),
])
def test_wrong_parent_manifest_binding_rejected_before_fetch(tmp_path: Path, field: str, value: str) -> None:
    operator, qroot, config, vroot, parent = _seed(tmp_path)
    _resign_manifest(vroot / "runs" / str(parent.verification_id) / "verification.json",
                     lambda manifest: manifest.__setitem__(field, value))
    fetcher = _CountingFetcher({})
    before = set((vroot / "runs").iterdir())
    with pytest.raises(VerificationServiceError):
        _attempt(operator, qroot, config, vroot, parent, fetcher)
    assert fetcher.calls == []
    assert set((vroot / "runs").iterdir()) == before


@pytest.mark.parametrize("mutate", [
    lambda rows: rows[0].__setitem__("exact_url", "https://hh.ru/vacancy/foreign"),
    lambda rows: rows[0].__setitem__("qualification_state", "HOLD_VERIFY"),
    lambda rows: rows[0].__setitem__("semantic_decision", {"bad": "semantic"}),
    lambda rows: rows[0].__setitem__("final_verifier", {"bad": "final"}),
])
def test_malformed_or_wrong_parent_rows_rejected_before_fetch(tmp_path: Path, mutate) -> None:
    operator, qroot, config, vroot, parent = _seed(tmp_path)
    _resign_rows(vroot, parent, mutate)
    fetcher = _CountingFetcher({})
    before = set((vroot / "runs").iterdir())
    with pytest.raises(VerificationServiceError):
        _attempt(operator, qroot, config, vroot, parent, fetcher)
    assert fetcher.calls == []
    assert set((vroot / "runs").iterdir()) == before


def test_expired_carried_ready_after_retry_calls_fails_before_child_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import hh_retrieval.verification_service as service

    operator, qroot, config, vroot, parent = _seed(tmp_path)
    fetcher = _CountingFetcher({"9902": ExactFetchOutcome(_evidence("9902"), None, 1)})
    original = service._final_verify_row
    ready_checks = 0

    def expire_on_final_recheck(row, *, now):
        nonlocal ready_checks
        if row.vacancy_id == "9901":
            ready_checks += 1
            if ready_checks == 2:
                now = NOW + timedelta(hours=25)
        original(row, now=now)

    monkeypatch.setattr(service, "_final_verify_row", expire_on_final_recheck)
    before = set((vroot / "runs").iterdir())
    with pytest.raises(VerificationServiceError):
        verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
            qualification_config=config, qualification_id=parent.source_qualification_id,
            recover_source_unresolved_from=parent.verification_id, now=NOW, fetcher=fetcher,
            semantic_verifier=_SemanticVerifier({"9902": _decision("9902")}),
            final_verifier=_FinalVerifier(), sleeper=lambda _: None)
    assert ready_checks == 2
    assert "9902" in fetcher.calls
    assert set((vroot / "runs").iterdir()) == before


def test_unresolved_only_retry_preserves_carried_success_and_retries_only_target(tmp_path: Path) -> None:
    operator, qroot, config, vroot, parent = _seed(tmp_path)
    fetcher = _CountingFetcher({"9902": ExactFetchOutcome(_evidence("9902"), None, 1)})
    semantic = _SemanticVerifier({"9902": _decision("9902")})
    result = verify(operator_root=operator, qualification_root=qroot, verification_root=vroot,
        qualification_config=config, qualification_id=parent.source_qualification_id,
        recover_source_unresolved_from=parent.verification_id, now=NOW, fetcher=fetcher,
        semantic_verifier=semantic, final_verifier=_FinalVerifier(), sleeper=lambda _: None)
    assert fetcher.calls == ["9902"]
    assert semantic.calls == ["9902"]
    rows = [json.loads(line) for line in read_results_bytes(vroot, result.verification_id or "").decode().splitlines()]
    assert {row["vacancy_id"] for row in rows} == {"9901", "9902"}
    assert len(rows) == 2
    assert result.counts["targets"] == 2
