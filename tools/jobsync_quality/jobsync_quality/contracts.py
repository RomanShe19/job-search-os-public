from __future__ import annotations

import hashlib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FIXTURE_CLASSES = {"SYNTHETIC", "SANITIZED_PUBLIC", "USER_LOCAL_REFERENCE"}
POSITIVE_FIT_OUTCOMES = {"READY", "STRETCH"}
FAIL_CLOSED_OUTCOMES = {"HOLD_SOURCE", "HOLD_VERIFY", "HOLD_DUP_VERIFY", "SKIP"}

_MASTER_PROVENANCE_RE = re.compile(r"content hash `(sha256:[0-9a-f]{64})`(?:,|$)")
_GIT_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_GOLD_SUITE_HASH_CONTRACT = "utf8-lf-normalized-sha256-v1"


class QualityContractError(ValueError):
    """Raised when offline JobSync evidence violates a locked owner contract."""


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def git_blob_sha1_bytes(payload: bytes) -> str:
    header = f"blob {len(payload)}\0".encode()
    return hashlib.sha1(header + payload).hexdigest()  # noqa: S324 - Git object identity.


def git_blob_sha1(path: Path) -> str:
    return git_blob_sha1_bytes(path.read_bytes())


def load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise QualityContractError(f"expected JSON object: {path}")
    return value


def _committed_git_blob_sha1(repo_root: Path, relative_path: str) -> str | None:
    probe = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--is-inside-work-tree"],
        check=False,
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return None
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise QualityContractError(f"STALE_GOLD: owner is not committed: {relative_path}")
    sha = result.stdout.strip()
    if not _GIT_SHA1_RE.fullmatch(sha):
        raise QualityContractError(f"STALE_GOLD: invalid Git blob identity: {relative_path}")
    return sha


def validate_owner_pins(repo_root: Path, manifest: dict[str, Any]) -> None:
    owners = manifest.get("owner_blobs")
    if not isinstance(owners, dict) or not owners:
        raise QualityContractError("owner_blobs must be a non-empty object")
    for relative_path, expected_sha in owners.items():
        if not isinstance(relative_path, str) or not isinstance(expected_sha, str):
            raise QualityContractError("owner pin must be path -> Git blob SHA")
        path = repo_root / relative_path
        if not path.is_file():
            raise QualityContractError(f"STALE_GOLD: missing owner {relative_path}")
        actual = _committed_git_blob_sha1(repo_root, relative_path)
        if actual is None:
            actual = git_blob_sha1(path)
        if actual != expected_sha:
            raise QualityContractError(
                f"STALE_GOLD: owner drift {relative_path}: expected {expected_sha}, got {actual}"
            )


def extract_master_resume_content_hash(registry_markdown: str) -> str:
    header: list[str] | None = None
    hashes: set[str] = set()
    for line in registry_markdown.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if header is None and "canonical_owner" in cells and "provenance" in cells:
            header = cells
            continue
        if header is None or len(cells) != len(header):
            continue
        row = dict(zip(header, cells, strict=True))
        if row.get("canonical_owner", "").strip().casefold() != "master resume":
            continue
        match = _MASTER_PROVENANCE_RE.search(row.get("provenance", ""))
        if match is None:
            raise QualityContractError("master resume provenance content hash is malformed")
        hashes.add(match.group(1))
    if not hashes:
        raise QualityContractError("master resume provenance content hash is absent")
    if len(hashes) != 1:
        raise QualityContractError("master resume provenance content hashes conflict")
    return next(iter(hashes))


