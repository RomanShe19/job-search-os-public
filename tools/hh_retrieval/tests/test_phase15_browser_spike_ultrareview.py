from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase2 import MAX_RAW_HTML_BYTES
from hh_retrieval.phase10 import ExactVacancyRequest
from hh_retrieval.phase15 import Phase15Candidate
from hh_retrieval.phase15_browser_spike import (
    BROWSER_SPIKE_PASS,
    BROWSER_SPIKE_STOPPED,
    MAX_CDP_JSON_BYTES,
    BrowserCapture,
    BrowserPhase15Fetcher,
    BrowserSpikeInputError,
    BrowserSpikeSample,
    BrowserSpikeTransportError,
    ChromeCdpNavigator,
    _document_status,
    _validate_websocket_url,
    require_browser_spike_local,
    run_browser_spike,
)
from hh_retrieval.runtime import LiveNetworkDenied


NOW = datetime(2026, 8, 26, 14, 30, tzinfo=UTC)
INPUT_DIGEST = "sha256:" + "a" * 64


def candidate(vacancy_id: str) -> Phase15Candidate:
    return Phase15Candidate(
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title=f"Role {vacancy_id}",
        company_name="Example Co",
        retrieved_at=datetime(2026, 8, 25, 10, 0, tzinfo=UTC),
    )


def ready_profile_html() -> str:
    return (
        '<html><template id="HH-Lux-InitialState">'
        '{"applicantResumes":{"items":[]}}'
        "</template></html>"
    )


def exact_html(vacancy_id: str) -> str:
    return f'''<html><template id="HH-Lux-InitialState">{{
      "vacancyView": {{
        "vacancyId": "{vacancy_id}",
        "name": "Delivery Manager",
        "company": {{"visibleName": "Example Co"}},
        "description": "<p>Own delivery and integrations.</p>",
        "links": {{"desktop": "https://hh.ru/vacancy/{vacancy_id}"}},
        "archived": false,
        "closed": false
      }}
    }}</template></html>'''


class QueueNavigator:
    def __init__(self, captures: list[BrowserCapture]) -> None:
        self.captures = list(captures)
        self.urls: list[str] = []

    def capture(self, url: str) -> BrowserCapture:
        self.urls.append(url)
        if not self.captures:
            raise AssertionError("unexpected browser navigation")
        return self.captures.pop(0)


