from __future__ import annotations

from datetime import UTC, datetime
import json
import hashlib
import importlib.util

from pathlib import Path

import pytest

from hh_retrieval.phase10 import (
    ExactFetchOutcome, ExactSourceKind, ExactVacancyStatus, FullJDEvidence, Phase10GroundTruthStore,
)
from hh_retrieval.qualification_state import (
    create_qualification_run, write_qualification_artifacts,
)
from hh_retrieval.verification_state import (
    create_verification_run, write_verification_artifacts,
)
from resume_adaptation.issue147_verified_intake import (
    VerifiedIntakeHold, build_verified_intake,
)
from hh_retrieval.qualification_codex import ADAPTER_REF as Q_ADAPTER, MODEL as Q_MODEL
from hh_retrieval.verification_codex import ADAPTER_REF as V_ADAPTER, MODEL as V_MODEL
from hh_retrieval.preparation_verifier import ADAPTER_REF as F_ADAPTER, validate_response
from hh_retrieval.qualification_codex import CONTRACT_DIGEST as Q_DIGEST
from hh_retrieval.verification_codex import CONTRACT_DIGEST as V_DIGEST
from hh_retrieval.preparation_verifier import CONTRACT_DIGEST as F_DIGEST
from hh_retrieval.operator_models import CandidateBatchItem, OperationMode
from hh_retrieval.operator_models import EpochManifest
from hh_retrieval.operator_state import (CANDIDATE_BATCH_SCHEMA_VERSION, OPERATOR_STATE_SCHEMA_VERSION,
    create_epoch, create_operation, write_candidate_batch, write_epoch_manifest, write_operation)
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_models import (DuplicateState, QualificationCandidateState,
    QualificationDecisionRow, SemanticDecision, SemanticDecisionKind)
from hh_retrieval.verification_models import (VerificationDecisionRow, VerificationCandidateState,
    FullJDSemanticDecision, ScopeDecision, GeographyDecision, WorkFromRussia, EligibilityDecision,
    FitDecision, CvAdaptationDecision)
from hh_retrieval.qualification_service import qualify
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.verification_service import verify as native_verify
from hh_retrieval.verification_state import read_verification_manifest, read_results_bytes, phase10_store_path
_HELPERS_PATH = Path(__file__).resolve().parents[2] / "hh_retrieval" / "tests" / "qualification_helpers.py"
_HELPERS_SPEC = importlib.util.spec_from_file_location("issue147_hh_qualification_helpers", _HELPERS_PATH)
assert _HELPERS_SPEC is not None and _HELPERS_SPEC.loader is not None
_HELPERS = importlib.util.module_from_spec(_HELPERS_SPEC)
_HELPERS_SPEC.loader.exec_module(_HELPERS)
NATIVE_NOW = _HELPERS.NOW
establish_operator_batch = _HELPERS.establish_operator_batch
normalized_candidate = _HELPERS.normalized_candidate
write_config = _HELPERS.write_config
write_pipeline_jsonl = _HELPERS.write_pipeline_jsonl
write_profile = _HELPERS.write_profile


NOW = datetime(2026, 10, 18, 12, tzinfo=UTC)


class _Fetcher:
    def __init__(self, outcomes):
        self.outcomes = outcomes

    def fetch(self, request):
        return self.outcomes[request.vacancy_id]


class _SemanticVerifier:
    def __init__(self, decisions):
        self.decisions = decisions

    def __call__(self, evidence, policy, profile):
        del policy, profile
        return self.decisions[evidence.vacancy_id], {
            "runtime_version": "codex-cli 0.150.1", "model": Q_MODEL,
            "model_identity": "REQUESTED", "reasoning": "low",
            "adapter_ref": V_ADAPTER, "contract_digest": V_DIGEST,
            "input_bytes": 2000, "elapsed_ms": 1200, "tools_used": 0,
            "cost_usd": "UNKNOWN", "input_tokens": 400,
            "output_tokens": 200, "cached_input_tokens": 0,
        }


class _FinalVerifier:
    def __call__(self, evidence, decision, policy, profile):
        del evidence, decision, policy, profile
        return validate_response({"verdict": "PASS", "reason_code": "SYNTHETIC_PASS", "reason": "Synthetic accepted-contract PASS."})