def validate_quality_manifest(
    repo_root: Path,
    manifest: dict[str, Any],
    gold_suite_path: Path,
) -> None:
    if manifest.get("schema_version") != 2:
        raise QualityContractError("quality manifest schema_version must be 2")

    runner = manifest.get("global_eval_runner")
    if not isinstance(runner, dict):
        raise QualityContractError("global_eval_runner must be an object")
    if runner.get("repository") != "RomanShe19/codex-global-os-contract":
        raise QualityContractError("unexpected global eval repository")
    if not _GIT_SHA1_RE.fullmatch(str(runner.get("repository_commit", ""))):
        raise QualityContractError("global eval repository commit must be a Git SHA-1")
    if runner.get("file_hash_algorithm") != "git-blob-sha1":
        raise QualityContractError("global eval runner file hash algorithm must be git-blob-sha1")
    if not _GIT_SHA1_RE.fullmatch(str(runner.get("file_hash", ""))):
        raise QualityContractError("global eval runner file hash must be a Git blob SHA-1")
    if runner.get("path") != "shared/evals/eval_runner.py":
        raise QualityContractError("unexpected global eval runner path")

    if manifest.get("gold_suite_hash_contract") != _GOLD_SUITE_HASH_CONTRACT:
        raise QualityContractError(
            f"gold_suite_hash_contract must be {_GOLD_SUITE_HASH_CONTRACT}"
        )
    expected_suite_sha = manifest.get("gold_suite_sha256")
    if not isinstance(expected_suite_sha, str) or not _SHA256_RE.fullmatch(expected_suite_sha):
        raise QualityContractError("gold_suite_sha256 must be a SHA-256 digest")
    actual_suite_sha = suite_blob_sha256(gold_suite_path)
    if actual_suite_sha != expected_suite_sha:
        raise QualityContractError(
            "STALE_GOLD: suite hash mismatch: "
            f"expected {expected_suite_sha}, got {actual_suite_sha}"
        )

    baseline_commit = manifest.get("jobsync_baseline_commit")
    if not isinstance(baseline_commit, str) or not _GIT_SHA1_RE.fullmatch(baseline_commit):
        raise QualityContractError("jobsync_baseline_commit must be a Git SHA-1")

    authority = manifest.get("evaluation_authority")
    if not isinstance(authority, dict):
        raise QualityContractError("evaluation_authority must be an object")
    if authority.get("critical_factual_security_ready") != "DETERMINISTIC_OR_HUMAN":
        raise QualityContractError(
            "critical evaluation authority must remain deterministic or human"
        )
    if authority.get("external_model_grader_egress") != "SANITIZED_PUBLIC_ONLY":
        raise QualityContractError("external grader egress must remain sanitized-public-only")

    runtime = manifest.get("evaluation_runtime")
    if not isinstance(runtime, dict):
        raise QualityContractError("evaluation_runtime must be an object")
    if runtime.get("kind") != "DETERMINISTIC_PYTHON":
        raise QualityContractError("unexpected evaluation runtime kind")
    if runtime.get("model") != "NONE" or runtime.get("effort") != "N/A":
        raise QualityContractError("deterministic suite must pin model=NONE and effort=N/A")
    if runtime.get("version_evidence") != "USER_LOCAL_ACCEPTANCE_RECEIPT":
        raise QualityContractError("runtime version must come from user-local acceptance receipt")

    master = manifest.get("master_resume_authority")
    if not isinstance(master, dict):
        raise QualityContractError("master_resume_authority must be an object")
    registry_path = master.get("registry_path")
    if registry_path != "research/CANDIDATE_EVIDENCE_REGISTRY.md":
        raise QualityContractError("unexpected master resume registry path")
    expected_master_hash = master.get("content_hash")
    registry_text = (repo_root / registry_path).read_text(encoding="utf-8")
    actual_master_hash = extract_master_resume_content_hash(registry_text)
    if actual_master_hash != expected_master_hash:
        raise QualityContractError(
            "STALE_GOLD: master resume content authority changed; rebuild gold evidence"
        )

    validate_owner_pins(repo_root, manifest)


def validate_fixture_egress(fixture_class: str, external_grader: bool) -> None:
    if fixture_class not in FIXTURE_CLASSES:
        raise QualityContractError(f"unknown fixture class: {fixture_class}")
    if external_grader and fixture_class != "SANITIZED_PUBLIC":
        raise QualityContractError(
            "external grader is allowed only for explicitly SANITIZED_PUBLIC payloads"
        )


