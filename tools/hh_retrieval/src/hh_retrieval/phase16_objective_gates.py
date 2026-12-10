from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ACCEPTED_PHASE16_OUTPUT_DIGEST = (
    "sha256:33c54daa8b9d5db5e5587f5b2189906bf45f0785ec9f13cf8366b95ae1a88605"
)
ACCEPTED_REVIEWABLE_COUNT = 471
ACCEPTED_HOLD_VERIFY_COUNT = 12
ACCEPTED_HISTORY_COUNT = 1
PHASE16_REVISION = "phase16-downstream-handoff-v1"
OBJECTIVE_GATE_REVISION = "phase16-objective-gates-v1"

_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_VACANCY_ID = re.compile(r"^[1-9][0-9]*$")
_REQUIRED_PENDING = {
    "geography_eligibility": "PENDING",
    "work_from_russia": "PENDING",
    "scope_eligibility": "PENDING",
    "eligibility": "PENDING",
    "fit": "PENDING",
    "duplicate_check": "PENDING_PIPELINE_HISTORY",
    "cv_adaptation": "PENDING",
}


class Phase16ObjectiveGateError(RuntimeError):
    """Raised when objective-gate materialization cannot proceed safely."""


GeoClass = Literal["RUSSIA", "FOREIGN", "UNKNOWN"]
GateDecision = Literal["PASS", "FAIL", "UNKNOWN"]
WorkFromRussia = Literal["NOT_APPLICABLE", "CONFIRMED", "UNKNOWN", "NO"]


@dataclass(frozen=True, slots=True)
class ObjectiveGateDecision:
    vacancy_id: str
    geo_class: GeoClass
    geography_eligibility: GateDecision
    work_from_russia: WorkFromRussia
    scope_eligibility: GateDecision
    geography_evidence: str
    work_from_russia_evidence: str | None
    scope_evidence: str


def load_phase16_reviewable_handoff(
    path: str | Path,
    *,
    expected_digest: str = ACCEPTED_PHASE16_OUTPUT_DIGEST,
    expected_reviewable_count: int = ACCEPTED_REVIEWABLE_COUNT,
    expected_hold_verify_count: int = ACCEPTED_HOLD_VERIFY_COUNT,
    expected_history_count: int = ACCEPTED_HISTORY_COUNT,
) -> list[dict[str, object]]:
    """Validate an immutable Phase16 handoff and return only reviewable LIVE rows."""
    _require_user_local_runtime()
    _require_digest(expected_digest)
    source = Path(path)
    if not source.is_file():
        raise Phase16ObjectiveGateError("Phase16 handoff must be an existing regular file.")
    try:
        payload = source.read_bytes()
    except OSError as exc:
        raise Phase16ObjectiveGateError("Phase16 handoff could not be read safely.") from exc
    actual_digest = "sha256:" + hashlib.sha256(payload).hexdigest()
    if actual_digest != expected_digest:
        raise Phase16ObjectiveGateError("Phase16 handoff digest does not match accepted output digest.")

    reviewable: list[dict[str, object]] = []
    counts = {"VERIFIED_LIVE_PENDING_GATES": 0, "HOLD_VERIFY": 0, "HISTORY": 0}
    seen: set[str] = set()
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Phase16ObjectiveGateError("Phase16 handoff must be UTF-8 JSONL.") from exc

    for raw_line in text.splitlines():
        if not raw_line.strip():
            continue
        try:
            raw = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            raise Phase16ObjectiveGateError("Phase16 handoff contains malformed JSONL.") from exc
        if not isinstance(raw, dict):
            raise Phase16ObjectiveGateError("Phase16 handoff row must be a JSON object.")
        vacancy_id = _require_vacancy_id(raw.get("vacancy_id"))
        if vacancy_id in seen:
            raise Phase16ObjectiveGateError("Phase16 handoff contains duplicate vacancy ids.")
        seen.add(vacancy_id)
        state = raw.get("sourcing_state")
        if state not in counts:
            raise Phase16ObjectiveGateError("Phase16 handoff contains an unsupported sourcing state.")
        counts[str(state)] += 1
        if state == "VERIFIED_LIVE_PENDING_GATES":
            _validate_reviewable_row(raw)
            reviewable.append(raw)

    expected = {
        "VERIFIED_LIVE_PENDING_GATES": expected_reviewable_count,
        "HOLD_VERIFY": expected_hold_verify_count,
        "HISTORY": expected_history_count,
    }
    if counts != expected:
        raise Phase16ObjectiveGateError(
            "Phase16 handoff partition does not match accepted objective-gate input."
        )
    return sorted(reviewable, key=lambda row: int(str(row["vacancy_id"])))


