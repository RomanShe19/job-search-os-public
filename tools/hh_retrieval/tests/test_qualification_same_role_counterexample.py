from __future__ import annotations

from pathlib import Path

from hh_retrieval.qualification_inputs import apply_duplicate_history, load_latest_candidate_batch
from hh_retrieval.qualification_models import DuplicateState, PipelineHistoryRecord

from tests.qualification_helpers import establish_operator_batch, normalized_candidate


def test_same_role_new_id_is_history_context_not_duplicate(tmp_path: Path) -> None:
    root, _operation, _digest = establish_operator_batch(
        tmp_path / "operator",
        (normalized_candidate("202", company="Example", title="IT Project Manager"),),
    )
    candidate = load_latest_candidate_batch(root).candidates[0]
    history = (
        PipelineHistoryRecord(
            company="Example",
            vacancy="IT Project Manager",
            exact_url="https://hh.ru/vacancy/101",
            readiness="История",
            stage="Отклик отправлен",
            date_applied="2026-08-20",
            opportunity_id="OPP-0101",
            batch_id="BATCH_001",
        ),
    )

    result = apply_duplicate_history((candidate,), history)[0]

    assert result.vacancy_id == "202"
    assert result.duplicate_state is DuplicateState.SAME_ROLE_NEW_ID_HISTORY
    assert result.duplicate_state is not DuplicateState.EXACT_HISTORY_DUPLICATE
