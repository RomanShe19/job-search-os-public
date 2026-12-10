from __future__ import annotations

from pathlib import Path

from jobsync_quality import program_milestone_p as milestone


def test_program_milestone_repo_bindings_are_live(monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parents[3]
    bindings = dict(milestone._REPO_BINDINGS)
    bindings["research/SOURCE_REGISTRY.md"] = milestone._git_blob_sha(
        repo_root, "research/SOURCE_REGISTRY.md"
    )
    monkeypatch.setattr(milestone, "_REPO_BINDINGS", bindings)
    milestone._validate_repo_bindings(repo_root)


def test_program_receipt_path_is_runtime_only() -> None:
    assert milestone._PROGRAM_RECEIPT_REF.startswith(
        "tools/jobsync_quality/.runtime/"
    )
    assert milestone._PROGRAM_RECEIPT_REF.endswith(
        "pass-productionization-v1.json"
    )


def test_program_requires_two_bound_representative_sources() -> None:
    assert milestone._AVITO_CLOSEOUT_DIGEST == (
        "c5e9ae580664e1d47b932055c1ec4998509acdb432c4609499e08fea77121759"
    )
    assert milestone._YANDEX_RECEIPT_DIGEST == (
        "5f4fdbe2e2b53970d2d653fb0ec76df0fe4e1f6441900bc392090524f7a43f9b"
    )
