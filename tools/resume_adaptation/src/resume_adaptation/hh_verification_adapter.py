from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Sequence
from urllib.parse import urlparse

from .errors import HHVerificationAdapterError
from .models import ApplicationChannel, OpportunityInput, PipelineOpportunityRecord

_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_RESULTS_BYTES = 4 * 1024 * 1024
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_VACANCY_PATH = re.compile(r"^/vacancy/([1-9][0-9]*)/?$")
_FUTURE_TOLERANCE = timedelta(minutes=5)
_ALLOWED_REQUIREMENT_ASSESSMENTS = {"CONFIRMED", "PARTIAL", "GAP"}
_ALLOWED_FIT = {"APPLY", "STRETCH"}
_ALLOWED_CV_ADAPTATION = {"NONE", "LIGHT", "SUBSTANTIVE"}
_ALLOWED_PLANNING_STATES = {"READY", "PREPARATION_REQUIRED"}


@dataclass(frozen=True)
class HHVerificationContract:
    qualification_adapter_ref: str
    qualification_model_ref: str
    qualification_contract_digest: str
    verification_adapter_ref: str
    verification_model_ref: str
    verification_contract_digest: str
    final_verifier_adapter_ref: str
    final_verifier_contract_digest: str
    exact_reuse_ttl_hours: int


@dataclass(frozen=True)
class HHRequirementEvidence:
    requirement_ref: str
    requirement: str
    assessment: str


@dataclass(frozen=True)
class HHVerificationEvidence:
    verification_id: str
    run_completed_at: str
    source_qualification_id: str
    vacancy_id: str
    exact_url: str
    title: str
    company_name: str
    source_state: str
    vacancy_status: str
    qualification_state: str
    verified_at: str | None
    evidence_digest: str | None
    fit: str | None
    cv_adaptation: str | None
    final_verifier: str | None
    requirements: tuple[HHRequirementEvidence, ...]
    within_exact_ttl: bool

    @property
    def has_resume_planning_decision(self) -> bool:
        return (
            self.source_state in _ALLOWED_PLANNING_STATES
            and self.vacancy_status == "LIVE"
            and self.fit in _ALLOWED_FIT
            and self.cv_adaptation in _ALLOWED_CV_ADAPTATION
            and self.verified_at is not None
            and self.evidence_digest is not None
        )


@dataclass(frozen=True)
class HHPlanningIssue:
    opportunity_id: str
    code: str
    blocking: bool
    detail: str


@dataclass(frozen=True)
class HHPlanningBatch:
    opportunities: tuple[OpportunityInput, ...]
    evidence_by_opportunity: dict[str, HHVerificationEvidence]
    issues: tuple[HHPlanningIssue, ...]

    @property
    def blocking_issue_count(self) -> int:
        return sum(1 for issue in self.issues if issue.blocking)


