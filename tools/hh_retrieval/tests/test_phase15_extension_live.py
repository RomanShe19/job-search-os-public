from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from hh_retrieval import phase15_extension_live as live
from hh_retrieval.contracts import FailureKind, SessionState
from hh_retrieval.phase10 import ExactVacancyRequest
from hh_retrieval.phase15 import (
    PHASE15_REVISION,
    PHASE15_STATE_COMPLETE,
    Phase15Candidate,
    Phase15SafeReport,
)
from hh_retrieval.phase15_browser_spike import BrowserCapture


CANDIDATE = Phase15Candidate(
    vacancy_id="123",
    exact_url="https://hh.ru/vacancy/123",
    title="Role",
    company_name="Company",
    retrieved_at=datetime(2026, 8, 25, tzinfo=UTC),
)
DIGEST = "sha256:" + "a" * 64
AUTHENTICATED_PROFILE_HTML = (
    '<template id="HH-Lux-InitialState">'
    '{"applicantResumes":[]}'
    "</template>"
)


class FakeNavigator:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def capture(self, url: str) -> BrowserCapture:
        self.urls.append(url)
        return BrowserCapture(200, url, "<html>profile</html>")


class ChallengeNavigator:
    def __init__(self, *, profile_ready: bool) -> None:
        self.profile_ready = profile_ready
        self.urls: list[str] = []

    def capture(self, url: str) -> BrowserCapture:
        self.urls.append(url)
        if url == CANDIDATE.exact_url:
            return BrowserCapture(200, url, "<html>captcha_key</html>")
        if self.profile_ready:
            return BrowserCapture(200, url, AUTHENTICATED_PROFILE_HTML)
        return BrowserCapture(200, url, "<html>captcha_key</html>")


def _config() -> SimpleNamespace:
    return SimpleNamespace(
        handoff_path="handoff",
        phase14_safe_report_path="report",
        phase10_store_path="phase10.sqlite",
        progress_store_path="progress.sqlite",
        excluded_vacancy_ids=(),
        expected_target_count=1,
        reuse_ttl=timedelta(hours=24),
        inter_request_delay_seconds=2.0,
    )


def _complete_report() -> Phase15SafeReport:
    return Phase15SafeReport(
        state=PHASE15_STATE_COMPLETE,
        revision=PHASE15_REVISION,
        input_digest=DIGEST,
        input_candidate_count=1,
        excluded_count=0,
        target_count=1,
        terminal_count=1,
        live_count=1,
        closed_count=0,
        archived_count=0,
        unresolved_count=0,
        remaining_unattempted_count=0,
        reused_count=1,
        network_requests_performed=1,
        session_state=SessionState.READY.value,
        circuit_open=False,
        circuit_failure=None,
        failure_counts={},
    )


def test_scoped_vacancy_challenge_becomes_non_circuit_when_profile_stays_ready() -> None:
    navigator = ChallengeNavigator(profile_ready=True)
    fetcher = live.BrowserNativeScopedChallengeFetcher(navigator)

    outcome = fetcher.fetch(ExactVacancyRequest(CANDIDATE.vacancy_id, CANDIDATE.exact_url))

    assert outcome.evidence is None
    assert outcome.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert outcome.attempts == 2
    assert fetcher.circuit.is_open is False
    assert navigator.urls == [CANDIDATE.exact_url, "https://hh.ru/applicant/profile/me"]


def test_global_vacancy_challenge_keeps_circuit_open_when_profile_is_challenged() -> None:
    navigator = ChallengeNavigator(profile_ready=False)
    fetcher = live.BrowserNativeScopedChallengeFetcher(navigator)

    outcome = fetcher.fetch(ExactVacancyRequest(CANDIDATE.vacancy_id, CANDIDATE.exact_url))

    assert outcome.evidence is None
    assert outcome.failure is FailureKind.SESSION_CHALLENGED
    assert outcome.attempts == 2
    assert fetcher.circuit.is_open is True
    assert fetcher.circuit.failure is FailureKind.SESSION_CHALLENGED
    assert navigator.urls == [CANDIDATE.exact_url, "https://hh.ru/applicant/profile/me"]


