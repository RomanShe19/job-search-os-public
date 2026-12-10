from __future__ import annotations

import io
import contextlib
import json
from datetime import UTC, datetime

import pytest

from hh_retrieval.browser_exact_transport import (
    BrowserExactFetchOutcome,
    HybridExactFetcher,
    _parse_browser_exact_capture,
)
from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import ExactFetchOutcome, ExactVacancyRequest, ExactVacancyStatus
from hh_retrieval.phase15_browser_spike import BrowserCapture


NOW = datetime(2026, 9, 4, 7, 30, tzinfo=UTC)
REQUEST = ExactVacancyRequest("101", "https://hh.ru/vacancy/101")


def _exact_html(
    *, marker: str | None = None, rendered_markers: tuple[str, ...] | None = None
) -> str:
    outside = "" if marker is None else f'<span class="library">{marker}</span>'
    document = f'''<!doctype html><html><body>{outside}
<script type="application/ld+json">{{
  "@context":"https://schema.org",
  "@type":"JobPosting",
  "identifier":{{"value":"101"}},
  "title":"IT Project Manager",
  "description":"Lead B2B IT implementation and integrations.",
  "hiringOrganization":{{"name":"Example"}},
  "jobLocationType":"TELECOMMUTE",
  "datePosted":"2026-09-03T10:00:00+00:00"
}}</script></body></html>'''
    if rendered_markers is None:
        return document
    suffix = json.dumps(
        {"version": 1, "markers": list(rendered_markers)}, separators=(",", ":")
    )
    return document + f"<!--JOB_SEARCH_OS_RENDERED_CHALLENGE_V1:{suffix}-->"


def _restricted_html(
    *, rendered_markers: tuple[str, ...] | None = (), static_marker: str | None = None
) -> str:
    static = "" if static_marker is None else f"<script>{static_marker}</script>"
    document = f'''<!doctype html><html><body>{static}
<div>Вам недоступна эта вакансия. Войдите как пользователь,
у которого есть доступ на просмотр, либо как работодатель,
создавший эту вакансию.</div></body></html>'''
    if rendered_markers is None:
        return document
    suffix = json.dumps(
        {"version": 1, "markers": list(rendered_markers)}, separators=(",", ":")
    )
    return document + f"<!--JOB_SEARCH_OS_RENDERED_CHALLENGE_V1:{suffix}-->"


def test_browser_200_can_clear_static_challenge_library_marker_with_rendered_empty_evidence() -> None:
    capture = BrowserCapture(
        status_code=200,
        final_url=REQUEST.exact_url,
        html=_exact_html(marker="ddos-guard", rendered_markers=()),
    )

    outcome = _parse_browser_exact_capture(REQUEST, capture, retrieved_at=NOW)

    assert outcome.failure is None
    assert outcome.evidence is not None
    assert outcome.evidence.vacancy_id == "101"
    assert outcome.evidence.title == "IT Project Manager"
    assert "ddos-guard" not in outcome.evidence.description


def test_explicit_restricted_vacancy_is_archived_without_synthetic_full_jd() -> None:
    capture = BrowserCapture(
        status_code=200,
        final_url=REQUEST.exact_url,
        html=_restricted_html(static_marker="ddos-guard", rendered_markers=()),
    )

    outcome = _parse_browser_exact_capture(REQUEST, capture, retrieved_at=NOW)

    assert isinstance(outcome, BrowserExactFetchOutcome)
    assert outcome.evidence is None
    assert outcome.failure is None
    assert outcome.terminal_observation is not None
    assert outcome.terminal_observation.vacancy_id == REQUEST.vacancy_id
    assert outcome.terminal_observation.exact_url == REQUEST.exact_url
    assert outcome.terminal_observation.vacancy_status is ExactVacancyStatus.ARCHIVED
    assert outcome.terminal_observation.reason_code == "BROWSER_ACCESS_RESTRICTED"
    assert outcome.terminal_observation.observed_at == NOW


def test_explicit_restricted_vacancy_may_be_terminal_on_browser_403() -> None:
    capture = BrowserCapture(
        status_code=403,
        final_url=REQUEST.exact_url,
        html=_restricted_html(rendered_markers=()),
    )

    outcome = _parse_browser_exact_capture(REQUEST, capture, retrieved_at=NOW)

    assert isinstance(outcome, BrowserExactFetchOutcome)
    assert outcome.terminal_observation is not None
    assert outcome.terminal_observation.vacancy_status is ExactVacancyStatus.ARCHIVED