def current_hh_verification_contract() -> HHVerificationContract:
    try:
        from hh_retrieval.preparation_verifier import (
            ADAPTER_REF as final_adapter_ref,
            CONTRACT_DIGEST as final_contract_digest,
        )
        from hh_retrieval.qualification_codex import (
            ADAPTER_REF as qualification_adapter_ref,
            CONTRACT_DIGEST as qualification_contract_digest,
            MODEL as qualification_model_ref,
        )
        from hh_retrieval.verification_codex import (
            ADAPTER_REF as verification_adapter_ref,
            CONTRACT_DIGEST as verification_contract_digest,
            MODEL as verification_model_ref,
        )
        from hh_retrieval.verification_service import EXACT_REUSE_TTL
    except (ImportError, AttributeError) as exc:
        raise HHVerificationAdapterError(
            "HH_CURRENT_CONTRACT_UNAVAILABLE: install/use the repo's accepted hh_retrieval runtime"
        ) from exc

    ttl_hours = int(EXACT_REUSE_TTL.total_seconds() // 3600)
    if ttl_hours <= 0:
        raise HHVerificationAdapterError("HH_CURRENT_CONTRACT_INVALID_TTL")
    return HHVerificationContract(
        qualification_adapter_ref=qualification_adapter_ref,
        qualification_model_ref=qualification_model_ref,
        qualification_contract_digest=qualification_contract_digest,
        verification_adapter_ref=verification_adapter_ref,
        verification_model_ref=verification_model_ref,
        verification_contract_digest=verification_contract_digest,
        final_verifier_adapter_ref=final_adapter_ref,
        final_verifier_contract_digest=final_contract_digest,
        exact_reuse_ttl_hours=ttl_hours,
    )


def load_hh_verification_evidence(
    verification_root: str | Path,
    *,
    contract: HHVerificationContract | None = None,
    verification_ids: Sequence[str] | None = None,
    now: datetime | None = None,
) -> tuple[HHVerificationEvidence, ...]:
    active_contract = contract or current_hh_verification_contract()
    current = _utc(now or datetime.now(UTC), "now")
    root = _validate_root(verification_root)
    runs_root = _safe_child(root, "runs")
    if not runs_root.is_dir() or runs_root.is_symlink():
        raise HHVerificationAdapterError("HH_VERIFICATION_RUNS_MISSING_OR_UNSAFE")

    explicit = verification_ids is not None
    if explicit:
        selected_ids = tuple(verification_ids or ())
        if not selected_ids:
            raise HHVerificationAdapterError("HH_VERIFICATION_IDS_EMPTY")
        if len(selected_ids) != len(set(selected_ids)):
            raise HHVerificationAdapterError("HH_VERIFICATION_ID_DUPLICATE")
        run_dirs = []
        for verification_id in selected_ids:
            _validate_safe_id(verification_id)
            path = _safe_child(runs_root, verification_id)
            if not path.is_dir() or path.is_symlink():
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_RUN_MISSING:{verification_id}"
                )
            run_dirs.append(path)
    else:
        run_dirs = []
        for child in sorted(runs_root.iterdir(), key=lambda item: item.name):
            if child.is_symlink():
                raise HHVerificationAdapterError("HH_VERIFICATION_RUN_SYMLINK")
            if not child.is_dir():
                continue
            _validate_safe_id(child.name)
            if (child / "verification.json").is_file():
                run_dirs.append(child)

    evidence: list[HHVerificationEvidence] = []
    accepted_run_count = 0
    for run_dir in run_dirs:
        manifest = _read_manifest(root, run_dir)
        contract_match = _manifest_matches_contract(manifest, active_contract)
        if not contract_match:
            if explicit:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_CONTRACT_MISMATCH:{run_dir.name}"
                )
            continue
        accepted_run_count += 1
        evidence.extend(
            _read_run_evidence(
                root=root,
                run_dir=run_dir,
                manifest=manifest,
                contract=active_contract,
                now=current,
            )
        )

    if accepted_run_count == 0:
        raise HHVerificationAdapterError("HH_CURRENT_CONTRACT_VERIFICATION_RUN_NOT_FOUND")

    latest: dict[str, HHVerificationEvidence] = {}
    latest_completed: dict[str, datetime] = {}
    for item in evidence:
        completed = _parse_timestamp(item.run_completed_at, "run_completed_at")
        previous = latest.get(item.vacancy_id)
        if previous is None:
            latest[item.vacancy_id] = item
            latest_completed[item.vacancy_id] = completed
            continue
        previous_completed = latest_completed[item.vacancy_id]
        if completed > previous_completed:
            latest[item.vacancy_id] = item
            latest_completed[item.vacancy_id] = completed
            continue
        if completed == previous_completed and item != previous:
            raise HHVerificationAdapterError(
                f"HH_VERIFICATION_LATEST_CONFLICT:{item.vacancy_id}"
            )

    return tuple(sorted(latest.values(), key=lambda item: int(item.vacancy_id)))