def _evidence(vacancy_id, *, retrieved_at):
    return FullJDEvidence(vacancy_id, f"https://hh.ru/vacancy/{vacancy_id}", "IT Project Manager", "Synthetic Co", "Synthetic exact full JD", retrieved_at, ExactVacancyStatus.LIVE, ExactSourceKind.MANUAL_EXACT_SOURCE, area="Москва", work_format="REMOTE")


def _decision(vacancy_id, *, fit, cv, wfr):
    return FullJDSemanticDecision(vacancy_id, ScopeDecision.PASS, GeographyDecision.PASS, wfr, EligibilityDecision.PASS, fit, cv, (), "OK", "synthetic", "synthetic cover")


def make_fixture(tmp_path: Path, *, state="READY", final="PASS", fit="STRETCH", wfr="CONFIRMED", adaptation="NONE"):
    qroot, vroot, operator = tmp_path / "q", tmp_path / "v", tmp_path / "op"
    for path in (qroot, vroot, operator):
        path.mkdir()
    qid = "q-synthetic"
    create_qualification_run(qroot, qid)
    epoch_id = "synthetic-epoch"
    contract_ref = "sha256:"+"9"*64
    create_epoch(operator, epoch_id)
    write_epoch_manifest(operator, EpochManifest(
        schema_version=OPERATOR_STATE_SCHEMA_VERSION, epoch_id=epoch_id, state="TRUSTED",
        operational_contract_ref=contract_ref, created_at=NOW.isoformat(), activated_at=NOW.isoformat(),
        baseline_run_id=None, baseline_output_digest=None,
    ))
    create_operation(operator, "op-synthetic-run")
    item = CandidateBatchItem(CANDIDATE_BATCH_SCHEMA_VERSION, "op-synthetic-run", "synthetic-run",
        contract_ref, "NEW", "sha256:"+"2"*64, None,
        {"vacancy_id":"123456789", "exact_url":"https://hh.ru/vacancy/123456789", "title":"IT PM", "company_name":"Synthetic Co", "card_excerpt":"IT project", "area":"Москва", "work_format":"REMOTE", "published_at":None, "updated_at":None, "retrieved_at":NOW.isoformat()})
    bref, bdigest = write_candidate_batch(operator, "op-synthetic-run", (item,))
    write_operation(operator, "op-synthetic-run", {"mode":OperationMode.ROUTINE.value,"epoch_id":epoch_id,"retrieval_run_id":"synthetic-run","operational_contract_ref":contract_ref,"state":"COMPLETE","started_at":NOW.isoformat(),"completed_at":NOW.isoformat(),"counts":{"new":1,"changed":0,"unchanged":0,"ready":1},"candidate_batch_ref":bref,"output_digest":bdigest,"phase18_output_digest":"sha256:"+"3"*64})
    source = load_candidate_batch_by_operation(operator, "op-synthetic-run").source
    rowq = QualificationDecisionRow("123456789", DuplicateState.CLEAR,
        QualificationCandidateState.ACTIONABLE,
        SemanticDecision("123456789", SemanticDecisionKind.ACTIONABLE, "OK", "synthetic", ("title",)))
    write_qualification_artifacts(qroot, qid, decisions=[rowq], manifest={
        "state":"COMPLETE","adapter_ref":Q_ADAPTER,"model_ref":Q_MODEL,
        "profile_digest":"sha256:"+"6"*64,"policy_digest":"sha256:"+"5"*64,
        "pipeline_snapshot_digest":"sha256:"+"4"*64,
        "runtime_metadata":{"runtime_version":"codex-cli 0.150.1","model":Q_MODEL,"reasoning":"low","contract_digest":Q_DIGEST,"tools_used":0,"cost_usd":"UNKNOWN"},
        "source_operation_id":source.operation_id,"source_retrieval_run_id":source.retrieval_run_id,
        "source_candidate_batch_ref":source.candidate_batch_ref,"source_candidate_batch_digest":source.candidate_batch_digest,
        "source_operational_contract_ref":source.operational_contract_ref,"counts":{"input":1},
    })
    evidence = FullJDEvidence("123456789", "https://hh.ru/vacancy/123456789", "IT Project Manager", "Synthetic Co", "Synthetic exact full JD", NOW, ExactVacancyStatus.LIVE, ExactSourceKind.MANUAL_EXACT_SOURCE, area="Москва", work_format="REMOTE")
    store = Phase10GroundTruthStore(tmp_path / "phase10.sqlite3")
    store.store_evidence(evidence)
    vid = "v-synthetic"
    create_verification_run(vroot, vid)
    if not isinstance(adaptation, CvAdaptationDecision):
        adaptation = CvAdaptationDecision(adaptation)
    decision = FullJDSemanticDecision("123456789",ScopeDecision.PASS,GeographyDecision.PASS,WorkFromRussia(wfr),EligibilityDecision.PASS,FitDecision(fit),adaptation,(),"OK","synthetic","synthetic cover")
    final_row = validate_response({"verdict": final, "reason_code": "SYNTHETIC_PASS", "reason": "Synthetic"}) if final is not None else None
    result_row = VerificationDecisionRow("123456789","ACTIONABLE",VerificationCandidateState(state),evidence.exact_url,evidence.title,evidence.company_name,"LIVE",NOW.isoformat(),evidence.evidence_digest,None,None,decision,final_row)
    write_verification_artifacts(vroot, vid, rows=[result_row], manifest={
        "state":"COMPLETE","source_qualification_id":qid,"qualification_adapter_ref":Q_ADAPTER,"qualification_model_ref":Q_MODEL,
        "verification_adapter_ref":V_ADAPTER,"verification_model_ref":V_MODEL,"final_verifier_adapter_ref":F_ADAPTER,
        "pipeline_snapshot_digest":"sha256:"+"4"*64,"policy_digest":"sha256:"+"5"*64,"profile_digest":"sha256:"+"6"*64,
        "completed_at":NOW.isoformat(),"qualification_contract_digest":Q_DIGEST,"verification_contract_digest":V_DIGEST,"final_verifier_contract_digest":F_DIGEST,
    }, pipeline_rows=[])
    return qroot, vroot, operator, tmp_path / "phase10.sqlite3", vid