def test_browser_spike_runtime_is_local_only_and_denies_cloud_ci() -> None:
    require_browser_spike_local(environ={})

    with pytest.raises(LiveNetworkDenied, match="CI/cloud"):
        require_browser_spike_local(environ={"CI": "true"})
    with pytest.raises(LiveNetworkDenied, match="CI/cloud"):
        require_browser_spike_local(
            environ={"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}
        )
    with pytest.raises(LiveNetworkDenied, match="CI/cloud"):
        require_browser_spike_local(
            environ={"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"}
        )


def test_full_five_url_spike_passes_without_sensitive_safe_output() -> None:
    sample_candidates = tuple(candidate(str(value)) for value in range(201, 206))
    navigator = QueueNavigator(
        [
            BrowserCapture(
                status_code=200,
                final_url="https://hh.ru/applicant/profile/me",
                html=ready_profile_html(),
            ),
            *[
                BrowserCapture(
                    status_code=200,
                    final_url=item.exact_url,
                    html=exact_html(item.vacancy_id),
                )
                for item in sample_candidates
            ],
        ]
    )

    report = run_browser_spike(
        sample=BrowserSpikeSample(sample_candidates, control_count=2, unverified_count=3),
        input_digest=INPUT_DIGEST,
        navigator=navigator,
        clock=lambda: NOW,
        sleeper=lambda _seconds: None,
        inter_navigation_delay_seconds=2.0,
    )

    assert report.state == BROWSER_SPIKE_PASS
    assert report.attempted_count == 5
    assert report.terminal_count == 5
    assert report.live_count == 5
    assert report.unresolved_count == 0
    assert report.browser_navigation_count == 6
    assert report.progress_write_count == 0
    assert report.phase10_write_count == 0
    assert report.raw_html_persisted_count == 0

    safe = json.dumps(report.as_dict(), ensure_ascii=False)
    for item in sample_candidates:
        assert item.vacancy_id not in safe
        assert item.exact_url not in safe
        assert item.title not in safe
    assert "Example Co" not in safe
    assert "Own delivery" not in safe


def test_challenged_browser_session_stops_before_any_vacancy_navigation() -> None:
    sample_candidates = tuple(candidate(str(value)) for value in range(301, 306))
    navigator = QueueNavigator(
        [
            BrowserCapture(
                status_code=403,
                final_url="https://hh.ru/applicant/profile/me",
                html="<html><body>Подтвердите, что вы не робот</body></html>",
            )
        ]
    )

    report = run_browser_spike(
        sample=BrowserSpikeSample(sample_candidates, control_count=2, unverified_count=3),
        input_digest=INPUT_DIGEST,
        navigator=navigator,
        clock=lambda: NOW,
    )

    assert report.state == BROWSER_SPIKE_STOPPED
    assert report.attempted_count == 0
    assert report.browser_navigation_count == 1
    assert report.circuit_open is True
    assert report.circuit_failure == FailureKind.SESSION_CHALLENGED.value
    assert len(navigator.urls) == 1


def test_fetcher_turns_malformed_browser_capture_into_transport_failure() -> None:
    navigator = QueueNavigator(
        [
            BrowserCapture(
                status_code=200,
                final_url="https://example.com/vacancy/123",
                html=exact_html("123"),
            )
        ]
    )
    fetcher = BrowserPhase15Fetcher(navigator, clock=lambda: NOW)

    outcome = fetcher.fetch(ExactVacancyRequest("123", "https://hh.ru/vacancy/123"))

    assert outcome.evidence is None
    assert outcome.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert outcome.attempts == 1


def test_cdp_size_boundary_can_carry_any_html_the_phase_parser_accepts() -> None:
    assert MAX_CDP_JSON_BYTES > MAX_RAW_HTML_BYTES


def test_cdp_configuration_rejects_non_finite_timeout() -> None:
    with pytest.raises(BrowserSpikeInputError, match="timeout"):
        ChromeCdpNavigator(timeout_seconds=float("nan"))


def test_websocket_metadata_cannot_escape_loopback_or_expected_port() -> None:
    assert (
        _validate_websocket_url("ws://127.0.0.1:9222/devtools/page/abc", 9222)
        == "ws://127.0.0.1:9222/devtools/page/abc"
    )
    with pytest.raises(BrowserSpikeTransportError, match="non-loopback"):
        _validate_websocket_url("ws://10.0.0.5:9222/devtools/page/abc", 9222)
    with pytest.raises(BrowserSpikeTransportError, match="unexpected"):
        _validate_websocket_url("ws://127.0.0.1:9333/devtools/page/abc", 9222)


def test_document_status_prefers_navigation_loader() -> None:
    events = [
        {
            "method": "Network.responseReceived",
            "params": {
                "type": "Document",
                "loaderId": "old",
                "response": {"status": 302, "url": "https://hh.ru/account/login"},
            },
        },
        {
            "method": "Network.responseReceived",
            "params": {
                "type": "Document",
                "loaderId": "new",
                "response": {"status": 200, "url": "https://hh.ru/vacancy/123"},
            },
        },
    ]

    assert _document_status(events, loader_id="new", final_url="https://hh.ru/vacancy/123") == 200


def test_launcher_keeps_first_spike_visible_dedicated_and_loopback_only() -> None:
    tool_root = Path(__file__).resolve().parents[1]
    script = (tool_root / "scripts" / "phase15-browser-spike.ps1").read_text(encoding="utf-8")

    script.encode("ascii")
    assert "--remote-debugging-address=127.0.0.1" in script
    assert "--user-data-dir=$ProfilePath" in script
    assert "chrome-cdp-profile" in script
    assert "Test-DedicatedChromeProcess" in script
    assert "--headless" not in script
    assert "--remote-allow-origins=*" not in script
    assert "--disable-web-security" not in script


def test_launcher_dependency_probe_does_not_emit_expected_import_traceback() -> None:
    tool_root = Path(__file__).resolve().parents[1]
    script = (tool_root / "scripts" / "phase15-browser-spike.ps1").read_text(encoding="utf-8")

    assert "importlib.util.find_spec('websocket')" in script
    assert 'py -3.11 -c "import websocket"' not in script
    assert "2>$null" not in script


def test_launcher_process_ownership_handles_windows_quoted_profile_argument() -> None:
    tool_root = Path(__file__).resolve().parents[1]
    script = (tool_root / "scripts" / "phase15-browser-spike.ps1").read_text(encoding="utf-8")

    assert "$CommandLine.Contains($ProfileNeedle)" not in script
    assert "[regex]::Escape($ExpectedProfilePath)" in script
    assert r"--remote-debugging-address=127\.0\.0\.1" in script
    assert "--user-data-dir=" in script
    assert "--remote-debugging-port=" in script