def build_hh_planning_batch(
    pipeline_records: Sequence[PipelineOpportunityRecord],
    verification_evidence: Sequence[HHVerificationEvidence],
    *,
    priority: str = "P1",
    required_stage: str = "К отклику",
) -> HHPlanningBatch:
    by_vacancy_id = {item.vacancy_id: item for item in verification_evidence}
    if len(by_vacancy_id) != len(verification_evidence):
        raise HHVerificationAdapterError("HH_EVIDENCE_DUPLICATE_VACANCY_ID")

    opportunities: list[OpportunityInput] = []
    evidence_by_opportunity: dict[str, HHVerificationEvidence] = {}
    issues: list[HHPlanningIssue] = []
    seen_vacancy_ids: dict[str, str] = {}

    candidates = [
        record
        for record in pipeline_records
        if record.priority.strip().casefold() == priority.strip().casefold()
        and record.application_channel is ApplicationChannel.HEADHUNTER
    ]
    for record in candidates:
        opportunity_id = record.opportunity_id.strip()
        if not opportunity_id:
            issues.append(
                HHPlanningIssue(
                    "", "MISSING_OPPORTUNITY_ID", True, "Pipeline row has no Opportunity ID"
                )
            )
            continue

        hard_blockers = [
            code for code in record.blockers if code not in {"MISSING_ADAPTATION_LABEL"}
        ]
        if hard_blockers:
            issues.append(
                HHPlanningIssue(
                    opportunity_id,
                    "PIPELINE_BLOCKED",
                    True,
                    ",".join(sorted(set(hard_blockers))),
                )
            )
            continue
        if record.stage.strip().casefold() != required_stage.strip().casefold():
            issues.append(
                HHPlanningIssue(
                    opportunity_id,
                    "PIPELINE_STAGE_NOT_PLANNABLE",
                    True,
                    f"expected {required_stage!r}, got {record.stage!r}",
                )
            )
            continue

        try:
            vacancy_id = hh_vacancy_id_from_url(record.vacancy_url)
        except HHVerificationAdapterError as exc:
            issues.append(
                HHPlanningIssue(opportunity_id, "PIPELINE_HH_URL_INVALID", True, str(exc))
            )
            continue

        previous_opp = seen_vacancy_ids.get(vacancy_id)
        if previous_opp is not None and previous_opp != opportunity_id:
            issues.append(
                HHPlanningIssue(
                    opportunity_id,
                    "PIPELINE_DUPLICATE_HH_VACANCY",
                    True,
                    f"vacancy {vacancy_id} already mapped to {previous_opp}",
                )
            )
            continue
        seen_vacancy_ids[vacancy_id] = opportunity_id

        source = by_vacancy_id.get(vacancy_id)
        if source is None:
            issues.append(
                HHPlanningIssue(
                    opportunity_id,
                    "HH_VERIFICATION_EVIDENCE_MISSING",
                    True,
                    f"no current-contract HH verification evidence for vacancy {vacancy_id}",
                )
            )
            continue

        if hh_vacancy_id_from_url(source.exact_url) != vacancy_id:
            issues.append(
                HHPlanningIssue(
                    opportunity_id,
                    "HH_VERIFICATION_URL_ID_MISMATCH",
                    True,
                    f"verification exact URL does not match vacancy {vacancy_id}",
                )
            )
            continue
        if not source.has_resume_planning_decision:
            issues.append(
                HHPlanningIssue(
                    opportunity_id,
                    "HH_VERIFICATION_NOT_PLANNABLE",
                    True,
                    f"state={source.source_state}, vacancy_status={source.vacancy_status}",
                )
            )
            continue

        if not source.within_exact_ttl:
            issues.append(
                HHPlanningIssue(
                    opportunity_id,
                    "HH_EVIDENCE_OUTSIDE_MATERIALIZATION_TTL",
                    False,
                    "planning allowed; persistent HH resume materialization still requires freshness",
                )
            )
        if source.source_state == "PREPARATION_REQUIRED" and source.cv_adaptation == "NONE":
            issues.append(
                HHPlanningIssue(
                    opportunity_id,
                    "NON_RESUME_PREPARATION_REMAINS",
                    False,
                    "HH preparation state is not caused by resume adaptation",
                )
            )

        label = {
            "NONE": "NONE",
            "LIGHT": "LIGHT",
            "SUBSTANTIVE": "SUBSTANTIVE",
        }[source.cv_adaptation or ""]
        opportunities.append(
            OpportunityInput(
                opportunity_id=opportunity_id,
                vacancy_source_url=source.exact_url,
                vacancy_fingerprint=source.evidence_digest or "",
                vacancy_evidence_checked_at=source.verified_at or "",
                application_channel=ApplicationChannel.HEADHUNTER,
                source_adaptation_label=label,
            )
        )
        evidence_by_opportunity[opportunity_id] = source

    return HHPlanningBatch(
        opportunities=tuple(opportunities),
        evidence_by_opportunity=evidence_by_opportunity,
        issues=tuple(issues),
    )