def test_rendered_challenge_wins_over_restricted_text() -> None:
    capture = BrowserCapture(
        status_code=200,
        final_url=REQUEST.exact_url,
        html=_restricted_html(rendered_markers=("ddos-guard",)),
    )

    outcome = _parse_browser_exact_capture(REQUEST, capture, retrieved_at=NOW)

    assert outcome.evidence is None
    assert outcome.failure is FailureKind.SESSION_CHALLENGED


def test_browser_rendered_challenge_marker_remains_fail_closed() -> None:
    capture = BrowserCapture(
        status_code=200,
        final_url=REQUEST.exact_url,
        html=_exact_html(marker="ddos-guard", rendered_markers=("ddos-guard",)),
    )

    outcome = _parse_browser_exact_capture(REQUEST, capture, retrieved_at=NOW)

    assert outcome.evidence is None
    assert outcome.failure is FailureKind.SESSION_CHALLENGED


def test_browser_http_403_is_never_overridden_without_explicit_restricted_notice() -> None:
    capture = BrowserCapture(
        status_code=403,
        final_url=REQUEST.exact_url,
        html=_exact_html(rendered_markers=()),
    )

    outcome = _parse_browser_exact_capture(REQUEST, capture, retrieved_at=NOW)

    assert outcome.evidence is None
    assert outcome.failure is FailureKind.SESSION_CHALLENGED


def test_marker_inside_structured_evidence_is_not_masked() -> None:
    document = _exact_html(rendered_markers=()).replace(
        "Lead B2B IT implementation and integrations.",
        "Lead B2B IT implementation and ddos-guard integrations.",
    )
    capture = BrowserCapture(status_code=200, final_url=REQUEST.exact_url, html=document)

    outcome = _parse_browser_exact_capture(REQUEST, capture, retrieved_at=NOW)

    assert outcome.evidence is not None
    assert "ddos-guard" in outcome.evidence.description


class _Primary:
    def __init__(self, outcome: ExactFetchOutcome) -> None:
        self.outcome = outcome
        self.calls = 0

    def fetch(self, request: ExactVacancyRequest) -> ExactFetchOutcome:
        assert request == REQUEST
        self.calls += 1
        return self.outcome


class _Fallback:
    def __init__(self, outcome) -> None:
        self.outcome = outcome
        self.calls = 0

    def fetch(self, request: ExactVacancyRequest):
        assert request == REQUEST
        self.calls += 1
        return self.outcome


def test_hybrid_switches_to_browser_only_after_session_challenge_and_stays_sticky() -> None:
    primary = _Primary(ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, 1))
    expected = _parse_browser_exact_capture(
        REQUEST,
        BrowserCapture(200, REQUEST.exact_url, _exact_html(rendered_markers=())),
        retrieved_at=NOW,
    )
    fallback = _Fallback(expected)
    hybrid = HybridExactFetcher(primary, fallback_factory=lambda: fallback)

    first = hybrid.fetch(REQUEST)
    second = hybrid.fetch(REQUEST)

    assert first.evidence is not None
    assert second.evidence is not None
    assert primary.calls == 1
    assert fallback.calls == 2
    assert hybrid.browser_active is True


def test_hybrid_preserves_restricted_terminal_observation_after_switch() -> None:
    primary = _Primary(ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, 1))
    terminal = _parse_browser_exact_capture(
        REQUEST,
        BrowserCapture(200, REQUEST.exact_url, _restricted_html(rendered_markers=())),
        retrieved_at=NOW,
    )
    fallback = _Fallback(terminal)
    hybrid = HybridExactFetcher(primary, fallback_factory=lambda: fallback)

    outcome = hybrid.fetch(REQUEST)

    assert isinstance(outcome, BrowserExactFetchOutcome)
    assert outcome.terminal_observation is not None
    assert outcome.terminal_observation.vacancy_status is ExactVacancyStatus.ARCHIVED
    assert hybrid.browser_active is True


def test_hybrid_does_not_fallback_for_rate_limit() -> None:
    primary = _Primary(ExactFetchOutcome(None, FailureKind.RATE_LIMITED, 1))
    fallback = _Fallback(ExactFetchOutcome(None, FailureKind.TRANSPORT_BROWSER_FAILED, 1))
    hybrid = HybridExactFetcher(primary, fallback_factory=lambda: fallback)

    outcome = hybrid.fetch(REQUEST)

    assert outcome.failure is FailureKind.RATE_LIMITED
    assert primary.calls == 1
    assert fallback.calls == 0
    assert hybrid.browser_active is False


