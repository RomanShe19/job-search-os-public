from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from hh_retrieval.phase8 import load_manifest, manifest_fingerprint, select_control_only_sample
from hh_retrieval.phase11 import (
    DEFAULT_PHASE11_CONTRACT,
    Phase11IntegrityError,
    reconstruct_control_sample,
)


MANIFEST_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")


class FakeSeenStore:
    def __init__(self, *, snapshot_scope_revision: str) -> None:
        self.snapshot_scope_revision_value = snapshot_scope_revision
        self.precision_ids = {"1", "2", "3"}
        self.control_ids = {"3", "4", "5"}

    def snapshot_scope_revision(
        self, *, run_id: str, query_id: str, partition_id: str
    ) -> str | None:
        return self.snapshot_scope_revision_value

    def seen_ids(
        self, *, run_id: str, query_id: str, partition_id: str
    ) -> tuple[str, ...]:
        if query_id.startswith("p9-"):
            return tuple(sorted(self.precision_ids, key=int))
        if query_id.startswith("c9-"):
            return tuple(sorted(self.control_ids, key=int))
        raise AssertionError(query_id)


def synthetic_contract():
    manifest = load_manifest(MANIFEST_PATH)
    precision_ids = {"1", "2", "3"}
    control_ids = {"3", "4", "5"}
    selection = select_control_only_sample(
        raw_precision_ids=precision_ids,
        raw_control_ids=control_ids,
        control=manifest.control,
    )
    return replace(
        DEFAULT_PHASE11_CONTRACT,
        phase8_manifest_fingerprint=manifest_fingerprint(manifest),
        expected_raw_precision_count=len(precision_ids),
        expected_raw_control_count=len(control_ids),
        expected_control_only_count=selection.control_only_count,
        expected_sample_count=selection.selected_count,
        expected_sample_digest=str(selection.safe_summary()["selected_ids_digest"]),
    )


def test_phase11_accepts_phase9_v2_snapshot_scope_revision() -> None:
    contract = synthetic_contract()

    selection = reconstruct_control_sample(
        seen_store=FakeSeenStore(snapshot_scope_revision="phase9-v2"),
        manifest=load_manifest(MANIFEST_PATH),
        run_id=contract.phase9_run_id,
        contract=contract,
    )

    assert selection.raw_precision_count == 3
    assert selection.raw_control_count == 3
    assert selection.control_only_count == 2


def test_phase11_rejects_phase8_revision_in_phase9_snapshot_scope_field() -> None:
    contract = synthetic_contract()

    with pytest.raises(Phase11IntegrityError, match="snapshot scope revision"):
        reconstruct_control_sample(
            seen_store=FakeSeenStore(snapshot_scope_revision="phase8-v1"),
            manifest=load_manifest(MANIFEST_PATH),
            run_id=contract.phase9_run_id,
            contract=contract,
        )
