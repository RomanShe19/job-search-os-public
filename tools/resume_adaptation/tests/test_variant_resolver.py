from dataclasses import replace

from resume_adaptation.models import (
    AdaptationOperation,
    ApplicationChannel,
    MasterSnapshot,
    OperationType,
    OpportunityInput,
)
from resume_adaptation.planner import build_spec
from resume_adaptation.variant_resolver import plan_signature


def _master(revision: str = "rev-1") -> MasterSnapshot:
    return MasterSnapshot("doc-1", revision, "sha256:master", {})


def _opportunity() -> OpportunityInput:
    return OpportunityInput(
        opportunity_id="OPP-0042",
        vacancy_source_url="https://hh.ru/vacancy/42",
        vacancy_fingerprint="sha256:vacancy",
        vacancy_evidence_checked_at="2026-09-10T09:00:00+03:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="Лёгкая",
    )


def test_plan_signature_is_channel_independent() -> None:
    hh = _opportunity()
    direct = replace(
        hh,
        vacancy_source_url="https://employer.example/jobs/42",
        application_channel=ApplicationChannel.DIRECT_EMPLOYER,
    )
    assert plan_signature(build_spec(hh, _master())) == plan_signature(
        build_spec(direct, _master())
    )


def test_plan_signature_preserves_fact_order() -> None:
    first = AdaptationOperation(
        op_id="OP-1",
        type=OperationType.REORDER,
        section_id="EXPERIENCE",
        fact_refs=("FACT-A", "FACT-B"),
        vacancy_requirement_refs=("REQ-1",),
    )
    second = replace(first, fact_refs=("FACT-B", "FACT-A"))
    assert plan_signature(build_spec(_opportunity(), _master(), (first,))) != plan_signature(
        build_spec(_opportunity(), _master(), (second,))
    )


def test_plan_signature_includes_proposed_text_for_future_paraphrase_safety() -> None:
    first = AdaptationOperation(
        op_id="OP-1",
        type=OperationType.PARAPHRASE_WITHIN_FACT,
        section_id="EXPERIENCE",
        fact_refs=("FACT-A",),
        vacancy_requirement_refs=("REQ-1",),
        proposed_text="Version A",
    )
    second = replace(first, proposed_text="Version B")
    assert plan_signature(build_spec(_opportunity(), _master(), (first,))) != plan_signature(
        build_spec(_opportunity(), _master(), (second,))
    )


def test_plan_signature_is_base_master_sensitive() -> None:
    first = plan_signature(build_spec(_opportunity(), _master("rev-1")))
    second = plan_signature(build_spec(_opportunity(), _master("rev-2")))
    assert first != second
