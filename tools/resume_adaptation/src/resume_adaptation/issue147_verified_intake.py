"""Bind validated MVP-C verification artifacts to an Action 1 intake proposal.

This is a local read-only adapter. Parent code remains responsible for Sheet write authority.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Mapping

from hh_retrieval.preparation_verifier import ADAPTER_REF as FINAL_ADAPTER_REF
from hh_retrieval.preparation_verifier import FinalVerifierError, validate_response
from hh_retrieval.qualification_codex import ADAPTER_REF as QUALIFICATION_ADAPTER_REF
from hh_retrieval.qualification_codex import CONTRACT_DIGEST as QUALIFICATION_CONTRACT_DIGEST
from hh_retrieval.qualification_codex import MODEL as QUALIFICATION_MODEL
from hh_retrieval.verification_codex import ADAPTER_REF as VERIFICATION_ADAPTER_REF
from hh_retrieval.verification_codex import MODEL as VERIFICATION_MODEL
from hh_retrieval.verification_codex import CONTRACT_DIGEST as VERIFICATION_CONTRACT_DIGEST
from hh_retrieval.preparation_verifier import CONTRACT_DIGEST as FINAL_CONTRACT_DIGEST
from hh_retrieval.phase10 import _evidence_from_row
from hh_retrieval.phase10 import _validate_digest
import sqlite3
from hh_retrieval.verification_models import FitDecision
from hh_retrieval.verification_models import FinalVerifierVerdict


from hh_retrieval.verification_qualification_binding import load_explicit_qualification_binding
from hh_retrieval.verification_state import (
    VerificationStateError,
    read_results_bytes,
    read_verification_manifest,
)

from .issue147_intake_executor import ApprovedIntake
from .issue147_intake_plan import IntakeProposal


class VerifiedIntakeHold(ValueError):
    """Evidence cannot safely support an intake proposal."""


def build_verified_intake(
    *, verification_root: Path,
    qualification_root: Path,
    operator_root: Path,
    verification_id: str,
    vacancy_id: str,
    opportunity_id: str,
    batch_id: str,
    priority: str,
    track: str,
    next_action: str,
    phase10_store_path: Path,
    expected_pipeline_digest: str,
    expected_policy_digest: str,
    expected_profile_digest: str,
    now: datetime | None = None,
    family_binding: str | None = None,
) -> ApprovedIntake:
    """Create typed ApprovedIntake only from exact current, validated MVP-C evidence.

    Company/title/URL/geography/WFR/adaptation are sourced from artifact evidence; no
    values are inferred. Dates use the artifact timestamp. Family binding is separate.
    """
    try:
        manifest = read_verification_manifest(verification_root, verification_id)
        raw = read_results_bytes(verification_root, verification_id)
    except (VerificationStateError, OSError, ValueError):
        raise VerifiedIntakeHold("VERIFICATION_ARTIFACT_MISSING_OR_INVALID") from None
    if manifest.get("state") != "COMPLETE" or manifest.get("verification_id") != verification_id:
        raise VerifiedIntakeHold("VERIFICATION_NOT_COMPLETE")
    for key, expected in (("pipeline_snapshot_digest", expected_pipeline_digest),
                          ("policy_digest", expected_policy_digest),
                          ("profile_digest", expected_profile_digest)):
        if not isinstance(expected, str) or manifest.get(key) != expected:
            raise VerifiedIntakeHold("CURRENT_CONTEXT_DIGEST_MISMATCH:" + key)
    expected_contracts = (
        ("qualification_adapter_ref", QUALIFICATION_ADAPTER_REF),
        ("qualification_model_ref", QUALIFICATION_MODEL),
        ("qualification_contract_digest", QUALIFICATION_CONTRACT_DIGEST),
        ("verification_adapter_ref", VERIFICATION_ADAPTER_REF),
        ("verification_model_ref", VERIFICATION_MODEL),
        ("verification_contract_digest", VERIFICATION_CONTRACT_DIGEST),
        ("final_verifier_adapter_ref", FINAL_ADAPTER_REF),
        ("final_verifier_contract_digest", FINAL_CONTRACT_DIGEST),
    )
    for key, expected in expected_contracts:
        if manifest.get(key) != expected:
            raise VerifiedIntakeHold("MVP_C_CONTRACT_MISMATCH:" + key)
    try:
        binding = load_explicit_qualification_binding(
            qroot=qualification_root, operator_root=operator_root,
            qualification_id=str(manifest["source_qualification_id"]),
        )
    except Exception:
        raise VerifiedIntakeHold("QUALIFICATION_SOURCE_BINDING_INVALID") from None
    if binding.qualification_id != manifest.get("source_qualification_id"):
        raise VerifiedIntakeHold("QUALIFICATION_SOURCE_BINDING_INVALID")
    qualification_manifest = binding.manifest
    if qualification_manifest.get("qualification_id") not in (None, binding.qualification_id):
        raise VerifiedIntakeHold("QUALIFICATION_SOURCE_BINDING_INVALID")
    for key, expected in (("pipeline_snapshot_digest", expected_pipeline_digest),
                          ("policy_digest", expected_policy_digest),
                          ("profile_digest", expected_profile_digest)):
        value = qualification_manifest.get(key)
        if (not isinstance(value, str) or not value
                or value != manifest.get(key) or value != expected):
            raise VerifiedIntakeHold("QUALIFICATION_CONTEXT_DIGEST_MISMATCH:" + key)
    try:
        rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise VerifiedIntakeHold("VERIFICATION_RESULTS_INVALID") from None
    selected = [row for row in rows if isinstance(row, dict) and row.get("vacancy_id") == vacancy_id]
    if len(selected) != 1:
        raise VerifiedIntakeHold("VACANCY_ID_MISSING_OR_AMBIGUOUS")
    row = selected[0]
    source_evidence = None
    try:
        if not phase10_store_path.is_file() or phase10_store_path.is_symlink():
            raise ValueError
        _validate_digest(row.get("evidence_digest"), "evidence_digest")
        connection = sqlite3.connect(f"file:{phase10_store_path.resolve()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            source_row = connection.execute("SELECT * FROM full_jd_evidence WHERE evidence_digest = ?", (row["evidence_digest"],)).fetchone()
            if source_row is not None:
                source_evidence = _evidence_from_row(source_row)
        finally:
            connection.close()
    except Exception:
        raise VerifiedIntakeHold("FULL_JD_SOURCE_EVIDENCE_MISSING_OR_INVALID") from None
    if source_evidence is None or source_evidence.vacancy_id != vacancy_id:
        raise VerifiedIntakeHold("FULL_JD_SOURCE_EVIDENCE_MISSING_OR_MISMATCHED")
    if source_evidence.evidence_digest != row.get("evidence_digest"):
        raise VerifiedIntakeHold("FULL_JD_SOURCE_EVIDENCE_DIGEST_MISMATCH")
    if row.get("exact_url") != source_evidence.exact_url or row.get("title") != source_evidence.title or row.get("company_name") != source_evidence.company_name:
        raise VerifiedIntakeHold("FULL_JD_SOURCE_FACT_MISMATCH")
    decision = row.get("semantic_decision")
    final = row.get("final_verifier")
    if (not isinstance(decision, dict)
            or decision.get("vacancy_id") != vacancy_id
            or decision.get("vacancy_id") != row.get("vacancy_id")):
        raise VerifiedIntakeHold("SEMANTIC_DECISION_VACANCY_ID_MISMATCH")
    state = row.get("state")
    adaptation = decision.get("cv_adaptation") if isinstance(decision, dict) else None
    if adaptation not in {"NONE", "LIGHT", "SUBSTANTIVE"}:
        raise VerifiedIntakeHold("ADAPTATION_UNKNOWN")
    final_decision = None
    if final is not None:
        try:
            if not isinstance(final, dict) or any(type(final.get(key)) is not str for key in ("verdict", "reason_code", "reason")):
                raise ValueError
            final_decision = validate_response(final)
        except (FinalVerifierError, TypeError, ValueError):
            raise VerifiedIntakeHold("FINAL_VERIFIER_INVALID") from None
    ready_binding = (
        state == "READY" and adaptation == "NONE"
        and final_decision is not None and final_decision.verdict is FinalVerifierVerdict.PASS
    )
    preparation_binding = (
        state == "PREPARATION_REQUIRED"
        and adaptation in {"LIGHT", "SUBSTANTIVE"}
        and final is None
    )
    if not (ready_binding or preparation_binding):
        raise VerifiedIntakeHold("OBJECTIVE_FIT_OR_FINAL_VERIFIER_NOT_PASSED")
    if decision.get("fit") not in {FitDecision.APPLY.value, FitDecision.STRETCH.value}:
        raise VerifiedIntakeHold("FIT_NOT_APPLY_OR_STRETCH")
    if (decision.get("scope") != "PASS" or decision.get("geography") != "PASS"
        or decision.get("eligibility") != "PASS"):
        raise VerifiedIntakeHold("OBJECTIVE_ELIGIBILITY_NOT_PASSED")
    if decision.get("work_from_russia") not in {"CONFIRMED", "NOT_APPLICABLE"}:
        raise VerifiedIntakeHold("WFR_UNKNOWN")
    evidence_digest = row.get("evidence_digest")
    verified_at = row.get("verified_at")
    if not isinstance(evidence_digest, str) or not evidence_digest.startswith("sha256:"):
        raise VerifiedIntakeHold("FULL_JD_EVIDENCE_DIGEST_MISSING")
    if not re.fullmatch(r"[1-9][0-9]*", vacancy_id) or source_evidence.vacancy_status.value != "LIVE":
        raise VerifiedIntakeHold("VACANCY_ID_OR_LIVE_STATUS_INVALID")
    try:
        parsed_verified = datetime.fromisoformat(verified_at)
        if parsed_verified.tzinfo is None or parsed_verified.utcoffset() is None:
            raise ValueError
        verified = parsed_verified.astimezone(UTC)
    except (TypeError, ValueError):
        raise VerifiedIntakeHold("VERIFICATION_TIMESTAMP_INVALID") from None
    current_value = datetime.now(UTC) if now is None else now
    if not isinstance(current_value, datetime) or current_value.tzinfo is None or current_value.utcoffset() is None:
        raise VerifiedIntakeHold("CURRENT_TIMESTAMP_INVALID")
    current = current_value.astimezone(UTC)
    captured = source_evidence.retrieved_at
    if captured.tzinfo is None or captured > current + timedelta(minutes=5):
        raise VerifiedIntakeHold("FULL_JD_CAPTURE_TIMESTAMP_INVALID")
    if current - captured.astimezone(UTC) > timedelta(hours=24):
        raise VerifiedIntakeHold("FULL_JD_EVIDENCE_STALE")
    if verified > current + timedelta(minutes=5) or current - verified > timedelta(hours=24):
        raise VerifiedIntakeHold("FULL_JD_EVIDENCE_STALE")
    if not all(isinstance(row.get(key), str) and row[key].strip() for key in ("exact_url", "title", "company_name")):
        raise VerifiedIntakeHold("MANDATORY_VACANCY_FACT_MISSING")
    if row.get("vacancy_status") != "LIVE":
        raise VerifiedIntakeHold("VACANCY_NOT_LIVE")
    if adaptation != "NONE" and state != "PREPARATION_REQUIRED":
        raise VerifiedIntakeHold("PREPARATION_STATE_MISMATCH")
    if adaptation == "NONE" and state != "READY":
        raise VerifiedIntakeHold("READY_STATE_MISMATCH")
    if family_binding is None:
        family_binding = "FAMILY_BINDING_NOT_PROVEN"
    geography = source_evidence.area or source_evidence.work_format
    if not isinstance(geography, str) or not geography.strip():
        raise VerifiedIntakeHold("GEOGRAPHY_FACT_MISSING")
    checked_date = captured.date().isoformat()
    proposal = IntakeProposal(
        batch_id=batch_id, opportunity_id=opportunity_id, company=row["company_name"],
        title=row["title"], exact_hh_url=row["exact_url"], vacancy_id=vacancy_id,
        checked_date=checked_date, geography=geography,
        wfr_status="Подтверждено" if decision["work_from_russia"] == "CONFIRMED" else "Не требуется",
        fit=decision["fit"], priority=priority, track=track,
        adaptation={"NONE": "Не нужна", "LIGHT": "Лёгкая", "SUBSTANTIVE": "Существенная"}[adaptation],
        next_action=next_action,
        notes="MVP-C verified; evidence=" + evidence_digest + "; family=" + family_binding,
        discovery_date=checked_date, source_scope="HH exact full-JD verification",
        source_sha256=evidence_digest.removeprefix("sha256:"),
        review_binding="mvp-c:" + verification_id + ":" + hashlib.sha256(raw).hexdigest(),
        critical_unknown=False,
    )
    approved_evidence: Mapping[str, object] = {
        "decision": proposal.fit, "vacancy_id": vacancy_id,
        "source_sha256": proposal.source_sha256, "fit": proposal.fit,
        "wfr_status": proposal.wfr_status, "critical_unknown": False,
        "approved": True, "verification_id": verification_id,
        "evidence_digest": evidence_digest, "verified_at": verified_at,
        "final_verifier": final,
    }
    return ApprovedIntake(proposal, approved_evidence)