def call(paths, *, vacancy="123456789", now=NOW):
    qroot, vroot, operator, store, vid = paths
    return build_verified_intake(verification_root=vroot, qualification_root=qroot, operator_root=operator,
      phase10_store_path=store, expected_pipeline_digest="sha256:"+"4"*64,
      expected_policy_digest="sha256:"+"5"*64, expected_profile_digest="sha256:"+"6"*64,
      verification_id=vid, vacancy_id=vacancy, opportunity_id="OPP-0199",
      batch_id="BATCH-SYNTHETIC", priority="P2", track="IT", next_action="Review", now=now)


def test_real_canonical_artifact_helpers_bind_to_typed_intake(tmp_path):
    item = call(make_fixture(tmp_path))
    assert item.proposal.fit == "STRETCH"
    assert item.proposal.vacancy_id == "123456789"
    assert item.evidence["final_verifier"]["verdict"] == "PASS"


def make_native_fixture(tmp_path: Path, adaptation: CvAdaptationDecision):
    operator_root, _op, _digest = establish_operator_batch(tmp_path / "native-op", [normalized_candidate("123456789")])
    qroot = tmp_path / "native-q"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "native-pipeline.jsonl", (), now=NATIVE_NOW)
    profile = write_profile(tmp_path / "native-profile.md")
    config = write_config(qroot / "config.json", pipeline_snapshot=pipeline, profile_context=profile)
    qualify(operator_root=operator_root, qualification_root=qroot, config_path=config, now=NATIVE_NOW,
        semantic_evaluator=type("Evaluator", (), {"evaluate": lambda self, **kw: SemanticAdapterResult(
            adapter_ref=Q_ADAPTER, model_ref=Q_MODEL,
            decisions=tuple(SemanticDecision(c.vacancy_id, SemanticDecisionKind.ACTIONABLE, "OK", "synthetic", ("title",)) for c in kw["candidates"]),
            runtime_metadata={"runtime_version":"codex-cli 0.150.1", "model":Q_MODEL, "model_identity":"REQUESTED", "reasoning":"low", "contract_digest":Q_DIGEST, "input_bytes":1, "elapsed_ms":1, "tools_used":0, "cost_usd":"UNKNOWN", "input_tokens":1, "output_tokens":1, "cached_input_tokens":0})})())
    decision = _decision("123456789", fit=FitDecision.STRETCH, cv=adaptation, wfr=WorkFromRussia.CONFIRMED)
    evidence = _evidence("123456789", retrieved_at=NATIVE_NOW)
    result = native_verify(operator_root=operator_root, qualification_root=qroot,
        verification_root=tmp_path / "native-v", qualification_config=config, now=NATIVE_NOW,
        fetcher=_Fetcher({"123456789": ExactFetchOutcome(evidence, None, 1)}),
        semantic_verifier=_SemanticVerifier({"123456789": decision}), final_verifier=_FinalVerifier(), sleeper=lambda _: None)
    assert result.preparation_required_ids == ("123456789",)
    return operator_root, qroot, tmp_path / "native-v", config, result.verification_id