def hh_vacancy_id_from_url(url: str) -> str:
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").casefold()
    if parsed.scheme != "https" or not (host == "hh.ru" or host.endswith(".hh.ru")):
        raise HHVerificationAdapterError("HH_EXACT_URL_HOST_INVALID")
    match = _VACANCY_PATH.fullmatch(parsed.path)
    if match is None:
        raise HHVerificationAdapterError("HH_EXACT_URL_PATH_INVALID")
    return match.group(1)


def _read_run_evidence(
    *,
    root: Path,
    run_dir: Path,
    manifest: dict[str, object],
    contract: HHVerificationContract,
    now: datetime,
) -> list[HHVerificationEvidence]:
    verification_id = run_dir.name
    completed_at = _parse_timestamp(_required_str(manifest, "completed_at"), "completed_at")
    if completed_at > now + _FUTURE_TOLERANCE:
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_COMPLETED_IN_FUTURE:{verification_id}"
        )

    source_qualification_id = _required_str(manifest, "source_qualification_id")
    source_candidate_batch_digest = _required_str(manifest, "source_candidate_batch_digest")
    _validate_digest(source_candidate_batch_digest, "source_candidate_batch_digest")
    for name in ("pipeline_write_count", "cv_fork_count", "auto_apply_count"):
        if manifest.get(name) != 0:
            raise HHVerificationAdapterError(
                f"HH_VERIFICATION_WRITE_BOUNDARY_BREACH:{verification_id}:{name}"
            )
    if manifest.get("exact_reuse_ttl_hours") != contract.exact_reuse_ttl_hours:
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_TTL_CONTRACT_MISMATCH:{verification_id}"
        )

    expected_ref = f"runs/{verification_id}/results.jsonl"
    if manifest.get("results_ref") != expected_ref:
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_RESULTS_REF_INVALID:{verification_id}"
        )
    results_digest = _required_str(manifest, "results_digest")
    _validate_digest(results_digest, "results_digest")

    results_path = _safe_child(run_dir, "results.jsonl")
    raw = _read_bytes(root, results_path, _MAX_RESULTS_BYTES)
    if _sha256_ref(raw) != results_digest:
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_RESULTS_DIGEST_MISMATCH:{verification_id}"
        )

    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for line_number, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HHVerificationAdapterError(
                f"HH_VERIFICATION_RESULTS_JSONL_INVALID:{verification_id}:{line_number}"
            ) from exc
        if not isinstance(row, dict):
            raise HHVerificationAdapterError(
                f"HH_VERIFICATION_RESULT_ROW_INVALID:{verification_id}:{line_number}"
            )
        vacancy_id = _required_str(row, "vacancy_id")
        if not re.fullmatch(r"[1-9][0-9]*", vacancy_id):
            raise HHVerificationAdapterError(
                f"HH_VERIFICATION_VACANCY_ID_INVALID:{verification_id}:{line_number}"
            )
        if vacancy_id in seen:
            raise HHVerificationAdapterError(
                f"HH_VERIFICATION_VACANCY_ID_DUPLICATE:{verification_id}:{vacancy_id}"
            )
        seen.add(vacancy_id)
        rows.append(row)

    counts = manifest.get("counts")
    if not isinstance(counts, dict) or counts.get("targets") != len(rows):
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_TARGET_ACCOUNTING_MISMATCH:{verification_id}"
        )

    output: list[HHVerificationEvidence] = []
    for row in rows:
        vacancy_id = _required_str(row, "vacancy_id")
        exact_url = _required_str(row, "exact_url")
        if hh_vacancy_id_from_url(exact_url) != vacancy_id:
            raise HHVerificationAdapterError(
                f"HH_VERIFICATION_EXACT_IDENTITY_MISMATCH:{verification_id}:{vacancy_id}"
            )
        source_state = _required_str(row, "state")
        vacancy_status = _required_str(row, "vacancy_status")
        title = _required_str(row, "title")
        company_name = _required_str(row, "company_name")
        qualification_state = _required_str(row, "qualification_state")
        verified_at_raw = row.get("verified_at")
        verified_at: str | None = None
        within_ttl = False
        if verified_at_raw is not None:
            if not isinstance(verified_at_raw, str) or not verified_at_raw.strip():
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_VERIFIED_AT_INVALID:{verification_id}:{vacancy_id}"
                )
            verified_dt = _parse_timestamp(verified_at_raw, "verified_at")
            if verified_dt > now + _FUTURE_TOLERANCE:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_VERIFIED_IN_FUTURE:{verification_id}:{vacancy_id}"
                )
            verified_at = verified_dt.isoformat()
            within_ttl = now - verified_dt <= timedelta(
                hours=contract.exact_reuse_ttl_hours
            )

        evidence_digest_raw = row.get("evidence_digest")
        evidence_digest: str | None = None
        if evidence_digest_raw is not None:
            if not isinstance(evidence_digest_raw, str):
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_EVIDENCE_DIGEST_INVALID:{verification_id}:{vacancy_id}"
                )
            _validate_digest(evidence_digest_raw, "evidence_digest")
            evidence_digest = evidence_digest_raw

        fit: str | None = None
        cv_adaptation: str | None = None
        requirements: tuple[HHRequirementEvidence, ...] = ()
        semantic = row.get("semantic_decision")
        if semantic is not None:
            if not isinstance(semantic, dict):
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_SEMANTIC_INVALID:{verification_id}:{vacancy_id}"
                )
            if _required_str(semantic, "vacancy_id") != vacancy_id:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_SEMANTIC_IDENTITY_MISMATCH:{verification_id}:{vacancy_id}"
                )
            fit = _required_str(semantic, "fit")
            cv_adaptation = _required_str(semantic, "cv_adaptation")
            if fit not in {"APPLY", "STRETCH", "SKIP", "HOLD_VERIFY"}:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_FIT_INVALID:{verification_id}:{vacancy_id}"
                )
            if cv_adaptation not in _ALLOWED_CV_ADAPTATION:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_CV_ADAPTATION_INVALID:{verification_id}:{vacancy_id}"
                )
            requirements_raw = semantic.get("requirements")
            if not isinstance(requirements_raw, list) or len(requirements_raw) > 12:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_REQUIREMENTS_INVALID:{verification_id}:{vacancy_id}"
                )
            sanitized_requirements: list[HHRequirementEvidence] = []
            for index, requirement_row in enumerate(requirements_raw, start=1):
                if not isinstance(requirement_row, dict):
                    raise HHVerificationAdapterError(
                        f"HH_VERIFICATION_REQUIREMENT_INVALID:{verification_id}:{vacancy_id}:{index}"
                    )
                requirement_text = _required_str(requirement_row, "requirement")
                assessment = _required_str(requirement_row, "assessment")
                if len(requirement_text) > 240 or assessment not in _ALLOWED_REQUIREMENT_ASSESSMENTS:
                    raise HHVerificationAdapterError(
                        f"HH_VERIFICATION_REQUIREMENT_INVALID:{verification_id}:{vacancy_id}:{index}"
                    )
                sanitized_requirements.append(
                    HHRequirementEvidence(
                        requirement_ref=f"HHREQ-{vacancy_id}-{index:02d}",
                        requirement=requirement_text,
                        assessment=assessment,
                    )
                )
            requirements = tuple(sanitized_requirements)

        final_verifier: str | None = None
        final = row.get("final_verifier")
        if final is not None:
            if not isinstance(final, dict):
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_FINAL_INVALID:{verification_id}:{vacancy_id}"
                )
            final_verifier = _required_str(final, "verdict")
            if final_verifier not in {"PASS", "FAIL"}:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_FINAL_VERDICT_INVALID:{verification_id}:{vacancy_id}"
                )

        if source_state in _ALLOWED_PLANNING_STATES:
            if not isinstance(semantic, dict):
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_PLANNING_SEMANTIC_MISSING:{verification_id}:{vacancy_id}"
                )
            if (
                semantic.get("scope") != "PASS"
                or semantic.get("geography") != "PASS"
                or semantic.get("eligibility") != "PASS"
                or semantic.get("work_from_russia") not in {"CONFIRMED", "NOT_APPLICABLE"}
            ):
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_PLANNING_GATES_INVALID:{verification_id}:{vacancy_id}"
                )
            if not requirements:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_PLANNING_REQUIREMENTS_MISSING:{verification_id}:{vacancy_id}"
                )
            if vacancy_status != "LIVE" or verified_at is None or evidence_digest is None:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_PLANNING_ROW_INCOMPLETE:{verification_id}:{vacancy_id}"
                )
            if fit not in _ALLOWED_FIT or cv_adaptation not in _ALLOWED_CV_ADAPTATION:
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_PLANNING_DECISION_INVALID:{verification_id}:{vacancy_id}"
                )
            if cv_adaptation in {"LIGHT", "SUBSTANTIVE"} and source_state != "PREPARATION_REQUIRED":
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_STATE_CV_MISMATCH:{verification_id}:{vacancy_id}"
                )
            if source_state == "READY" and (
                cv_adaptation != "NONE" or final_verifier != "PASS"
            ):
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_READY_INVARIANT_FAILED:{verification_id}:{vacancy_id}"
                )
            if (
                source_state == "PREPARATION_REQUIRED"
                and cv_adaptation == "NONE"
                and final_verifier != "FAIL"
            ):
                raise HHVerificationAdapterError(
                    f"HH_VERIFICATION_PREPARATION_INVARIANT_FAILED:{verification_id}:{vacancy_id}"
                )

        output.append(
            HHVerificationEvidence(
                verification_id=verification_id,
                run_completed_at=completed_at.isoformat(),
                source_qualification_id=source_qualification_id,
                vacancy_id=vacancy_id,
                exact_url=exact_url,
                title=title,
                company_name=company_name,
                source_state=source_state,
                vacancy_status=vacancy_status,
                qualification_state=qualification_state,
                verified_at=verified_at,
                evidence_digest=evidence_digest,
                fit=fit,
                cv_adaptation=cv_adaptation,
                final_verifier=final_verifier,
                requirements=requirements,
                within_exact_ttl=within_ttl,
            )
        )
    return output


