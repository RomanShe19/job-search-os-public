from __future__ import annotations

from pathlib import Path

import pytest

from hh_retrieval import operational_runtime
from hh_retrieval.contracts import FailureKind, PageCompletion, ParsedSearchPage, SearchRequest
from hh_retrieval.operational_runtime import CanonicalPartition, OperationalRuntimeError, run_retrieval
from hh_retrieval.phase3 import TransportAFetchOutcome
from hh_retrieval.phase5 import SQLiteRetrievalStore

BASE_URL = (
    "https://hh.ru/search/vacancy?text=project&area=113&work_format=REMOTE&"
    "order_by=publication_time&search_period=30&items_on_page=50"
)
PARTITION = CanonicalPartition("q-browser", "russia_remote", BASE_URL, 0)


def _outcome(request: SearchRequest, failure: FailureKind | None) -> TransportAFetchOutcome:
    return TransportAFetchOutcome(
        ParsedSearchPage(
            request=request,
            cards=(),
            completion=PageCompletion.OK if failure is None else PageCompletion.FAILED,
            failure=failure,
        ),
        1,
    )


@pytest.mark.parametrize("vps_opted_in", [False, True])
def test_operational_search_uses_browser_from_first_page(tmp_path: Path, monkeypatch, vps_opted_in) -> None:
    holder: dict[str, object] = {}

    def forbidden_session():
        pytest.fail("operational search must not load a direct HTTP session")

    monkeypatch.setattr(operational_runtime, "vps_chromium_opted_in", lambda: vps_opted_in)
    monkeypatch.setattr(operational_runtime, "load_session_material", forbidden_session)

    class Browser:
        def __init__(self) -> None:
            self.calls = 0
            self.closed = False
            holder["browser"] = self

        def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
            self.calls += 1
            return _outcome(request, None)

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(operational_runtime, "BrowserNativeSearchFetcher", Browser)
    store = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite3")
    run_retrieval(
        store,
        (PARTITION,),
        run_id="run-browser-success",
        scope_revision="scope-browser",
        window=None,
        sleep=lambda _seconds: None,
    )

    checkpoint = store.load_checkpoint(
        run_id="run-browser-success",
        query_id=PARTITION.query_id,
        partition_id=PARTITION.partition_id,
    )
    assert checkpoint is not None
    assert checkpoint.last_completed_page == 0
    assert holder["browser"].calls == 1
    assert holder["browser"].closed is True


def test_browser_challenge_remains_fail_closed_and_does_not_commit(tmp_path: Path, monkeypatch) -> None:
    class Browser:
        def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
            return _outcome(request, FailureKind.SESSION_CHALLENGED)

        def close(self) -> None:
            return None

    monkeypatch.setattr(operational_runtime, "BrowserNativeSearchFetcher", Browser)
    store = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite3")
    with pytest.raises(OperationalRuntimeError) as exc_info:
        run_retrieval(
            store,
            (PARTITION,),
            run_id="run-browser-challenged",
            scope_revision="scope-browser",
            window=None,
            sleep=lambda _seconds: None,
        )

    assert exc_info.value.failure is FailureKind.SESSION_CHALLENGED
    assert (
        store.load_checkpoint(
            run_id="run-browser-challenged",
            query_id=PARTITION.query_id,
            partition_id=PARTITION.partition_id,
        )
        is None
    )