@pytest.mark.parametrize("adaptation", [CvAdaptationDecision.LIGHT, CvAdaptationDecision.SUBSTANTIVE])
def test_native_verify_preparation_artifacts_bind_to_intake(tmp_path, adaptation):
    operator_root, qroot, vroot, config, vid = make_native_fixture(tmp_path, adaptation)
    manifest = read_verification_manifest(vroot, vid)
    raw = read_results_bytes(vroot, vid)
    row = json.loads(raw.decode().strip())
    assert row["state"] == "PREPARATION_REQUIRED" and row["final_verifier"] is None
    item = build_verified_intake(verification_root=vroot, qualification_root=qroot, operator_root=operator_root,
        phase10_store_path=phase10_store_path(vroot), expected_pipeline_digest=manifest["pipeline_snapshot_digest"],
        expected_policy_digest=manifest["policy_digest"], expected_profile_digest=manifest["profile_digest"],
        verification_id=vid, vacancy_id="123456789", opportunity_id="OPP-0199", batch_id="BATCH-SYNTHETIC",
        priority="P2", track="IT", next_action="Review", now=NATIVE_NOW)
    assert item.proposal.adaptation == ("Лёгкая" if adaptation is CvAdaptationDecision.LIGHT else "Существенная")
    assert item.evidence["final_verifier"] is None


@pytest.mark.parametrize("kwargs,reason", [
    ({"vacancy":"999999999"}, "VACANCY_ID_MISSING"),
    ({"now":datetime(2026, 10, 20, tzinfo=UTC)}, "FULL_JD_EVIDENCE_STALE"),
    ({"now":datetime(2026, 10, 18, 12)}, "CURRENT_TIMESTAMP_INVALID"),
    ({"now":"2026-10-18T12:00:00+00:00"}, "CURRENT_TIMESTAMP_INVALID"),
])
def test_wrong_or_stale_source_holds(tmp_path, kwargs, reason):
    with pytest.raises(VerifiedIntakeHold, match=reason):
        call(make_fixture(tmp_path), **kwargs)


@pytest.mark.parametrize("options,reason", [
    ({"final":"FAIL"}, "OBJECTIVE_FIT_OR_FINAL_VERIFIER_NOT_PASSED"),
    ({"state":"PREPARATION_REQUIRED", "adaptation":"LIGHT", "final":"FAIL"}, "OBJECTIVE_FIT_OR_FINAL_VERIFIER_NOT_PASSED"),
    ({"state":"READY", "adaptation":"NONE", "final":None}, "OBJECTIVE_FIT_OR_FINAL_VERIFIER_NOT_PASSED"),
    ({"state":"READY", "adaptation":"LIGHT", "final":None}, "OBJECTIVE_FIT_OR_FINAL_VERIFIER_NOT_PASSED"),
    ({"state":"PREPARATION_REQUIRED", "adaptation":"NONE", "final":"PASS"}, "OBJECTIVE_FIT_OR_FINAL_VERIFIER_NOT_PASSED"),

    ({"wfr":"UNKNOWN"}, "WFR_UNKNOWN"),
])
def test_unverified_semantics_hold(tmp_path, options, reason):
    with pytest.raises(VerifiedIntakeHold, match=reason):
        call(make_fixture(tmp_path, **options))


def test_unknown_adaptation_holds(tmp_path):
    paths = make_fixture(tmp_path, state="PREPARATION_REQUIRED", final=None, adaptation="LIGHT")
    _, vroot, _, _, vid = paths
    result_path = vroot / "runs" / vid / "results.jsonl"
    payload = json.loads(result_path.read_text(encoding="utf-8").strip())
    payload["semantic_decision"]["cv_adaptation"] = "UNKNOWN"
    result_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    manifest_path = vroot / "runs" / vid / "verification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["results_digest"] = "sha256:" + hashlib.sha256(result_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(VerifiedIntakeHold, match="ADAPTATION_UNKNOWN"):
        call(paths)


