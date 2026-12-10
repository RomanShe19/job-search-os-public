from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval.phase8 import load_manifest, manifest_fingerprint, select_control_only_sample
from hh_retrieval.phase10 import (
    ExactSourceKind,
    ExactVacancyStatus,
    FullJDEvidence,
    GroundTruthJudgment,
    GroundTruthLabel,
    GroundTruthOrigin,
    Phase10GroundTruthStore,
)
from hh_retrieval.phase11 import (
    DEFAULT_PHASE11_CONTRACT,
    FrozenAuditContract,
    Phase11AuditState,
    Phase11IntegrityError,
    build_audit_report,
    reconstruct_control_sample,
    write_safe_report,
)


NOW = datetime(2026, 8, 22, 19, 0, tzinfo=UTC)
MANIFEST_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")


class FakeSeenStore:
    def __init__(
        self,
        *,
        precision_ids: set[str],
        control_ids: set[str],
        missing_snapshot: tuple[str, str] | None = None,
    ) -> None:
        self.precision_ids = precision_ids
        self.control_ids = control_ids
        self.missing_snapshot = missing_snapshot

    def snapshot_scope_revision(self, *, run_id: str, query_id: str, partition_id: str) -> str | None:
        if self.missing_snapshot == (query_id, partition_id):
            return None
        return "phase9-v2"

    def seen_ids(self, *, run_id: str, query_id: str, partition_id: str) -> tuple[str, ...]:
        if query_id.startswith("p9-"):
            return tuple(sorted(self.precision_ids, key=int))
        if query_id.startswith("c9-"):
            return tuple(sorted(self.control_ids, key=int))
        raise AssertionError(query_id)


def synthetic_contract(
    *,
    precision_ids: set[str],
    control_ids: set[str],
) -> FrozenAuditContract:
    manifest = load_manifest(MANIFEST_PATH)
    selection = select_control_only_sample(
        raw_precision_ids=precision_ids,
        raw_control_ids=control_ids,
        control=manifest.control,
    )
    summary = selection.safe_summary()
    return replace(
        DEFAULT_PHASE11_CONTRACT,
        phase8_manifest_fingerprint=manifest_fingerprint(manifest),
        expected_raw_precision_count=len(precision_ids),
        expected_raw_control_count=len(control_ids),
        expected_control_only_count=selection.control_only_count,
        expected_sample_count=selection.selected_count,
        expected_sample_digest=str(summary["selected_ids_digest"]),
    )


def sample_selection(*ids: str):
    manifest = load_manifest(MANIFEST_PATH)
    return select_control_only_sample(
        raw_precision_ids=(),
        raw_control_ids=ids,
        control=manifest.control,
    )


def evidence(vacancy_id: str, *, description: str | None = None, minutes: int = 0) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title=f"TITLE-{vacancy_id}",
        company_name=f"COMPANY-{vacancy_id}",
        description=description or f"JD-{vacancy_id}",
        retrieved_at=NOW + timedelta(minutes=minutes),
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.MANUAL_EXACT_SOURCE,
    )


def record(
    store: Phase10GroundTruthStore,
    vacancy_id: str,
    *,
    label: GroundTruthLabel,
    reason_code: str,
    origin: GroundTruthOrigin = GroundTruthOrigin.CONTROL_ONLY,
    evidence_obj: FullJDEvidence | None = None,
) -> str:
    item = evidence_obj or evidence(vacancy_id)
    digest = store.store_evidence(item)
    store.record_judgment(
        GroundTruthJudgment(
            vacancy_id=vacancy_id,
            evidence_digest=digest,
            origin=origin,
            label=label,
            reason_code=reason_code,
            adjudicated_at=NOW,
        )
    )
    return digest


def test_reconstructs_only_frozen_raw_control_only_sample() -> None:
    precision = {str(value) for value in range(1, 7)}
    control = {str(value) for value in range(4, 11)}
    contract = synthetic_contract(precision_ids=precision, control_ids=control)
    manifest = load_manifest(MANIFEST_PATH)

    selection = reconstruct_control_sample(
        seen_store=FakeSeenStore(precision_ids=precision, control_ids=control),
        manifest=manifest,
        run_id=contract.phase9_run_id,
        contract=contract,
    )

    assert selection.raw_precision_count == 6
    assert selection.raw_control_count == 7
    assert selection.control_only_count == 4
    assert set(selection.selected_ids) == {"7", "8", "9", "10"}
    assert selection.safe_summary()["selected_ids_digest"] == contract.expected_sample_digest


def test_digest_mismatch_fails_closed_before_audit() -> None:
    precision = {"1", "2"}
    control = {"2", "3", "4"}
    contract = replace(
        synthetic_contract(precision_ids=precision, control_ids=control),
        expected_sample_digest="sha256:" + "0" * 64,
    )

    with pytest.raises(Phase11IntegrityError, match="sample digest"):
        reconstruct_control_sample(
            seen_store=FakeSeenStore(precision_ids=precision, control_ids=control),
            manifest=load_manifest(MANIFEST_PATH),
            run_id=contract.phase9_run_id,
            contract=contract,
        )


def test_missing_expected_phase9_snapshot_fails_closed() -> None:
    precision = {"1"}
    control = {"2"}
    contract = synthetic_contract(precision_ids=precision, control_ids=control)
    missing = (contract.precision_query_ids[0], contract.geography_ids[0])

    with pytest.raises(Phase11IntegrityError, match="snapshot"):
        reconstruct_control_sample(
            seen_store=FakeSeenStore(
                precision_ids=precision,
                control_ids=control,
                missing_snapshot=missing,
            ),
            manifest=load_manifest(MANIFEST_PATH),
            run_id=contract.phase9_run_id,
            contract=contract,
        )