def test_second_scoped_challenge_stops_without_second_profile_revalidation() -> None:
    navigator = ChallengeNavigator(profile_ready=True)
    fetcher = live.BrowserNativeScopedChallengeFetcher(navigator)
    request = ExactVacancyRequest(CANDIDATE.vacancy_id, CANDIDATE.exact_url)

    first = fetcher.fetch(request)
    second = fetcher.fetch(request)

    assert first.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert first.attempts == 2
    assert second.failure is FailureKind.SESSION_CHALLENGED
    assert second.attempts == 1
    assert fetcher.circuit.is_open is True
    assert navigator.urls == [
        CANDIDATE.exact_url,
        "https://hh.ru/applicant/profile/me",
        CANDIDATE.exact_url,
    ]


def test_extension_live_reuses_existing_phase15_verification_loop(monkeypatch) -> None:
    config = _config()
    phase10_store = object()
    progress_store = object()
    navigator = FakeNavigator()
    expected_report = _complete_report()

    monkeypatch.setattr(live, "load_config", lambda _path: config)
    monkeypatch.setattr(live, "validate_phase14_input", lambda **_kwargs: ((CANDIDATE,), DIGEST))
    monkeypatch.setattr(live, "select_targets", lambda *_args, **_kwargs: (CANDIDATE,))
    monkeypatch.setattr(live, "Phase10GroundTruthStore", lambda _path: phase10_store)
    monkeypatch.setattr(live, "Phase15ProgressStore", lambda _path: progress_store)
    monkeypatch.setattr(
        live,
        "_classify_live_response",
        lambda **_kwargs: SimpleNamespace(state=SessionState.READY, failure=None),
    )

    captured: dict[str, object] = {}

    def fake_verify_candidates(**kwargs):
        captured.update(kwargs)
        return expected_report

    monkeypatch.setattr(live, "verify_candidates", fake_verify_candidates)

    report = live.run_extension_live(config_path=None, navigator=navigator)

    assert report is expected_report
    assert navigator.urls == ["https://hh.ru/applicant/profile/me"]
    assert captured["phase10_store"] is phase10_store
    assert captured["progress_store"] is progress_store
    assert captured["candidates"] == (CANDIDATE,)
    assert captured["input_digest"] == DIGEST
    assert captured["initial_network_requests"] == 1
    assert captured["session_state"] == SessionState.READY.value
    assert isinstance(captured["fetcher"], live.BrowserNativeScopedChallengeFetcher)


def test_extension_live_stops_before_verification_when_browser_session_is_not_ready(monkeypatch) -> None:
    config = _config()
    navigator = FakeNavigator()

    monkeypatch.setattr(live, "load_config", lambda _path: config)
    monkeypatch.setattr(live, "validate_phase14_input", lambda **_kwargs: ((CANDIDATE,), DIGEST))
    monkeypatch.setattr(live, "select_targets", lambda *_args, **_kwargs: (CANDIDATE,))
    monkeypatch.setattr(live, "Phase10GroundTruthStore", lambda _path: object())
    monkeypatch.setattr(live, "Phase15ProgressStore", lambda _path: object())
    monkeypatch.setattr(
        live,
        "_classify_live_response",
        lambda **_kwargs: SimpleNamespace(state=SessionState.UNKNOWN, failure=None),
    )
    monkeypatch.setattr(
        live,
        "verify_candidates",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("verification must not start")),
    )

    report = live.run_extension_live(config_path=None, navigator=navigator)

    assert report.state == "PHASE15_VERIFICATION_STOPPED"
    assert report.terminal_count == 0
    assert report.remaining_unattempted_count == 1
    assert report.network_requests_performed == 1
    assert report.circuit_open is False