def test_wrong_embedded_decision_vacancy_id_holds_even_with_final_pass(tmp_path):
    paths = make_fixture(tmp_path)
    qroot, vroot, operator, store, vid = paths
    results_path = vroot / "runs" / vid / "results.jsonl"
    payload = json.loads(results_path.read_text(encoding="utf-8").strip())
    payload["semantic_decision"]["vacancy_id"] = "999999999"
    results_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    manifest_path = vroot / "runs" / vid / "verification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["results_digest"] = "sha256:" + hashlib.sha256(results_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(VerifiedIntakeHold, match="SEMANTIC_DECISION_VACANCY_ID_MISMATCH"):
        call(paths)


@pytest.mark.parametrize("key", ["pipeline_snapshot_digest", "policy_digest", "profile_digest"])
@pytest.mark.parametrize("missing", [False, True])
def test_qualification_context_digest_mismatch_or_missing_holds(tmp_path, key, missing):
    paths = make_fixture(tmp_path)
    qroot, vroot, operator, store, vid = paths
    manifest_path = qroot / "runs" / "q-synthetic" / "qualification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if missing:
        manifest.pop(key)
    else:
        manifest[key] = "sha256:" + "7" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(VerifiedIntakeHold, match="QUALIFICATION_CONTEXT_DIGEST_MISMATCH"):
        call(paths)


def test_wrong_source_qualification_id_holds(tmp_path):
    paths = make_fixture(tmp_path)
    _, vroot, _, _, vid = paths
    manifest_path = vroot / "runs" / vid / "verification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source_qualification_id"] = "other-qualification"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(VerifiedIntakeHold, match="QUALIFICATION_SOURCE_BINDING_INVALID"):
        call(paths)


def test_sqlite_evidence_digest_mutation_holds(tmp_path):
    paths = make_fixture(tmp_path)
    _, _, _, store_path, _ = paths
    import sqlite3
    connection = sqlite3.connect(store_path)
    try:
        triggers = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'full_jd_evidence'"
        ).fetchall()
        for (name,) in triggers:
            connection.execute('DROP TRIGGER "' + name.replace('"', '""') + '"')
        connection.execute(
            "UPDATE full_jd_evidence SET description = ?",
            ("Changed synthetic description",),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(VerifiedIntakeHold, match="FULL_JD_SOURCE_EVIDENCE_DIGEST_MISMATCH"):
        call(paths)


@pytest.mark.parametrize("verified_at", ["2026-10-18T12:00:00", "2026-10-18"])
def test_naive_verification_timestamp_holds(tmp_path, verified_at):
    paths = make_fixture(tmp_path)
    _, vroot, _, _, vid = paths
    results_path = vroot / "runs" / vid / "results.jsonl"
    payload = json.loads(results_path.read_text(encoding="utf-8").strip())
    payload["verified_at"] = verified_at
    results_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    manifest_path = vroot / "runs" / vid / "verification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["results_digest"] = "sha256:" + hashlib.sha256(results_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(VerifiedIntakeHold, match="VERIFICATION_TIMESTAMP_INVALID"):
        call(paths)


@pytest.mark.parametrize("final", [
    {"verdict": "PASS", "reason": "okay"},
    {"verdict": "PASS", "reason_code": "OK", "reason": "okay", "vacancy_id": "123456789"},
    {"verdict": "PASS", "reason_code": 7, "reason": "okay"},
    {"verdict": "PASS", "reason_code": "lower_case", "reason": "okay"},
    {"verdict": "PASS", "reason_code": "OK", "reason": ""},
    {"verdict": "PASS", "reason_code": "OK", "reason": "x" * 241},
])
def test_malformed_final_payload_holds(tmp_path, final):
    paths = make_fixture(tmp_path)
    _, vroot, _, _, vid = paths
    result_path = vroot / "runs" / vid / "results.jsonl"
    payload = json.loads(result_path.read_text(encoding="utf-8").strip())
    payload["final_verifier"] = final
    result_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    manifest_path = vroot / "runs" / vid / "verification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["results_digest"] = "sha256:" + hashlib.sha256(result_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(VerifiedIntakeHold, match="FINAL_VERIFIER_INVALID"):
        call(paths)