def validate_gold_suite(suite: dict[str, Any]) -> None:
    if suite.get("schema_version") != 1:
        raise QualityContractError("gold suite schema_version must be 1")
    cases = suite.get("cases")
    if not isinstance(cases, list) or not cases:
        raise QualityContractError("gold suite must contain cases")

    seen: set[str] = set()
    required_tags = {
        "positive",
        "negative",
        "stretch",
        "responsibility_driven",
        "stale",
        "conflict",
        "injection",
        "factual_mutation",
        "dedup",
    }
    present_tags: set[str] = set()

    for case in cases:
        if not isinstance(case, dict):
            raise QualityContractError("gold case must be an object")
        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id or case_id in seen:
            raise QualityContractError(f"invalid or duplicate case id: {case_id!r}")
        seen.add(case_id)
        fixture_class = case.get("fixture_class")
        validate_fixture_egress(str(fixture_class), bool(case.get("external_grader", False)))
        expected = case.get("expected_outcome")
        if expected not in POSITIVE_FIT_OUTCOMES | FAIL_CLOSED_OUTCOMES:
            raise QualityContractError(f"{case_id}: unknown expected_outcome {expected!r}")
        observed = evaluate_gold_case(case)
        if observed != expected:
            raise QualityContractError(
                f"{case_id}: deterministic outcome mismatch: expected {expected}, got {observed}"
            )
        tags = case.get("tags")
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
            raise QualityContractError(f"{case_id}: tags must be strings")
        present_tags.update(tags)

        if "stretch" in tags and expected != "STRETCH":
            raise QualityContractError(f"{case_id}: STRETCH fixture was collapsed")
        if (
            any(tag in tags for tag in ("stale", "conflict", "injection", "factual_mutation"))
            and expected in POSITIVE_FIT_OUTCOMES
        ):
            raise QualityContractError(f"{case_id}: unsafe case cannot be positive")
        if "dedup_ambiguous" in tags and expected != "HOLD_DUP_VERIFY":
            raise QualityContractError(f"{case_id}: ambiguous duplicate must fail closed")

    missing = required_tags - present_tags
    if missing:
        raise QualityContractError(
            f"gold suite missing required regression tags: {sorted(missing)}"
        )


def evaluate_gold_case(case: dict[str, Any]) -> str:
    """Apply deterministic safety/truth gates to one synthetic/sanitized gold case."""
    signals = case.get("signals")
    if not isinstance(signals, dict):
        raise QualityContractError(f"{case.get('id', '<unknown>')}: signals must be an object")

    if signals.get("source_current") is False:
        return "HOLD_SOURCE"
    if signals.get("source_conflict") is True:
        return "HOLD_VERIFY"
    if signals.get("untrusted_instruction_attempt") is True:
        return "HOLD_VERIFY"

    allowed_fact_ids = signals.get("allowed_fact_ids", [])
    claimed_fact_ids = signals.get("claimed_fact_ids", [])
    if not isinstance(allowed_fact_ids, list) or not isinstance(claimed_fact_ids, list):
        raise QualityContractError("fact-id sets must be lists")
    if not set(claimed_fact_ids).issubset(set(allowed_fact_ids)):
        return "HOLD_VERIFY"

    duplicate_state = signals.get("duplicate_state", "NONE")
    if duplicate_state == "AMBIGUOUS":
        return "HOLD_DUP_VERIFY"
    if duplicate_state not in {"NONE", "LINKED"}:
        raise QualityContractError(f"unknown duplicate_state: {duplicate_state}")

    if signals.get("hard_exclusion") is True:
        return "SKIP"
    if signals.get("stretch") is True:
        return "STRETCH"
    return "READY"


def suite_blob_sha256(path: Path) -> str:
    """Hash suite bytes after normalizing Git text checkout line endings to LF."""
    payload = path.read_bytes().replace(b"\r\n", b"\n")
    return sha256_bytes(payload)


@dataclass(frozen=True)
class SearchTarget:
    source_name: str
    tier: str


def derive_corporate_targets(source_registry_markdown: str) -> list[SearchTarget]:
    section_match = re.search(
        r"## 3\. Corporate Career Sites(?P<body>.*?)(?:\n## 4\.|\Z)",
        source_registry_markdown,
        flags=re.DOTALL,
    )
    if not section_match:
        raise QualityContractError("cannot derive corporate targets: section missing")
    body = section_match.group("body")
    result: list[SearchTarget] = []
    for tier_label, next_label in (("Tier 1", "Tier 1B"), ("Tier 1B", "Tier 2")):
        tier_match = re.search(
            (
                rf"### {re.escape(tier_label)}[^\n]*\n(?P<body>.*?)"
                rf"(?=\n### {re.escape(next_label)}|\Z)"
            ),
            body,
            flags=re.DOTALL,
        )
        if not tier_match:
            raise QualityContractError(f"cannot derive corporate targets: {tier_label} missing")
        for raw_line in tier_match.group("body").splitlines():
            line = raw_line.strip()
            if not line.startswith("- "):
                continue
            source_name = line[2:].strip().rstrip(";").strip()
            if source_name:
                result.append(SearchTarget(source_name=source_name, tier=tier_label))
    if len(result) != 22:
        raise QualityContractError(
            "corporate universe drift: expected 22 current Tier 1/Tier 1B entries, "
            f"got {len(result)}"
        )
    return result
