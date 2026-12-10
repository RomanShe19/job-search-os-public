from __future__ import annotations

from hh_retrieval import qualification_chunk_service
from hh_retrieval.qualification_chunk_service import qualify_candidate_chunk
from hh_retrieval.qualification_fastpath import deterministic_scope_decisions
from hh_retrieval.qualification_inputs import load_latest_candidate_batch
from hh_retrieval.qualification_models import (
    DuplicateState,
    QualificationCandidate,
    SemanticDecision,
    SemanticDecisionKind,
)
from hh_retrieval.qualification_semantic import SemanticAdapterResult

from tests.qualification_helpers import NOW
from tests.test_qualification_process import _setup_structured


def _candidate(vacancy_id: str, title: str) -> QualificationCandidate:
    return QualificationCandidate(
        vacancy_id=vacancy_id,
        company_name="Example",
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
    )


def test_literal_hard_exclusions_are_skipped_without_inferring_duties() -> None:
    candidates = (
        _candidate("1", "Рекрутер"),
        _candidate("2", "Главный бухгалтер"),
        _candidate("3", "Водитель-курьер"),
        _candidate("4", "Офис-менеджер"),
        _candidate("5", "Менеджер по продажам"),
        _candidate("6", "1С-разработчик"),
        _candidate("7", "Прораб"),
        _candidate("8", "Кладовщик"),
        _candidate("9", "Врач-терапевт"),
        _candidate("9a", "Водитель-экспедитор"),
        _candidate("9b", "Юрисконсульт"),
        _candidate("9c", "Преподаватель"),
    )

    decisions, remaining = deterministic_scope_decisions(candidates)

    assert remaining == ()
    assert tuple(decision.vacancy_id for decision in decisions) == (
        "1", "2", "3", "4", "5", "6", "7", "8", "9", "9a", "9b", "9c",
    )
    assert all(decision.decision is SemanticDecisionKind.SKIP_SCOPE for decision in decisions)
    assert all(decision.evidence_fields == ("title", "policy_context") for decision in decisions)


def test_ambiguous_or_target_adjacent_titles_always_fall_through_to_model() -> None:
    candidates = (
        _candidate("10", "Delivery Manager"),
        _candidate("11", "Customer Success Manager"),
        _candidate("12", "Account Manager"),
        _candidate("13", "Product Owner"),
        _candidate("14", "Head of Development"),
        _candidate("15", "Sales Project Manager"),
        _candidate("16", "Руководитель проектов внедрения"),
        _candidate("17", "Менеджер по продажам IT-проектов"),
        _candidate("18", "Руководитель проектов 1С"),
        _candidate("19", "Менеджер проектов внедрения (логистика)"),
        _candidate("20", "IT Project Manager (медицина)"),
        _candidate("21", "Delivery Manager (e-commerce / retail)"),
        _candidate("22", "Implementation Manager (складская автоматизация)"),
        _candidate("23", "Руководитель проектов строительства ЦОД"),
    )

    decisions, remaining = deterministic_scope_decisions(candidates)

    assert decisions == ()
    assert remaining == candidates


class RecordingEvaluator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def evaluate(self, *, candidates, policy, profile):
        del policy, profile
        ids = tuple(candidate.vacancy_id for candidate in candidates)
        self.calls.append(ids)
        return SemanticAdapterResult(
            adapter_ref="synthetic-fastpath-adapter",
            model_ref="synthetic-fastpath-model",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic model decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


def test_chunk_sends_only_non_fastpath_candidates_to_model(monkeypatch, tmp_path) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 2)
    source = load_latest_candidate_batch(operator_root)
    first, second = source.candidates
    routed: dict[str, str] = {}

    def fake_fastpath(candidates):
        fast_candidate, model_candidate = candidates
        routed["fast"] = fast_candidate.vacancy_id
        routed["model"] = model_candidate.vacancy_id
        synthetic = SemanticDecision(
            vacancy_id=fast_candidate.vacancy_id,
            decision=SemanticDecisionKind.SKIP_SCOPE,
            reason_code="LITERAL_HARD_EXCLUSION_TEST",
            reason="Synthetic deterministic exclusion.",
            evidence_fields=("title", "policy_context"),
        )
        return (synthetic,), (model_candidate,)

    monkeypatch.setattr(
        qualification_chunk_service,
        "deterministic_scope_decisions",
        fake_fastpath,
    )
    evaluator = RecordingEvaluator()

    result = qualify_candidate_chunk(
        source=source,
        candidate_ids=(first.vacancy_id, second.vacancy_id),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert evaluator.calls == [(routed["model"],)]
    assert routed["fast"] != routed["model"]
    assert result.counts["skip_scope"] == 1
    assert result.counts["hold_verify"] == 1
    assert result.counts["semantic_evaluated"] == 2


def test_all_fastpath_chunk_keeps_one_model_anchor(monkeypatch, tmp_path) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 2)
    source = load_latest_candidate_batch(operator_root)
    first, second = source.candidates

    def fake_all_fastpath(candidates):
        decisions = tuple(
            SemanticDecision(
                vacancy_id=candidate.vacancy_id,
                decision=SemanticDecisionKind.SKIP_SCOPE,
                reason_code="LITERAL_HARD_EXCLUSION_TEST",
                reason="Synthetic deterministic exclusion.",
                evidence_fields=("title", "policy_context"),
            )
            for candidate in candidates
        )
        return decisions, ()

    monkeypatch.setattr(
        qualification_chunk_service,
        "deterministic_scope_decisions",
        fake_all_fastpath,
    )
    evaluator = RecordingEvaluator()

    result = qualify_candidate_chunk(
        source=source,
        candidate_ids=(first.vacancy_id, second.vacancy_id),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert len(evaluator.calls) == 1
    assert len(evaluator.calls[0]) == 1
    assert result.counts["skip_scope"] == 1
    assert result.counts["hold_verify"] == 1
    assert result.counts["semantic_evaluated"] == 2
