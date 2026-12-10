from __future__ import annotations

from dataclasses import dataclass

from .contracts import FailureKind


@dataclass(frozen=True, slots=True)
class SyntheticPage:
    page_index: int
    status_code: int
    vacancy_ids: tuple[str, ...] = ()
    structured_state_present: bool = True


@dataclass(frozen=True, slots=True)
class SyntheticScenario:
    name: str
    pages: tuple[SyntheticPage, ...]
    expected_failure: FailureKind | None = None
    valid_empty: bool = False


def scenario_catalog() -> dict[str, SyntheticScenario]:
    return {
        "challenge": SyntheticScenario(
            name="challenge",
            pages=(SyntheticPage(page_index=0, status_code=403),),
            expected_failure=FailureKind.SESSION_CHALLENGED,
        ),
        "session_expired": SyntheticScenario(
            name="session_expired",
            pages=(SyntheticPage(page_index=0, status_code=401),),
            expected_failure=FailureKind.SESSION_EXPIRED,
        ),
        "rate_limited": SyntheticScenario(
            name="rate_limited",
            pages=(SyntheticPage(page_index=0, status_code=429),),
            expected_failure=FailureKind.RATE_LIMITED,
        ),
        "valid_empty": SyntheticScenario(
            name="valid_empty",
            pages=(SyntheticPage(page_index=0, status_code=200, vacancy_ids=()),),
            valid_empty=True,
        ),
        "parser_drift": SyntheticScenario(
            name="parser_drift",
            pages=(
                SyntheticPage(
                    page_index=0,
                    status_code=200,
                    vacancy_ids=(),
                    structured_state_present=False,
                ),
            ),
            expected_failure=FailureKind.PARSE_DRIFT,
        ),
        "dropped_page": SyntheticScenario(
            name="dropped_page",
            pages=(
                SyntheticPage(page_index=0, status_code=200, vacancy_ids=("1", "2")),
                SyntheticPage(page_index=2, status_code=200, vacancy_ids=("5", "6")),
            ),
            expected_failure=FailureKind.PAGE_PARTIAL,
        ),
        "duplicate_page": SyntheticScenario(
            name="duplicate_page",
            pages=(
                SyntheticPage(page_index=0, status_code=200, vacancy_ids=("1", "2")),
                SyntheticPage(page_index=1, status_code=200, vacancy_ids=("1", "2")),
            ),
            expected_failure=FailureKind.CONVERGENCE_FAILED,
        ),
        "reordered_page": SyntheticScenario(
            name="reordered_page",
            pages=(
                SyntheticPage(page_index=0, status_code=200, vacancy_ids=("1", "2", "3")),
                SyntheticPage(page_index=1, status_code=200, vacancy_ids=("6", "5", "4")),
            ),
            expected_failure=FailureKind.CONVERGENCE_FAILED,
        ),
        "moving_dataset": SyntheticScenario(
            name="moving_dataset",
            pages=(
                SyntheticPage(page_index=0, status_code=200, vacancy_ids=("1", "2", "3")),
                SyntheticPage(page_index=1, status_code=200, vacancy_ids=("3", "4", "5")),
            ),
            expected_failure=FailureKind.CONVERGENCE_FAILED,
        ),
        "inserted_mid_run": SyntheticScenario(
            name="inserted_mid_run",
            pages=(
                SyntheticPage(page_index=0, status_code=200, vacancy_ids=("7", "6")),
                SyntheticPage(page_index=1, status_code=200, vacancy_ids=("5", "4")),
            ),
            expected_failure=FailureKind.CONVERGENCE_FAILED,
        ),
        "deleted_mid_run": SyntheticScenario(
            name="deleted_mid_run",
            pages=(
                SyntheticPage(page_index=0, status_code=200, vacancy_ids=("6",)),
                SyntheticPage(page_index=1, status_code=200, vacancy_ids=("4", "3")),
            ),
            expected_failure=FailureKind.CONVERGENCE_FAILED,
        ),
        "stale_boundary": SyntheticScenario(
            name="stale_boundary",
            pages=(
                SyntheticPage(page_index=0, status_code=200, vacancy_ids=("6", "5")),
                SyntheticPage(page_index=1, status_code=200, vacancy_ids=()),
                SyntheticPage(page_index=1, status_code=200, vacancy_ids=("4",)),
            ),
            expected_failure=FailureKind.CONVERGENCE_FAILED,
        ),
    }