def test_exact_opted_in_replenishes_starter_per_fetch_without_duplicate_initial_launch(monkeypatch) -> None:
    from hh_retrieval import browser_exact_transport as transport
    from hh_retrieval import vps_extension_launcher

    launches: list[str] = []
    captures = [BrowserCapture(200, REQUEST.exact_url, _exact_html(rendered_markers=())) for _ in range(4)]

    class Navigator:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return None
        def capture_exact(self, _url):
            return captures.pop(0)

    monkeypatch.setenv("JOB_SEARCH_OS_AUTHORIZED_VPS_CHROMIUM", "1")
    monkeypatch.setattr(transport, "require_browser_spike_local", lambda: None)
    monkeypatch.setattr(vps_extension_launcher, "vps_chromium_opted_in", lambda: True)
    monkeypatch.setattr(transport, "_launch_dedicated_chrome", lambda: launches.append("initial"))
    monkeypatch.setattr(vps_extension_launcher, "launch_vps_phase15_browser", lambda: launches.append("replenish"))
    fetcher = transport.BrowserNativeExactFetcher(
        navigator_factory=Navigator,
        chrome_launcher=lambda: launches.append("starter"),
        clock=lambda: NOW,
    )
    outcomes = [fetcher.fetch(REQUEST) for _ in range(4)]

    assert all(outcome.evidence is not None for outcome in outcomes)
    assert launches == ["starter", "starter", "starter", "starter"]


def test_transport_failure_logs_types_and_locations_but_never_secret_text(monkeypatch) -> None:
    from hh_retrieval import browser_exact_transport as transport
    from hh_retrieval.phase15_browser_spike import BrowserSpikeTransportError

    secrets = ("SECRET_EXCEPTION", "SECRET_CAUSE", "SECRET_URL", "SECRET_HTML")

    class Navigator:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return None
        def capture_exact(self, _url):
            cause = OSError(secrets[1])
            raise BrowserSpikeTransportError(secrets[0]) from cause

    monkeypatch.setattr(transport, "require_browser_spike_local", lambda: None)
    stream = io.StringIO()
    fetcher = transport.BrowserNativeExactFetcher(
        navigator_factory=Navigator,
        chrome_launcher=lambda: None,
    )
    with contextlib.redirect_stderr(stream):
        outcome = fetcher.fetch(REQUEST)
    output = stream.getvalue()
    assert outcome.failure is FailureKind.TRANSPORT_BROWSER_FAILED
    assert '"stage": "capture_wait"' in output
    assert "BrowserSpikeTransportError" in output and "OSError" in output
    assert all(secret not in output for secret in secrets)
    assert output.count('"event":') == 2


@pytest.mark.parametrize(
    "failed_stage", ["navigator_start", "browser_launch", "capture_wait", "navigator_stop", "parse_capture"]
)
def test_unexpected_failure_emits_one_terminal_event_and_propagates(monkeypatch, failed_stage) -> None:
    from hh_retrieval import browser_exact_transport as transport

    class UnprintableError(ValueError):
        def __str__(self):
            raise RuntimeError("SECRET_UNEXPECTED_FORMATTER")

    failure = UnprintableError("SECRET_UNEXPECTED_HTML")
    cause = RuntimeError("SECRET_UNEXPECTED_CAUSE")

    def fail_at(stage):
        if stage == failed_stage:
            raise failure from cause

    class Navigator:
        def __enter__(self):
            fail_at("navigator_start")
            return self

        def __exit__(self, *_args):
            fail_at("navigator_stop")

        def capture_exact(self, _url):
            fail_at("capture_wait")
            return BrowserCapture(200, REQUEST.exact_url, _exact_html(rendered_markers=()))

        def safe_diagnostics(self):
            return {"controller_counts": {"command_polls": 1, "private_field": 5}}

    def parse(*_args, **_kwargs):
        fail_at("parse_capture")

    monkeypatch.setattr(transport, "require_browser_spike_local", lambda: None)
    monkeypatch.setattr(transport, "_parse_browser_exact_capture", parse)
    fetcher = transport.BrowserNativeExactFetcher(
        navigator_factory=Navigator, chrome_launcher=lambda: fail_at("browser_launch")
    )
    stream = io.StringIO()
    with contextlib.redirect_stderr(stream), pytest.raises(ValueError) as caught:
        fetcher.fetch(REQUEST)
    assert caught.value is failure
    assert caught.value.__cause__ is cause
    output = stream.getvalue()
    assert "SECRET_UNEXPECTED" not in output
    events = [json.loads(line.split("=", 1)[1]) for line in output.splitlines()]
    assert [event["event"] for event in events] == ["fetch_begin", "fetch_end"]
    end = events[-1]
    assert end["stage"] == failed_stage
    assert end["reason"] == "UNEXPECTED_EXCEPTION"
    assert end["controller_counts"] == ({} if failed_stage == "navigator_start" else {"command_polls": 1})