def test_capability_sample_does_not_count_as_control_audit_judgment(tmp_path: Path) -> None:
    selection = sample_selection("101")
    contract = replace(
        synthetic_contract(precision_ids=set(), control_ids={"101"}),
        expected_sample_count=1,
    )
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    record(
        store,
        "101",
        label=GroundTruthLabel.UNCERTAIN,
        reason_code="phase10-capability-sample",
        origin=GroundTruthOrigin.CAPABILITY_SAMPLE,
    )

    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)

    assert report.state is Phase11AuditState.INCOMPLETE
    assert report.evidence_ready_count == 1
    assert report.control_judgment_count == 0
    assert report.missing_judgment_count == 1


def test_complete_zero_miss_audit_passes(tmp_path: Path) -> None:
    selection = sample_selection("101", "102")
    contract = synthetic_contract(precision_ids=set(), control_ids={"101", "102"})
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    record(
        store,
        "101",
        label=GroundTruthLabel.IRRELEVANT,
        reason_code="phase11-out-of-scope",
    )
    record(
        store,
        "102",
        label=GroundTruthLabel.IRRELEVANT,
        reason_code="phase11-out-of-scope",
    )

    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)

    assert report.state is Phase11AuditState.COMPLETE
    assert report.relevant_miss_count == 0
    assert report.irrelevant_count == 2
    assert report.uncertain_count == 0
    assert report.matrix_action_required is False
    assert report.blocking_reasons == ()


def test_confirmed_relevant_is_counted_as_precision_matrix_miss(tmp_path: Path) -> None:
    selection = sample_selection("101", "102", "103")
    contract = synthetic_contract(precision_ids=set(), control_ids={"101", "102", "103"})
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    record(
        store,
        "101",
        label=GroundTruthLabel.RELEVANT,
        reason_code="phase11-project",
    )
    record(
        store,
        "102",
        label=GroundTruthLabel.RELEVANT,
        reason_code="phase11-implementation",
    )
    record(
        store,
        "103",
        label=GroundTruthLabel.IRRELEVANT,
        reason_code="phase11-out-of-scope",
    )

    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)

    assert report.state is Phase11AuditState.COMPLETE
    assert report.relevant_miss_count == 2
    assert report.project_miss_count == 1
    assert report.implementation_miss_count == 1
    assert report.delivery_miss_count == 0
    assert report.matrix_action_required is True
    assert report.relevant_miss_digest.startswith("sha256:")


def test_uncertain_blocks_control_audit_complete(tmp_path: Path) -> None:
    selection = sample_selection("101")
    contract = synthetic_contract(precision_ids=set(), control_ids={"101"})
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    record(
        store,
        "101",
        label=GroundTruthLabel.UNCERTAIN,
        reason_code="phase11-uncertain",
    )

    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)

    assert report.state is Phase11AuditState.INCOMPLETE
    assert report.uncertain_count == 1
    assert "UNCERTAIN_JUDGMENTS" in report.blocking_reasons


def test_missing_evidence_and_judgment_block_completion(tmp_path: Path) -> None:
    selection = sample_selection("101", "102")
    contract = synthetic_contract(precision_ids=set(), control_ids={"101", "102"})
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    store.store_evidence(evidence("101"))

    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)

    assert report.state is Phase11AuditState.INCOMPLETE
    assert report.evidence_ready_count == 1
    assert report.missing_evidence_count == 1
    assert report.missing_judgment_count == 2


def test_multiple_control_only_judgments_block_completion(tmp_path: Path) -> None:
    selection = sample_selection("101")
    contract = synthetic_contract(precision_ids=set(), control_ids={"101"})
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    first = evidence("101", description="first", minutes=0)
    second = evidence("101", description="second", minutes=1)
    record(
        store,
        "101",
        label=GroundTruthLabel.RELEVANT,
        reason_code="phase11-project",
        evidence_obj=first,
    )
    record(
        store,
        "101",
        label=GroundTruthLabel.RELEVANT,
        reason_code="phase11-project",
        evidence_obj=second,
    )

    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)

    assert report.state is Phase11AuditState.INCOMPLETE
    assert report.ambiguous_judgment_count == 1
    assert "AMBIGUOUS_CONTROL_JUDGMENTS" in report.blocking_reasons


def test_safe_report_contains_no_raw_vacancy_or_jd_material(tmp_path: Path) -> None:
    vacancy_id = "987654321"
    selection = sample_selection(vacancy_id)
    contract = synthetic_contract(precision_ids=set(), control_ids={vacancy_id})
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    item = FullJDEvidence(
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title="VERY-SECRET-TITLE",
        company_name="VERY-SECRET-COMPANY",
        description="VERY-SECRET-JD-BODY",
        retrieved_at=NOW,
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.MANUAL_EXACT_SOURCE,
    )
    record(
        store,
        vacancy_id,
        label=GroundTruthLabel.RELEVANT,
        reason_code="phase11-delivery",
        evidence_obj=item,
    )

    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)
    serialized = json.dumps(report.as_dict(), sort_keys=True)

    assert vacancy_id not in serialized
    assert "hh.ru/vacancy" not in serialized
    assert "VERY-SECRET-TITLE" not in serialized
    assert "VERY-SECRET-COMPANY" not in serialized
    assert "VERY-SECRET-JD-BODY" not in serialized


def test_safe_report_refuses_overwrite(tmp_path: Path) -> None:
    selection = sample_selection("101")
    contract = synthetic_contract(precision_ids=set(), control_ids={"101"})
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    record(
        store,
        "101",
        label=GroundTruthLabel.IRRELEVANT,
        reason_code="phase11-out-of-scope",
    )
    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)
    output = tmp_path / "safe.json"

    write_safe_report(output, report)
    with pytest.raises(Exception, match="overwrite"):
        write_safe_report(output, report)
