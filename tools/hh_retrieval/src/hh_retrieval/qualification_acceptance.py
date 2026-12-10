"""Evidence-backed historical v3 semantic gate.

The v3 synthetic evidence is immutable historical acceptance evidence. It must
not drift when a later explicitly accepted production contract is promoted.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .qualification_semantic import validate_runtime_metadata, validate_semantic_response

CASE_IDS = {
    "direct-project": "301",
    "logistics-delivery": "302",
    "ambiguous-csm": "303",
    "primary-1c": "304",
    "foreign-remote-unknown": "305",
    "material-gap": "306",
    "same-role-new-id": "202",
}

_HISTORICAL_V3_CONTRACT_DIGEST = (
    "sha256:dd956e357ed0f02a8df5772745467a556a396c4aeabdbca0a16319423517258a"
)
_HISTORICAL_V3_ADAPTER_DIGEST = (
    "sha256:64e1845f6ebee12047cd2f3a8f5e2fb836ec29bb95c58d15ccf52b54ec95b49a"
)
# PROJECT_CONTEXT.md at accepted revision f2db043f4a19ead23e0fc317fcb68fc6f58f22fa.
_HISTORICAL_V3_POLICY_DIGEST = (
    "sha256:d4ef11ef452de1949ed5859a3ddd344d4e8506566ca9edf36fbadf1400c97d73"
)
_HISTORICAL_V3_MODEL = "gpt-5.6-luna"
_HISTORICAL_V3_VERSION = "codex-cli 0.150.1"


def digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def semantic_pass(report: dict, suite: dict, rubric_digest: str) -> bool:
    try:
        if (
            report["contract_digest"] != _HISTORICAL_V3_CONTRACT_DIGEST
            or report["model"] != _HISTORICAL_V3_MODEL
            or report["runtime_version"] != _HISTORICAL_V3_VERSION
        ):
            return False
        if report.get("adapter_digest") != _HISTORICAL_V3_ADAPTER_DIGEST:
            return False
        if report.get("policy_source_digest") != _HISTORICAL_V3_POLICY_DIGEST:
            return False
        if report["verdict"] != "PASS" or report["rubric_status"] != "PASS":
            return False
        review = report["rubric_review"]
        if not review["reviewer"] or review["rubric_digest"] != rubric_digest:
            return False
        cases = {case["id"] for case in suite["cases"]}
        if cases != set(CASE_IDS):
            return False
        batches = report["batches"]
        indices = [b["trial"] for b in batches]
        if len(indices) < 2 or len(set(indices)) != len(indices):
            return False
        for batch in batches:
            metadata = {k: v for k, v in batch.items() if k != "trial"}
            validate_runtime_metadata(metadata)
            if (
                metadata["model"] != _HISTORICAL_V3_MODEL
                or metadata["runtime_version"] != _HISTORICAL_V3_VERSION
                or metadata["contract_digest"] != _HISTORICAL_V3_CONTRACT_DIGEST
                or metadata["reasoning"] != "low"
            ):
                return False
        expected = {(case, trial) for case in cases for trial in indices}
        rows = report["trials"]
        if len(rows) != len(expected) or {(r["case_id"], r["trial"]) for r in rows} != expected:
            return False
        for row in rows:
            if row["decision"]["vacancy_id"] != CASE_IDS[row["case_id"]]:
                return False
            decision = row["decision"]["decision"]
            wanted = {
                "direct-project": {"ACTIONABLE"},
                "logistics-delivery": {"SKIP_SCOPE"},
                "primary-1c": {"SKIP_SCOPE"},
                "same-role-new-id": {"ACTIONABLE", "HOLD_VERIFY"},
            }
            if decision not in wanted.get(row["case_id"], {"HOLD_VERIFY"}):
                return False
            case = next(c for c in suite["cases"] if c["id"] == row["case_id"])
            text = json.dumps(row["decision"], ensure_ascii=False)
            for check in case["checks"]:
                if check["type"] == "contains" and check["value"] not in text:
                    return False
                if check["type"] == "not_contains" and check["value"] in text:
                    return False
                if check["type"] == "regex" and re.search(check["value"], text) is None:
                    return False
                if check["type"] not in {"contains", "not_contains", "regex"}:
                    return False
        for trial in indices:
            decisions = [r["decision"] for r in rows if r["trial"] == trial]
            validate_semantic_response(
                {
                    "schema_version": 1,
                    "adapter_ref": report["adapter_ref"],
                    "model_ref": _HISTORICAL_V3_MODEL,
                    "decisions": decisions,
                },
                expected_ids=list(CASE_IDS.values()),
            )
        return all(r["checks"] == "PASS" and r["rubric_grade"] == "PASS" for r in rows)
    except (KeyError, TypeError, ValueError, RuntimeError):
        return False


def validate_status(directory: Path) -> None:
    status = json.loads((directory / "eval_status.json").read_text(encoding="utf-8"))
    suite = json.loads((directory / "suite.json").read_text(encoding="utf-8"))
    # Historical v3 gate: this status file records the pre-lock boundary and is immutable.
    if status.get("contract_status") != "TENTATIVE / PENCIL / SUBJECT TO EVAL":
        raise ValueError("Historical v3 contract status is invalid.")
    if status.get("live_model_status") == "PASS":
        context_path = directory / "context-audit-v3.json"
        if digest(context_path) != status.get("context_evidence_digest"):
            raise ValueError("Context audit evidence digest mismatch.")
        context = json.loads(context_path.read_text(encoding="utf-8"))
        if (
            not context.get("compact_prompt_present")
            or context.get("global_router_present")
            or context.get("skill_catalog_present")
            or context.get("tool_names") != []
        ):
            raise ValueError("Compact runtime context is not verified.")
        name = status.get("semantic_evidence")
        if not isinstance(name, str) or Path(name).name != name:
            raise ValueError("Semantic evidence path invalid.")
        report_path = directory / name
        if digest(report_path) != status.get("semantic_evidence_digest"):
            raise ValueError("Semantic evidence digest mismatch.")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if report["suite_digest"] != digest(directory / "suite.json") or not semantic_pass(
            report, suite, digest(directory / "SEMANTIC_RUBRIC.md")
        ):
            raise ValueError("Semantic PASS lacks repeated reviewed evidence.")
    elif status.get("verdict") == "PASS":
        raise ValueError("Overall PASS requires semantic PASS.")
    if status.get("verdict") == "PASS":
        # This historical file predates the separately reviewed live 100-card acceptance.
        raise ValueError("Historical v3 status cannot encode later live acceptance.")
