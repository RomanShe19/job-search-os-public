from __future__ import annotations

from types import SimpleNamespace

import hh_retrieval.browser_search_transport as transport
from hh_retrieval.contracts import FailureKind, PageCompletion, ParsedSearchPage, SearchRequest


REQUEST = SearchRequest(
    query_id="q-browser-settle",
    partition_id="russia_remote",
    url="https://hh.ru/search/vacancy?text=project&page=5",
    page_index=5,
)


def _page(failure: FailureKind | None) -> ParsedSearchPage:
    return ParsedSearchPage(
        request=REQUEST,
        cards=(),
        completion=PageCompletion.OK if failure is None else PageCompletion.FAILED,
        failure=failure,
    )


class FakeNavigator:
    def __init__(self, captures) -> None:
        self.captures = list(captures)
        self.urls: list[str] = []
        self.entered = False
        self.exited = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, *_args):
        self.exited = True

    def capture(self, url: str):
        self.urls.append(url)
        if not self.captures:
            raise AssertionError("unexpected browser capture")
        return self.captures.pop(0)


def test_http_200_visible_parser_challenge_gets_one_bounded_settle_recapture(monkeypatch) -> None:
    captures = [
        SimpleNamespace(
            status_code=200,
            final_url=REQUEST.url,
            html="<html><body>Подтвердите, что вы не робот</body></html>",
        ),
        SimpleNamespace(
            status_code=200,
            final_url=REQUEST.url,
            html="<html><body>settled</body></html>",
        ),
    ]
    navigator = FakeNavigator(captures)
    parsed = [_page(FailureKind.SESSION_CHALLENGED), _page(None)]
    sleeps: list[float] = []

    monkeypatch.setattr(transport, "require_browser_spike_local", lambda: None)
    monkeypatch.setattr(transport, "parse_search_response", lambda *_args, **_kwargs: parsed.pop(0))

    fetcher = transport.BrowserNativeSearchFetcher(
        navigator_factory=lambda: navigator,
        chrome_launcher=lambda: None,
        sleeper=sleeps.append,
        settle_retry_seconds=2.0,
    )
    outcome = fetcher.fetch(REQUEST)

    assert outcome.page.failure is None
    assert outcome.attempts == 2
    assert navigator.urls == [REQUEST.url, REQUEST.url]
    assert sleeps == [2.0]


def test_browser_http_403_is_not_recaptured(monkeypatch) -> None:
    navigator = FakeNavigator(
        [SimpleNamespace(status_code=403, final_url=REQUEST.url, html="challenge")]
    )
    sleeps: list[float] = []

    monkeypatch.setattr(transport, "require_browser_spike_local", lambda: None)
    monkeypatch.setattr(
        transport,
        "parse_search_response",
        lambda *_args, **_kwargs: _page(FailureKind.SESSION_CHALLENGED),
    )

    fetcher = transport.BrowserNativeSearchFetcher(
        navigator_factory=lambda: navigator,
        chrome_launcher=lambda: None,
        sleeper=sleeps.append,
        settle_retry_seconds=2.0,
    )
    outcome = fetcher.fetch(REQUEST)

    assert outcome.page.failure is FailureKind.SESSION_CHALLENGED
    assert outcome.attempts == 1
    assert navigator.urls == [REQUEST.url]
    assert sleeps == []
