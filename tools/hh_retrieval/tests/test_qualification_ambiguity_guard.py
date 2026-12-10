from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from hh_retrieval.qualification_ambiguity_guard import guard_ambiguous_no_excerpt_rejection
from hh_retrieval.qualification_models import (
    DuplicateState,
    QualificationCandidate,
    QualificationCandidateState,
    SemanticDecision,
    SemanticDecisionKind,
)
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import _prepare_decisions

_FIXTURE = Path(__file__).parent / "fixtures" / "early_rejection_calibration_200.json"
_FALSE_EARLY_REJECTS = {
    "137050230",
    "136035316",
    "137111210",
    "136962597",
    "135120843",
}


def _candidate(vacancy_id: str, title: str, *, card_excerpt: str | None = None) -> QualificationCandidate:
    return QualificationCandidate(
        vacancy_id=vacancy_id,
        company_name="Calibration",
        title=title,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        area="Москва",
        work_format=None,
        salary=None,
        published_at=None,
        updated_at=None,
        retrieved_at="2026-09-08T00:00:00+00:00",
        disposition="NEW",
        duplicate_state=DuplicateState.CLEAR,
        card_excerpt=card_excerpt,
    )


def _skip(vacancy_id: str) -> SemanticDecision:
    return SemanticDecision(
        vacancy_id=vacancy_id,
        decision=SemanticDecisionKind.SKIP_SCOPE,
        reason_code="CARD_SCOPE_MISMATCH",
        reason="Synthetic terminal scope rejection.",
        evidence_fields=("title", "policy_context"),
    )


def test_200_card_calibration_routes_only_the_reviewed_ambiguous_cases() -> None:
    payload = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["sample_size"] == 200
    assert len(payload["cases"]) == 200

    observed: Counter[str] = Counter()
    hold_ids: set[str] = set()
    for case in payload["cases"]:
        candidate = _candidate(case["vacancy_id"], case["title"])
        decision = guard_ambiguous_no_excerpt_rejection(candidate, _skip(candidate.vacancy_id))
        observed[decision.decision.value] += 1
        if decision.decision is SemanticDecisionKind.HOLD_VERIFY:
            hold_ids.add(candidate.vacancy_id)
        assert decision.decision.value == case["expected"]

    assert observed == Counter({"SKIP_SCOPE": 190, "HOLD_VERIFY": 10})
    assert _FALSE_EARLY_REJECTS <= hold_ids


def test_guard_does_not_override_model_when_duty_excerpt_exists() -> None:
    candidate = _candidate(
        "1",
        "Product Owner",
        card_excerpt="Own product strategy; no delivery responsibility is described.",
    )
    original = _skip(candidate.vacancy_id)

    assert guard_ambiguous_no_excerpt_rejection(candidate, original) is original


def test_guard_does_not_override_non_skip_decisions() -> None:
    candidate = _candidate("2", "Product Owner")
    original = SemanticDecision(
        vacancy_id="2",
        decision=SemanticDecisionKind.ACTIONABLE,
        reason_code="CARD_SCOPE_MATCH",
        reason="Synthetic target decision.",
        evidence_fields=("title",),
    )

    assert guard_ambiguous_no_excerpt_rejection(candidate, original) is original


def test_prepare_decisions_persists_guarded_hold_for_downstream_verification() -> None:
    candidate = _candidate("3", "Владелец продукта (Product Owner)")
    semantic_result = SemanticAdapterResult(
        adapter_ref="synthetic-adapter",
        model_ref="synthetic-model",
        decisions=(_skip(candidate.vacancy_id),),
    )

    prepared = _prepare_decisions(
        ordered=(candidate,),
        jit_candidates=(candidate,),
        deferred_ids=set(),
        semantic_result=semantic_result,
        policy=None,
        profile=None,
    )

    assert prepared.counts["skip_scope"] == 0
    assert prepared.counts["hold_verify"] == 1
    assert prepared.rows[0].state is QualificationCandidateState.HOLD_VERIFY
    assert prepared.rows[0].semantic_decision is not None
    assert prepared.rows[0].semantic_decision.reason_code == "CARD_AMBIGUOUS"
