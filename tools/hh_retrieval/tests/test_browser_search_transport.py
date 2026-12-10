from __future__ import annotations

from dataclasses import dataclass

import hh_retrieval.browser_search_transport as browser
from hh_retrieval.contracts import FailureKind, PageCompletion, ParsedSearchPage, SearchRequest
from hh_retrieval.phase3 import TransportAFetchOutcome


def _request(page: int = 0) -> SearchRequest:
    suffix = "" if page == 0 else f"&page={page}"
    return SearchRequest(
        query_id="q",
        partition_id="p",
        url=(
            "https://hh.ru/search/vacancy?text=project&area=113&"
            f"order_by=publication_time&items_on_page=50{suffix}"
        ),
        page_index=page,
    )


def _outcome(request: SearchRequest, failure: FailureKind | None) -> TransportAFetchOutcome:
    page = ParsedSearchPage(
        request=request,
        cards=(),
        completion=PageCompletion.OK if failure is None else PageCompletion.FAILED,
        failure=failure,
    )
    return TransportAFetchOutcome(page, 1)


class _Primary:
    def __init__(self) -> None:
        self.calls = 0

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        self.calls += 1
        return _outcome(request, FailureKind.SESSION_CHALLENGED)


class _Fallback:
    def __init__(self) -> None:
        self.calls = 0
        self.closed = False

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        self.calls += 1
        return _outcome(request, None)

    def close(self) -> None:
        self.closed = True


def test_session_challenge_switches_to_browser_once_and_stays_sticky() -> None:
    primary = _Primary()
    fallback = _Fallback()
    fetcher = browser.HybridSearchFetcher(primary, fallback_factory=lambda: fallback)

    first = fetcher.fetch(_request(5))
    second = fetcher.fetch(_request(6))
    fetcher.close()

    assert first.page.completion is PageCompletion.OK
    assert second.page.completion is PageCompletion.OK
    assert primary.calls == 1
    assert fallback.calls == 2
    assert fetcher.browser_active is True
    assert fallback.closed is True


def test_non_challenge_failure_does_not_activate_browser() -> None:
    class RateLimited:
        def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
            return _outcome(request, FailureKind.RATE_LIMITED)

    created = {"count": 0}

    def fallback_factory():
        created["count"] += 1
        return _Fallback()

    fetcher = browser.HybridSearchFetcher(RateLimited(), fallback_factory=fallback_factory)
    result = fetcher.fetch(_request())

    assert result.page.failure is FailureKind.RATE_LIMITED
    assert fetcher.browser_active is False
    assert created["count"] == 0


@dataclass
class _Capture:
    status_code: int
    final_url: str
    html: str


class _Navigator:
    def __init__(self) -> None:
        self.entered = 0
        self.exited = 0

    def __enter__(self):
        self.entered += 1
        return self

    def __exit__(self, *_args):
        self.exited += 1

    def capture(self, url: str) -> _Capture:
        return _Capture(200, url, "<html>browser-search</html>")


def test_browser_fetcher_reuses_canonical_search_parser_without_persisting_html(monkeypatch) -> None:
    navigator = _Navigator()
    launches = {"count": 0}
    observed: dict[str, object] = {}

    monkeypatch.setattr(browser, "require_browser_spike_local", lambda: None)

    def fake_parse(response, *, transport: str):
        observed["body"] = response.body
        observed["transport"] = transport
        return ParsedSearchPage(
            request=response.request,
            cards=(),
            completion=PageCompletion.OK,
            failure=None,
        )

    monkeypatch.setattr(browser, "parse_search_response", fake_parse)
    fetcher = browser.BrowserNativeSearchFetcher(
        navigator_factory=lambda: navigator,
        chrome_launcher=lambda: launches.__setitem__("count", launches["count"] + 1),
    )

    result = fetcher.fetch(_request(5))
    fetcher.close()

    assert result.page.completion is PageCompletion.OK
    assert observed == {"body": "<html>browser-search</html>", "transport": "transport_b"}
    assert launches["count"] == 1
    assert navigator.entered == 1
    assert navigator.exited == 1


def test_opted_in_persistent_search_replenishes_starter_before_each_later_capture(monkeypatch) -> None:
    class ConsumingNavigator(_Navigator):
        available = False

        def capture(self, url: str) -> _Capture:
            if not self.available:
                raise browser.BrowserSpikeTransportError("starter missing")
            self.available = False
            return super().capture(url)

    navigator = ConsumingNavigator()
    launches: list[str] = []
    launch_count = 0

    def launch_starter() -> None:
        nonlocal launch_count
        launch_count += 1
        launches.append("starter")
        navigator.available = True

    monkeypatch.setattr(browser, "require_browser_spike_local", lambda: None)
    monkeypatch.setattr(browser, "parse_search_response", lambda response, *, transport: ParsedSearchPage(
        request=response.request, cards=(), completion=PageCompletion.OK, failure=None
    ))
    monkeypatch.setenv("JOB_SEARCH_OS_AUTHORIZED_VPS_CHROMIUM", "1")
    monkeypatch.setattr(browser, "_launch_vps_starter_for_next_capture", launch_starter)
    fetcher = browser.BrowserNativeSearchFetcher(
        navigator_factory=lambda: navigator, chrome_launcher=launch_starter
    )

    results = [fetcher.fetch(_request(index)) for index in range(4)]
    fetcher.close()

    assert [result.page.completion for result in results] == [PageCompletion.OK] * 4
    assert launches == ["starter"] * 4
    assert navigator.entered == 1
    assert navigator.exited == 1

    navigator.available = False
    launch_count = 0
    launches.clear()
    fetcher = browser.BrowserNativeSearchFetcher(
        navigator_factory=lambda: navigator,
        chrome_launcher=lambda: setattr(navigator, "available", True),
    )
    fetcher.fetch(_request(0))
    monkeypatch.setattr(browser, "_launch_vps_starter_for_next_capture", lambda: None)
    failed = fetcher.fetch(_request(1))
    fetcher.close()
    assert failed.page.failure is FailureKind.TRANSPORT_BROWSER_FAILED


def test_unset_vps_optin_does_not_replenish_legacy_search_browser(monkeypatch) -> None:
    navigator = _Navigator()
    launches: list[str] = []
    monkeypatch.setattr(browser, "require_browser_spike_local", lambda: None)
    monkeypatch.setattr(browser, "parse_search_response", lambda response, *, transport: ParsedSearchPage(
        request=response.request, cards=(), completion=PageCompletion.OK, failure=None
    ))
    monkeypatch.setattr(browser, "_launch_vps_starter_for_next_capture", lambda: launches.append("starter"))
    fetcher = browser.BrowserNativeSearchFetcher(
        navigator_factory=lambda: navigator, chrome_launcher=lambda: launches.append("initial")
    )
    fetcher.fetch(_request(0))
    fetcher.close()
    assert launches == ["initial"]
