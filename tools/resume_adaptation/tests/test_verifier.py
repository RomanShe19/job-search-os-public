from dataclasses import replace

from resume_adaptation.models import (
    AdaptationOperation,
    ApplicationChannel,
    Fact,
    MasterSnapshot,
    OperationType,
    OpportunityInput,
)
from resume_adaptation.planner import build_spec
from resume_adaptation.verifier import verify_spec


def _master() -> MasterSnapshot:
    fact = Fact(
        fact_id="FACT-1",
        text="Reduced processing time by 30% using Docker-based delivery tooling.",
        source_locator="master:experience:1",
        source_revision="rev-1",
        metrics=("30%",),
        technologies=("Docker",),
    )
    return MasterSnapshot(
        master_doc_id="doc-1",
        master_revision_id="rev-1",
        master_content_hash="sha256:master",
        facts={fact.fact_id: fact},
    )


def _opportunity(label: str = "Лёгкая") -> OpportunityInput:
    return OpportunityInput(
        opportunity_id="OPP-0042",
        vacancy_source_url="https://hh.ru/vacancy/42",
        vacancy_fingerprint="sha256:vacancy",
        vacancy_evidence_checked_at="2026-09-10T09:00:00+03:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label=label,
        vacancy_protected_terms=("Kubernetes", "Docker"),
    )


def _operation(
    *,
    op_type: OperationType = OperationType.EMPHASIZE,
    fact_refs: tuple[str, ...] = ("FACT-1",),
    requirement_refs: tuple[str, ...] = ("REQ-1",),
    proposed_text: str | None = None,
    section_id: str = "experience",
) -> AdaptationOperation:
    return AdaptationOperation(
        op_id="OP-1",
        type=op_type,
        section_id=section_id,
        fact_refs=fact_refs,
        vacancy_requirement_refs=requirement_refs,
        proposed_text=proposed_text,
    )


def test_unknown_fact_ref_is_hard_failure() -> None:
    operation = _operation(fact_refs=("FACT-MISSING",))
    result = verify_spec(build_spec(_opportunity(), _master(), (operation,)), _master())
    assert result.passed is False
    assert "OP-1:UNKNOWN_FACT_REF:FACT-MISSING" in result.errors


def test_vacancy_only_technology_leak_is_hard_failure() -> None:
    operation = _operation(
        op_type=OperationType.PARAPHRASE_WITHIN_FACT,
        proposed_text="Reduced processing time by 30% using Kubernetes.",
    )
    result = verify_spec(build_spec(_opportunity(), _master(), (operation,)), _master())
    assert result.passed is False
    assert "OP-1:VACANCY_TERM_LEAK:Kubernetes" in result.errors


def test_source_supported_vacancy_term_is_allowed_even_without_manual_token_tag() -> None:
    fact = replace(_master().facts["FACT-1"], technologies=())
    master = replace(_master(), facts={fact.fact_id: fact})
    operation = _operation(
        op_type=OperationType.PARAPHRASE_WITHIN_FACT,
        proposed_text="Used Docker delivery tooling to reduce processing time by 30%.",
    )
    result = verify_spec(build_spec(_opportunity(), master, (operation,)), master)
    assert result.passed is True
    assert result.requires_human_review is True


def test_new_number_is_hard_failure() -> None:
    operation = _operation(
        op_type=OperationType.PARAPHRASE_WITHIN_FACT,
        proposed_text="Reduced processing time by 45% using Docker.",
    )
    result = verify_spec(build_spec(_opportunity(), _master(), (operation,)), _master())
    assert result.passed is False
    assert "OP-1:UNSUPPORTED_NUMBER:45%" in result.errors


def test_paraphrase_requires_semantic_review_even_when_deterministic_checks_pass() -> None:
    operation = _operation(
        op_type=OperationType.PARAPHRASE_WITHIN_FACT,
        proposed_text="Used Docker-based delivery tooling to reduce processing time by 30%.",
    )
    result = verify_spec(build_spec(_opportunity(), _master(), (operation,)), _master())
    assert result.passed is True
    assert result.requires_human_review is True
    assert "OP-1:SEMANTIC_ENTAILMENT_REVIEW" in result.review_reasons


def test_stale_master_revision_is_hard_failure() -> None:
    spec = build_spec(_opportunity(), _master())
    stale = replace(_master(), master_revision_id="rev-2")
    result = verify_spec(spec, stale)
    assert result.passed is False
    assert "STALE_MASTER_REVISION" in result.errors


def test_light_without_operations_is_incomplete() -> None:
    spec = build_spec(_opportunity(), _master())
    result = verify_spec(spec, _master())
    assert result.passed is False
    assert "ADAPTATION_HAS_NO_OPERATIONS" in result.errors


def test_substantive_requires_operations_and_human_review() -> None:
    operation = _operation()
    spec = build_spec(_opportunity("Существенная"), _master(), (operation,))
    result = verify_spec(spec, _master())
    assert result.passed is True
    assert "SUBSTANTIVE_REQUIRES_HUMAN_REVIEW" in result.review_reasons


def test_known_section_mismatch_is_hard_failure() -> None:
    fact = replace(_master().facts["FACT-1"], section_id="EXPERIENCE")
    master = replace(_master(), facts={fact.fact_id: fact})
    operation = _operation(section_id="SKILLS")
    result = verify_spec(build_spec(_opportunity(), master, (operation,)), master)
    assert result.passed is False
    assert "OP-1:SECTION_FACT_MISMATCH:FACT-1:EXPERIENCE" in result.errors


def test_duplicate_fact_refs_fail_closed() -> None:
    operation = _operation(fact_refs=("FACT-1", "FACT-1"))
    result = verify_spec(build_spec(_opportunity(), _master(), (operation,)), _master())
    assert result.passed is False
    assert "OP-1:DUPLICATE_FACT_REFS" in result.errors


def test_reorder_requires_multiple_fact_refs() -> None:
    operation = _operation(op_type=OperationType.REORDER)
    result = verify_spec(build_spec(_opportunity(), _master(), (operation,)), _master())
    assert result.passed is False
    assert "OP-1:REORDER_REQUIRES_MULTIPLE_FACTS" in result.errors


def test_operation_requires_vacancy_requirement_provenance() -> None:
    operation = _operation(requirement_refs=())
    result = verify_spec(build_spec(_opportunity(), _master(), (operation,)), _master())
    assert result.passed is False
    assert "OP-1:NO_REQUIREMENT_REFS" in result.errors


def test_duplicate_requirement_refs_fail_closed() -> None:
    operation = _operation(requirement_refs=("REQ-1", "REQ-1"))
    result = verify_spec(build_spec(_opportunity(), _master(), (operation,)), _master())
    assert result.passed is False
    assert "OP-1:DUPLICATE_REQUIREMENT_REFS" in result.errors
