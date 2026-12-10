from __future__ import annotations

import re

from .models import (
    AdaptationDecision,
    AdaptationSpec,
    MasterSnapshot,
    OperationType,
    VerificationResult,
)

_NUMBER_RE = re.compile(r"(?<!\w)\d+(?:[.,]\d+)?%?(?!\w)")


def _normalize_term(value: str) -> str:
    return value.strip().casefold()


def _contains_term(text: str, term: str) -> bool:
    normalized = _normalize_term(term)
    if not normalized:
        return False
    return normalized in text.casefold()


def _numbers(text: str) -> set[str]:
    return {match.group(0).replace(",", ".") for match in _NUMBER_RE.finditer(text)}


def verify_spec(spec: AdaptationSpec, master: MasterSnapshot) -> VerificationResult:
    errors: list[str] = []
    review_reasons: list[str] = []

    if spec.master_doc_id != master.master_doc_id:
        errors.append("MASTER_DOC_MISMATCH")
    if spec.master_revision_id != master.master_revision_id:
        errors.append("STALE_MASTER_REVISION")
    if spec.master_content_hash != master.master_content_hash:
        errors.append("STALE_MASTER_HASH")

    if spec.decision is AdaptationDecision.MASTER_SUFFICIENT and spec.operations:
        errors.append("MASTER_SUFFICIENT_HAS_OPERATIONS")
    if spec.decision in {
        AdaptationDecision.LIGHT_ADAPTATION,
        AdaptationDecision.SUBSTANTIVE_ADAPTATION,
    } and not spec.operations:
        errors.append("ADAPTATION_HAS_NO_OPERATIONS")

    seen_op_ids: set[str] = set()
    for operation in spec.operations:
        if not operation.op_id.strip():
            errors.append("OPERATION_ID_MISSING")
        elif operation.op_id in seen_op_ids:
            errors.append(f"DUPLICATE_OPERATION_ID:{operation.op_id}")
        else:
            seen_op_ids.add(operation.op_id)
        if not operation.section_id.strip():
            errors.append(f"{operation.op_id}:SECTION_ID_MISSING")
        if operation.type is not OperationType.PARAPHRASE_WITHIN_FACT and operation.proposed_text:
            errors.append(f"{operation.op_id}:PROPOSED_TEXT_NOT_ALLOWED")
        if operation.type in {OperationType.SELECT, OperationType.OMIT}:
            review_reasons.append(f"{operation.op_id}:CONTENT_COVERAGE_REVIEW")

        if not operation.fact_refs:
            errors.append(f"{operation.op_id}:NO_FACT_REFS")
            continue
        if len(operation.fact_refs) != len(set(operation.fact_refs)):
            errors.append(f"{operation.op_id}:DUPLICATE_FACT_REFS")
        if operation.type is OperationType.REORDER and len(operation.fact_refs) < 2:
            errors.append(f"{operation.op_id}:REORDER_REQUIRES_MULTIPLE_FACTS")
        if not operation.vacancy_requirement_refs:
            errors.append(f"{operation.op_id}:NO_REQUIREMENT_REFS")
        elif len(operation.vacancy_requirement_refs) != len(set(operation.vacancy_requirement_refs)):
            errors.append(f"{operation.op_id}:DUPLICATE_REQUIREMENT_REFS")

        selected_facts = []
        for fact_ref in operation.fact_refs:
            fact = master.fact(fact_ref)
            if fact is None:
                errors.append(f"{operation.op_id}:UNKNOWN_FACT_REF:{fact_ref}")
            else:
                selected_facts.append(fact)
                if (
                    fact.section_id != "UNSPECIFIED"
                    and not fact.section_id.endswith("_HEADING")
                    and fact.section_id != operation.section_id
                ):
                    errors.append(
                        f"{operation.op_id}:SECTION_FACT_MISMATCH:{fact_ref}:{fact.section_id}"
                    )

        if operation.type is OperationType.PARAPHRASE_WITHIN_FACT:
            proposed = (operation.proposed_text or "").strip()
            if not proposed:
                errors.append(f"{operation.op_id}:PARAPHRASE_WITHOUT_TEXT")
                continue
            if not selected_facts:
                continue

            source_text = " ".join(fact.text for fact in selected_facts)
            source_text_normalized = source_text.casefold()
            source_terms = {
                _normalize_term(term)
                for fact in selected_facts
                for term in fact.protected_terms
                if term.strip()
            }

            for term in spec.vacancy_protected_terms:
                normalized = _normalize_term(term)
                supported = normalized in source_terms or normalized in source_text_normalized
                if _contains_term(proposed, term) and not supported:
                    errors.append(f"{operation.op_id}:VACANCY_TERM_LEAK:{term}")

            source_numbers = _numbers(source_text)
            proposed_numbers = _numbers(proposed)
            for number in sorted(proposed_numbers - source_numbers):
                errors.append(f"{operation.op_id}:UNSUPPORTED_NUMBER:{number}")

            review_reasons.append(f"{operation.op_id}:SEMANTIC_ENTAILMENT_REVIEW")

    if spec.decision is AdaptationDecision.SUBSTANTIVE_ADAPTATION:
        review_reasons.append("SUBSTANTIVE_REQUIRES_HUMAN_REVIEW")

    return VerificationResult(
        passed=not errors,
        errors=tuple(dict.fromkeys(errors)),
        review_reasons=tuple(dict.fromkeys(review_reasons)),
    )