def _read_manifest(root: Path, run_dir: Path) -> dict[str, object]:
    verification_id = run_dir.name
    path = _safe_child(run_dir, "verification.json")
    raw = _read_bytes(root, path, _MAX_MANIFEST_BYTES)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_MANIFEST_INVALID:{verification_id}"
        ) from exc
    if not isinstance(payload, dict):
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_MANIFEST_INVALID:{verification_id}"
        )
    if (
        payload.get("schema_version") != 1
        or payload.get("verification_id") != verification_id
        or payload.get("state") != "COMPLETE"
    ):
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_MANIFEST_IDENTITY_INVALID:{verification_id}"
        )
    return payload


def _manifest_matches_contract(
    manifest: dict[str, object], contract: HHVerificationContract
) -> bool:
    adapter_refs = (
        manifest.get("qualification_adapter_ref"),
        manifest.get("verification_adapter_ref"),
        manifest.get("final_verifier_adapter_ref"),
    )
    current_refs = (
        contract.qualification_adapter_ref,
        contract.verification_adapter_ref,
        contract.final_verifier_adapter_ref,
    )
    if adapter_refs != current_refs:
        return False

    exact_fields = {
        "qualification_model_ref": contract.qualification_model_ref,
        "qualification_contract_digest": contract.qualification_contract_digest,
        "verification_model_ref": contract.verification_model_ref,
        "verification_contract_digest": contract.verification_contract_digest,
        "final_verifier_contract_digest": contract.final_verifier_contract_digest,
    }
    for name, expected in exact_fields.items():
        value = manifest.get(name)
        if value != expected:
            raise HHVerificationAdapterError(
                f"HH_VERIFICATION_CURRENT_CONTRACT_FIELD_MISMATCH:{name}"
            )
    return True