def test_fetch_end_distinguishes_no_poll_and_navigation_timeout(monkeypatch) -> None:
    from hh_retrieval import browser_exact_transport as transport
    from hh_retrieval.phase15_browser_spike import BrowserSpikeTransportError

    class Navigator:
        def __init__(self, counts):
            self.counts = counts
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return None
        def capture_exact(self, _url):
            raise BrowserSpikeTransportError("Browser-native capture timed out.")
        def safe_diagnostics(self):
            return {"controller_counts": self.counts}

    monkeypatch.setattr(transport, "require_browser_spike_local", lambda: None)
    for counts, expected in (
        ({"command_polls": 0, "navigation_issued": 0}, "CAPTURE_TIMEOUT"),
        ({"command_polls": 1, "navigation_issued": 1}, "CAPTURE_TIMEOUT"),
    ):
        stream = io.StringIO()
        fetcher = transport.BrowserNativeExactFetcher(
            navigator_factory=lambda: Navigator(counts), chrome_launcher=lambda: None
        )
        with contextlib.redirect_stderr(stream):
            fetcher.fetch(REQUEST)
        end = json.loads(stream.getvalue().splitlines()[-1].split("=", 1)[1])
        assert end["reason"] == expected
        assert end["controller_counts"]["command_polls"] == counts["command_polls"]
        assert end["controller_counts"]["navigation_issued"] == counts["navigation_issued"]


def test_fetch_end_classifies_loopback_origin_and_rejected_capture(monkeypatch) -> None:
    from hh_retrieval import browser_exact_transport as transport
    from hh_retrieval import phase15_extension_spike

    monkeypatch.setattr(transport, "require_browser_spike_local", lambda: None)
    def unavailable_server(*_args, **_kwargs):
        raise OSError("SECRET_LOOPBACK_BIND")
    monkeypatch.setattr(phase15_extension_spike, "ThreadingHTTPServer", unavailable_server)
    stream = io.StringIO()
    fetcher = transport.BrowserNativeExactFetcher(
        navigator_factory=transport.BrowserNativeExactNavigator,
        chrome_launcher=lambda: None,
    )
    with contextlib.redirect_stderr(stream):
        fetcher.fetch(REQUEST)
    record = json.loads(stream.getvalue().splitlines()[-1].split("=", 1)[1])
    assert record["reason"] == "LOOPBACK_PORT_BUSY"
    assert any(
        item["basename"] == "phase15_extension_spike.py"
        for item in record["exception_chain"]
    )
    assert "SECRET_LOOPBACK_BIND" not in stream.getvalue()


def test_fetch_success_logs_sanitized_capture_counters_and_returns_parsed_evidence(monkeypatch) -> None:
    from hh_retrieval import browser_exact_transport as transport

    class Navigator:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return None
        def capture_exact(self, _url):
            return BrowserCapture(200, REQUEST.exact_url, _exact_html(rendered_markers=()))
        def safe_diagnostics(self):
            return {"controller_counts": {
                "command_polls": 1, "navigation_issued": 0, "capture_received": 1,
                "capture_accepted": 1, "capture_rejected": 0, "capture_submitted": 1,
                "secret_key": 777,
            }}

    monkeypatch.setattr(transport, "require_browser_spike_local", lambda: None)
    stream = io.StringIO()
    fetcher = transport.BrowserNativeExactFetcher(navigator_factory=Navigator, chrome_launcher=lambda: None)
    with contextlib.redirect_stderr(stream):
        outcome = fetcher.fetch(REQUEST)
    record = json.loads(stream.getvalue().splitlines()[-1].split("=", 1)[1])
    assert outcome.evidence is not None and outcome.evidence.title == "IT Project Manager"
    assert record["reason"] == "CAPTURE_ACCEPTED"
    assert "secret_key" not in record["controller_counts"]