def apply_objective_gate_decisions(
    rows: list[dict[str, object]], decisions: list[ObjectiveGateDecision]
) -> list[dict[str, object]]:
    """Apply only geography/work-from-Russia/scope decisions; later gates stay pending."""
    _require_user_local_runtime()
    row_by_id: dict[str, dict[str, object]] = {}
    for row in rows:
        _validate_reviewable_row(row)
        vacancy_id = _require_vacancy_id(row.get("vacancy_id"))
        if vacancy_id in row_by_id:
            raise Phase16ObjectiveGateError("Reviewable rows contain duplicate vacancy ids.")
        row_by_id[vacancy_id] = row

    decision_by_id: dict[str, ObjectiveGateDecision] = {}
    for decision in decisions:
        vacancy_id = _require_vacancy_id(decision.vacancy_id)
        if vacancy_id in decision_by_id:
            raise Phase16ObjectiveGateError("Objective decisions contain duplicate vacancy ids.")
        _validate_decision(decision)
        decision_by_id[vacancy_id] = decision

    if set(row_by_id) != set(decision_by_id):
        raise Phase16ObjectiveGateError("Objective decision coverage must exactly match reviewable rows.")

    qualified: list[dict[str, object]] = []
    for vacancy_id in sorted(row_by_id, key=int):
        source = row_by_id[vacancy_id]
        decision = decision_by_id[vacancy_id]
        row = dict(source)
        row.update(
            {
                "objective_gate_revision": OBJECTIVE_GATE_REVISION,
                "geo_class": decision.geo_class,
                "geography_eligibility": decision.geography_eligibility,
                "work_from_russia": decision.work_from_russia,
                "scope_eligibility": decision.scope_eligibility,
                "objective_gate_evidence": {
                    "geography": decision.geography_evidence,
                    "work_from_russia": decision.work_from_russia_evidence,
                    "scope": decision.scope_evidence,
                },
                "sourcing_state": _derive_objective_state(decision),
            }
        )
        for key, expected in {
            "eligibility": "PENDING",
            "fit": "PENDING",
            "duplicate_check": "PENDING_PIPELINE_HISTORY",
            "cv_adaptation": "PENDING",
        }.items():
            if row.get(key) != expected:
                raise Phase16ObjectiveGateError("Objective gates must not mutate later sourcing gates.")
        qualified.append(row)
    return qualified


def _validate_reviewable_row(row: dict[str, object]) -> None:
    if row.get("phase16_revision") != PHASE16_REVISION:
        raise Phase16ObjectiveGateError("Unsupported Phase16 revision.")
    if row.get("sourcing_state") != "VERIFIED_LIVE_PENDING_GATES":
        raise Phase16ObjectiveGateError("Only VERIFIED_LIVE_PENDING_GATES rows are reviewable.")
    if row.get("handoff_state") != "VERIFIED_LIVE_PENDING_GATES":
        raise Phase16ObjectiveGateError("Phase16 handoff state is inconsistent.")
    if row.get("live_status") != "ACTIVE":
        raise Phase16ObjectiveGateError("Objective gates require accepted ACTIVE evidence.")
    if row.get("external_content_trust") != "UNTRUSTED_EXTERNAL_JD":
        raise Phase16ObjectiveGateError("Reviewable JD must remain UNTRUSTED_EXTERNAL_JD.")
    full_jd = row.get("full_jd")
    if not isinstance(full_jd, str) or not full_jd.strip():
        raise Phase16ObjectiveGateError("Reviewable row must contain local full JD evidence.")
    for key, expected in _REQUIRED_PENDING.items():
        if row.get(key) != expected:
            raise Phase16ObjectiveGateError("Phase16 row already contains a downstream decision.")


