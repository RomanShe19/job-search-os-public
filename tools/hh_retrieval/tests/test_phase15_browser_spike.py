from __future__ import annotations

from datetime import UTC, datetime

import pytest

from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import ExactVacancyRequest, ExactVacancyStatus
from hh_retrieval.phase15 import Phase15Candidate
from hh_retrieval.phase15_browser_spike import (
    BrowserCapture,
    BrowserPhase15Fetcher,
    BrowserSpikeInputError,
    select_spike_sample,
    validate_debug_endpoint,
)
from hh_retrieval.phase15_extension_runtime import BrowserNativeNonCircuit403Navigator
from hh_retrieval.phase15_extension_spike import BrowserNativeExtensionNavigator


NOW = datetime(2026, 8, 26, 14, 0, tzinfo=UTC)


def candidate(vacancy_id: str) -> Phase15Candidate:
    return Phase15Candidate(
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title=f"Role {vacancy_id}",
        company_name="Example Co",
        retrieved_at=datetime(2026, 8, 25, 10, 0, tzinfo=UTC),
    )


def initial_state_html(vacancy_id: str, *, archived: bool = False) -> str:
    return f'''<html><template id="HH-Lux-InitialState">{{
      "vacancyView": {{
        "vacancyId": "{vacancy_id}",
        "name": "Delivery Manager",
        "company": {{"visibleName": "Example Co"}},
        "description": "<p>Own delivery and integrations.</p>",
        "links": {{"desktop": "https://hh.ru/vacancy/{vacancy_id}"}},
        "archived": {str(archived).lower()},
        "closed": false
      }}
    }}</template></html>'''


class FakeNavigator:
    def __init__(self, captures: list[BrowserCapture]) -> None:
        self.captures = list(captures)
        self.urls: list[str] = []

    def capture(self, url: str) -> BrowserCapture:
        self.urls.append(url)
        if not self.captures:
            raise AssertionError("unexpected browser navigation")
        return self.captures.pop(0)


def test_select_spike_sample_is_deterministic_two_controls_three_unverified() -> None:
    candidates = tuple(candidate(str(value)) for value in range(101, 109))
    terminal_ids = {"101", "103", "107"}

    sample = select_spike_sample(
        candidates,
        is_terminal=lambda vacancy_id: vacancy_id in terminal_ids,
        sample_size=5,
        control_count=2,
    )

    assert [item.vacancy_id for item in sample.candidates] == ["101", "103", "102", "104", "105"]
    assert sample.control_count == 2
    assert sample.unverified_count == 3


def test_select_spike_sample_fails_closed_if_both_classes_are_not_available() -> None:
    candidates = tuple(candidate(str(value)) for value in range(101, 106))

    with pytest.raises(BrowserSpikeInputError, match="terminal controls"):
        select_spike_sample(
            candidates,
            is_terminal=lambda _vacancy_id: False,
            sample_size=5,
            control_count=2,
        )


def test_debug_endpoint_is_loopback_only() -> None:
    assert validate_debug_endpoint("127.0.0.1", 9222) == ("127.0.0.1", 9222)

    with pytest.raises(BrowserSpikeInputError, match="loopback"):
        validate_debug_endpoint("0.0.0.0", 9222)
    with pytest.raises(BrowserSpikeInputError, match="loopback"):
        validate_debug_endpoint("192.168.1.5", 9222)


def test_browser_fetcher_reuses_phase10_parser_for_live_html() -> None:
    navigator = FakeNavigator(
        [BrowserCapture(status_code=200, final_url="https://hh.ru/vacancy/123", html=initial_state_html("123"))]
    )
    fetcher = BrowserPhase15Fetcher(navigator, clock=lambda: NOW)

    outcome = fetcher.fetch(ExactVacancyRequest("123", "https://hh.ru/vacancy/123"))

    assert outcome.failure is None
    assert outcome.attempts == 1
    assert outcome.evidence is not None
    assert outcome.evidence.vacancy_status is ExactVacancyStatus.LIVE
    assert outcome.evidence.vacancy_id == "123"
    assert fetcher.circuit.is_open is False


def test_browser_fetcher_opens_circuit_on_challenge_html() -> None:
    navigator = FakeNavigator(
        [
            BrowserCapture(
                status_code=403,
                final_url="https://hh.ru/vacancy/123",
                html="<html><body>Подтвердите, что вы не робот</body></html>",
            )
        ]
    )
    fetcher = BrowserPhase15Fetcher(navigator, clock=lambda: NOW)

    outcome = fetcher.fetch(ExactVacancyRequest("123", "https://hh.ru/vacancy/123"))

    assert outcome.evidence is None
    assert outcome.failure is FailureKind.SESSION_CHALLENGED
    assert outcome.attempts == 1
    assert fetcher.circuit.is_open is True
    assert fetcher.circuit.failure is FailureKind.SESSION_CHALLENGED


def test_extension_runtime_keeps_unclassified_403_non_circuit(monkeypatch: pytest.MonkeyPatch) -> None:
    capture = BrowserCapture(
        status_code=403,
        final_url="https://hh.ru/vacancy/123",
        html="<html><body>Vacancy-specific access response without protection markers.</body></html>",
    )
    monkeypatch.setattr(
        BrowserNativeExtensionNavigator,
        "capture",
        lambda _self, _url: capture,
    )
    navigator = object.__new__(BrowserNativeNonCircuit403Navigator)
    fetcher = BrowserPhase15Fetcher(navigator, clock=lambda: NOW)

    outcome = fetcher.fetch(ExactVacancyRequest("123", "https://hh.ru/vacancy/123"))

    assert outcome.evidence is None
    assert outcome.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert outcome.attempts == 1
    assert fetcher.circuit.is_open is False
    assert fetcher.circuit.failure is None


def test_browser_fetcher_rejects_wrong_final_vacancy_identity() -> None:
    navigator = FakeNavigator(
        [BrowserCapture(status_code=200, final_url="https://hh.ru/vacancy/999", html=initial_state_html("123"))]
    )
    fetcher = BrowserPhase15Fetcher(navigator, clock=lambda: NOW)

    outcome = fetcher.fetch(ExactVacancyRequest("123", "https://hh.ru/vacancy/123"))

    assert outcome.evidence is None
    assert outcome.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert fetcher.circuit.is_open is False
