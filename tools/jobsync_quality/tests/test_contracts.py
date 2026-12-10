from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobsync_quality.contracts import (
    QualityContractError,
    derive_corporate_targets,
    evaluate_gold_case,
    extract_master_resume_content_hash,
    git_blob_sha1_bytes,
    suite_blob_sha256,
    validate_fixture_egress,
    validate_gold_suite,
    validate_owner_pins,
    validate_quality_manifest,
)

QUALITY_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]


def test_gold_suite_covers_locked_regressions() -> None:
    suite = json.loads((QUALITY_ROOT / "fixtures/gold_cases.json").read_text(encoding="utf-8"))
    validate_gold_suite(suite)
    assert len(suite["cases"]) >= 9
    assert len(suite_blob_sha256(QUALITY_ROOT / "fixtures/gold_cases.json")) == 64


def test_gold_suite_hash_is_crlf_invariant(tmp_path: Path) -> None:
    source = (QUALITY_ROOT / "fixtures/gold_cases.json").read_bytes().replace(b"\r\n", b"\n")
    lf_path = tmp_path / "lf.json"
    crlf_path = tmp_path / "crlf.json"
    lf_path.write_bytes(source)
    crlf_path.write_bytes(source.replace(b"\n", b"\r\n"))
    assert suite_blob_sha256(lf_path) == suite_blob_sha256(crlf_path)


def test_current_repo_quality_manifest_is_live() -> None:
    manifest = json.loads(
        (QUALITY_ROOT / "fixtures/owner_manifest.json").read_text(encoding="utf-8")
    )
    validate_quality_manifest(
        REPO_ROOT,
        manifest,
        QUALITY_ROOT / "fixtures/gold_cases.json",
    )


def test_current_source_registry_derives_exact_corporate_universe() -> None:
    registry = (REPO_ROOT / "research/SOURCE_REGISTRY.md").read_text(encoding="utf-8")
    targets = derive_corporate_targets(registry)
    assert len(targets) == 22
    assert {target.tier for target in targets} == {"Tier 1", "Tier 1B"}


def test_master_resume_authority_is_bound_to_canonical_registry() -> None:
    manifest = json.loads(
        (QUALITY_ROOT / "fixtures/owner_manifest.json").read_text(encoding="utf-8")
    )
    registry = (REPO_ROOT / "research/CANDIDATE_EVIDENCE_REGISTRY.md").read_text(
        encoding="utf-8"
    )
    assert extract_master_resume_content_hash(registry) == manifest["master_resume_authority"][
        "content_hash"
    ]


def test_external_grader_fails_closed_for_user_local_reference() -> None:
    with pytest.raises(QualityContractError, match="SANITIZED_PUBLIC"):
        validate_fixture_egress("USER_LOCAL_REFERENCE", external_grader=True)


def test_unknown_fixture_class_fails_closed() -> None:
    with pytest.raises(QualityContractError, match="unknown fixture class"):
        validate_fixture_egress("RAW_PRIVATE", external_grader=False)


def test_git_blob_hash_matches_git_object_contract() -> None:
    # Published Git object example: empty blob.
    assert git_blob_sha1_bytes(b"") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"


def test_search_target_is_derived_and_requires_exact_22() -> None:
    tier1 = "\n".join(f"- T1-{i};" for i in range(8))
    tier1b = "\n".join(f"- T1B-{i};" for i in range(14))
    registry = f"""## 3. Corporate Career Sites
### Tier 1 — mandatory
{tier1}
### Tier 1B — mandatory
{tier1b}
### Tier 2
- ignored;
## 4. Telegram
"""
    targets = derive_corporate_targets(registry)
    assert len(targets) == 22
    assert {target.tier for target in targets} == {"Tier 1", "Tier 1B"}


def test_search_target_registry_drift_fails_closed() -> None:
    registry = """## 3. Corporate Career Sites
### Tier 1 — mandatory
- only-one;
### Tier 1B — mandatory
- only-two;
### Tier 2
## 4. Telegram
"""
    with pytest.raises(QualityContractError, match="expected 22"):
        derive_corporate_targets(registry)


def test_each_gold_case_executes_expected_deterministic_gate() -> None:
    suite = json.loads((QUALITY_ROOT / "fixtures/gold_cases.json").read_text(encoding="utf-8"))
    for case in suite["cases"]:
        assert evaluate_gold_case(case) == case["expected_outcome"]


def test_owner_pin_drift_is_stale_gold(tmp_path: Path) -> None:
    owner = tmp_path / "owner.md"
    owner.write_text("locked\n", encoding="utf-8")
    expected = git_blob_sha1_bytes(owner.read_bytes())
    validate_owner_pins(tmp_path, {"owner_blobs": {"owner.md": expected}})
    owner.write_text("drifted\n", encoding="utf-8")
    with pytest.raises(QualityContractError, match="STALE_GOLD"):
        validate_owner_pins(tmp_path, {"owner_blobs": {"owner.md": expected}})