def _validate_decision(decision: ObjectiveGateDecision) -> None:
    if decision.geo_class not in {"RUSSIA", "FOREIGN", "UNKNOWN"}:
        raise Phase16ObjectiveGateError("geo_class must be RUSSIA, FOREIGN or UNKNOWN.")
    if decision.geography_eligibility not in {"PASS", "FAIL", "UNKNOWN"}:
        raise Phase16ObjectiveGateError("geography_eligibility must be PASS, FAIL or UNKNOWN.")
    if decision.scope_eligibility not in {"PASS", "FAIL", "UNKNOWN"}:
        raise Phase16ObjectiveGateError("scope_eligibility must be PASS, FAIL or UNKNOWN.")
    if decision.geo_class == "RUSSIA" and decision.work_from_russia != "NOT_APPLICABLE":
        raise Phase16ObjectiveGateError("Russian vacancy must use NOT_APPLICABLE work_from_russia.")
    if decision.geo_class == "FOREIGN" and decision.work_from_russia == "NOT_APPLICABLE":
        raise Phase16ObjectiveGateError("A foreign vacancy requires explicit work_from_russia evidence.")
    if decision.geo_class == "UNKNOWN" and (
        decision.geography_eligibility != "UNKNOWN" or decision.work_from_russia != "UNKNOWN"
    ):
        raise Phase16ObjectiveGateError(
            "Unknown geography must keep geography and work_from_russia unresolved."
        )
    if not isinstance(decision.geography_evidence, str) or not decision.geography_evidence.strip():
        raise Phase16ObjectiveGateError("Objective decisions require geography evidence.")
    if not isinstance(decision.scope_evidence, str) or not decision.scope_evidence.strip():
        raise Phase16ObjectiveGateError("Objective decisions require scope evidence.")
    if decision.geo_class in {"FOREIGN", "UNKNOWN"} and not (
        isinstance(decision.work_from_russia_evidence, str)
        and decision.work_from_russia_evidence.strip()
    ):
        raise Phase16ObjectiveGateError(
            "Foreign or unresolved geography requires work_from_russia evidence."
        )


def _derive_objective_state(decision: ObjectiveGateDecision) -> str:
    if decision.geography_eligibility == "FAIL" or decision.work_from_russia == "NO":
        return "SKIP_GEO"
    if decision.geography_eligibility == "UNKNOWN" or decision.work_from_russia == "UNKNOWN":
        return "HOLD_VERIFY"
    if decision.scope_eligibility == "FAIL":
        return "SKIP_SCOPE"
    if decision.scope_eligibility == "UNKNOWN":
        return "HOLD_VERIFY"
    return "OBJECTIVE_GATES_PASS_PENDING_ELIGIBILITY"


def _require_user_local_runtime() -> None:
    if os.environ.get("GITHUB_ACTIONS", "").lower() == "true":
        raise Phase16ObjectiveGateError("Phase16 full-JD handoff must remain user-local, not CI-readable.")


def _require_digest(value: str) -> None:
    if _SHA256.fullmatch(value) is None:
        raise Phase16ObjectiveGateError("Expected Phase16 digest must be sha256.")


def _require_vacancy_id(value: object) -> str:
    if not isinstance(value, str) or _VACANCY_ID.fullmatch(value) is None:
        raise Phase16ObjectiveGateError("vacancy_id must be a canonical positive integer string.")
    return value