def _validate_root(value: str | Path) -> Path:
    candidate = Path(value).expanduser()
    if candidate.is_symlink():
        raise HHVerificationAdapterError("HH_VERIFICATION_ROOT_SYMLINK")
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise HHVerificationAdapterError("HH_VERIFICATION_ROOT_MISSING") from exc
    if not resolved.is_dir():
        raise HHVerificationAdapterError("HH_VERIFICATION_ROOT_NOT_DIRECTORY")
    return resolved


def _safe_child(parent: Path, *parts: str) -> Path:
    candidate = parent.joinpath(*parts)
    try:
        resolved_parent = parent.resolve(strict=True)
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise HHVerificationAdapterError("HH_VERIFICATION_PATH_INVALID") from exc
    if resolved != resolved_parent and resolved_parent not in resolved.parents:
        raise HHVerificationAdapterError("HH_VERIFICATION_PATH_ESCAPE")
    return candidate


def _read_bytes(root: Path, path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_FILE_MISSING_OR_UNSAFE:{path.name}"
        )
    resolved_root = root.resolve(strict=True)
    resolved_path = path.resolve(strict=True)
    if resolved_root not in resolved_path.parents:
        raise HHVerificationAdapterError("HH_VERIFICATION_PATH_ESCAPE")
    raw = resolved_path.read_bytes()
    if len(raw) > limit:
        raise HHVerificationAdapterError(f"HH_VERIFICATION_FILE_TOO_LARGE:{path.name}")
    return raw


def _validate_safe_id(value: str) -> None:
    if not isinstance(value, str) or _SAFE_ID.fullmatch(value) is None:
        raise HHVerificationAdapterError("HH_VERIFICATION_ID_INVALID")


def _required_str(mapping: dict[str, object], name: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise HHVerificationAdapterError(f"HH_VERIFICATION_FIELD_INVALID:{name}")
    return value.strip()


def _validate_digest(value: str, name: str) -> None:
    if _SHA256.fullmatch(value) is None:
        raise HHVerificationAdapterError(f"HH_VERIFICATION_DIGEST_INVALID:{name}")


def _sha256_ref(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _parse_timestamp(value: str, name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HHVerificationAdapterError(
            f"HH_VERIFICATION_TIMESTAMP_INVALID:{name}"
        ) from exc
    return _utc(parsed, name)


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise HHVerificationAdapterError(f"HH_VERIFICATION_TIMESTAMP_NAIVE:{name}")
    return value.astimezone(UTC)
