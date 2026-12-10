from pathlib import Path

import pytest

from resume_adaptation.errors import SourceSnapshotError
from resume_adaptation.master_contract import load_master_source_contract

_HEADER = (
    "| signal_id | domain | safe_claim | canonical_owner | provenance | allowed_use | forbidden_inference |\n"
    "|---|---|---|---|---|---|---|\n"
)
_DEFAULT_CONTENT_HASH = "sha256:" + "a" * 64
_CURRENT_V2_CONTENT_HASH = (
    "sha256:642547badc468d724b436c17828ee59f5f0802809c4cb9c77796ae8fa434b05d"
)
_LEGACY_V1_CONTENT_HASH = (
    "sha256:10be1b03afec7f166597d52ea10a00f5fc66b5d84319c00f022b2978ef84fa58"
)


def _repo(tmp_path: Path, rows: str) -> Path:
    root = tmp_path / "repo"
    research = root / "research"
    research.mkdir(parents=True)
    (research / "CANDIDATE_EVIDENCE_REGISTRY.md").write_text(
        "# Candidate Evidence Registry\n\n" + _HEADER + rows,
        encoding="utf-8",
    )
    return root


def _master_row(
    document_id: str = "doc-1",
    revision_id: str = "rev-1",
    content_hash: str = _DEFAULT_CONTENT_HASH,
) -> str:
    return (
        "| SIG-MASTER | delivery | Verified delivery experience | Master resume | "
        f"Google Doc `Master CV`, document id `{document_id}`, revision `{revision_id}`, "
        f"content hash `{content_hash}`, read 10.09.2026 | "
        "resume adaptation | no inference |\n"
    )


def test_master_contract_reads_only_master_resume_provenance_pointer(tmp_path: Path) -> None:
    supplemental = (
        "| SIG-SUPPLEMENTAL | ecommerce | Seller experience | Supplemental accepted user fact | "
        "Explicit user fact; Google Doc `Other`, document id `wrong-doc`, revision `wrong-rev`, read 10.09.2026 | "
        "domain check | no employment inference |\n"
    )
    contract = load_master_source_contract(_repo(tmp_path, _master_row() + supplemental))
    assert contract.document_id == "doc-1"
    assert contract.revision_id == "rev-1"
    assert contract.content_hash == _DEFAULT_CONTENT_HASH
    assert contract.registry_path == "research/CANDIDATE_EVIDENCE_REGISTRY.md"
    assert contract.registry_digest.startswith("sha256:")


def test_current_registry_uses_exact_structure_v2_not_legacy_v1() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    contract = load_master_source_contract(repo_root)

    assert contract.content_hash == _CURRENT_V2_CONTENT_HASH
    assert contract.content_hash != _LEGACY_V1_CONTENT_HASH


def test_conflicting_master_provenance_pointers_fail_closed(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        _master_row("doc-1", "rev-1", "sha256:" + "a" * 64)
        + _master_row("doc-2", "rev-2", "sha256:" + "b" * 64),
    )
    with pytest.raises(SourceSnapshotError, match="pointers conflict"):
        load_master_source_contract(root)


def test_same_document_revision_with_conflicting_content_hash_fails_closed(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        _master_row("doc-1", "rev-1", "sha256:" + "a" * 64)
        + _master_row("doc-1", "rev-1", "sha256:" + "b" * 64),
    )
    with pytest.raises(SourceSnapshotError, match="pointers conflict"):
        load_master_source_contract(root)


def test_missing_master_provenance_pointer_fails_closed(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        "| SIG-SUPPLEMENTAL | ecommerce | Seller experience | Supplemental accepted user fact | Explicit user fact | domain check | no inference |\n",
    )
    with pytest.raises(SourceSnapshotError, match="pointer is absent"):
        load_master_source_contract(root)


def test_malformed_master_provenance_pointer_fails_closed(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        "| SIG-MASTER | delivery | claim | Master resume | Google Doc `Master CV` without revision | use | no inference |\n",
    )
    with pytest.raises(SourceSnapshotError, match="pointer is malformed"):
        load_master_source_contract(root)


def test_master_pointer_without_content_hash_fails_closed(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        "| SIG-MASTER | delivery | claim | Master resume | "
        "Google Doc `Master CV`, document id `doc-1`, revision `rev-1`, read 10.09.2026 | "
        "use | no inference |\n",
    )
    with pytest.raises(SourceSnapshotError, match="pointer is malformed"):
        load_master_source_contract(root)
