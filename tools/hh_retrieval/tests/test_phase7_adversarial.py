from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError

import pytest

from hh_retrieval import phase3
from hh_retrieval.bootstrap import SessionInputError, parse_session_input
from hh_retrieval.completion import (
    derive_control_audit_completion,
    derive_precision_matrix_completion,
    derive_query_completion,
    derive_scope_completion,
)
from hh_retrieval.contracts import (
    ControlAuditCompletion,
    FailureKind,
    PageCompletion,
    ParsedSearchPage,
    PartitionCompletion,
    PrecisionMatrixCompletion,
    RawVacancyCard,
    ScopeCompletion,
    SearchRequest,
)
from hh_retrieval.phase3 import (
    Phase3InputError,
    TransportAClient,
    TransportAFetchOutcome,
)
from hh_retrieval.phase5 import SQLiteRetrievalStore, StoreIntegrityError
from hh_retrieval.phase6 import ConvergenceReason, PartitionConvergenceRunner
from hh_retrieval.runtime import (
    CI_ENV_KEYS,
    LiveNetworkDenied,
    RuntimePolicy,
    require_live_hh_allowed,
)

BASE_URL = "https://hh.ru/vacancies/project_manager?area=1&order_by=publication_time"
T0 = datetime(2026, 8, 21, 15, 0, tzinfo=timezone.utc)


class SequenceFetcher:
    def __init__(
        self,
        pages: list[
            tuple[int, tuple[tuple[str, datetime | None, str, str], ...], FailureKind | None]
        ],
    ) -> None:
        self.pages = list(pages)
        self.requests: list[SearchRequest] = []

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        self.requests.append(request)
        if not self.pages:
            raise AssertionError("unexpected fetch")
        expected_page, page_records, failure = self.pages.pop(0)
        assert request.page_index == expected_page
        if failure is not None:
            page = ParsedSearchPage(
                request=request,
                cards=(),
                completion=PageCompletion.FAILED,
                failure=failure,
            )
        else:
            cards = tuple(
                RawVacancyCard(
                    vacancy_id=vacancy_id,
                    title=title,
                    company_name=company_name,
                    company_id="42",
                    area="Москва",
                    exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
                    work_format="ON_SITE",
                    salary=None,
                    published_at=published_at,
                    updated_at=None,
                    retrieved_at=T0,
                    source_query_ids=(request.query_id,),
                    transport="transport_a",
                )
                for vacancy_id, published_at, title, company_name in page_records
            )
            page = ParsedSearchPage(
                request=request,
                cards=cards,
                completion=PageCompletion.OK,
                failure=None,
            )
        return TransportAFetchOutcome(page=page, attempts=1)


class CountingHTTPErrorOpener:
    def __init__(self, status: int) -> None:
        self.status = status
        self.calls = 0

    def open(self, request, *, timeout: float):
        del timeout
        self.calls += 1
        raise HTTPError(request.full_url, self.status, "blocked", {}, io.BytesIO(b""))


class FakeResponse:
    def __init__(self, *, status: int, url: str, body: bytes) -> None:
        self.status = status
        self._url = url
        self._body = body
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        return self._body if size < 0 else self._body[:size]

    def geturl(self) -> str:
        return self._url

    def close(self) -> None:
        self.closed = True


class CaptchaOpener:
    def __init__(self) -> None:
        self.calls = 0

    def open(self, request, *, timeout: float) -> FakeResponse:
        del timeout
        self.calls += 1
        return FakeResponse(
            status=200,
            url=request.full_url,
            body=b"<html><body>captcha_key security check</body></html>",
        )


def rec(
    vacancy_id: str,
    minute: int,
    *,
    title: str | None = None,
    company_name: str = "Example",
) -> tuple[str, datetime, str, str]:
    return (
        vacancy_id,
        T0 - timedelta(minutes=minute),
        title or f"PM {vacancy_id}",
        company_name,
    )


def stable() -> list[
    tuple[int, tuple[tuple[str, datetime | None, str, str], ...], FailureKind | None]
]:
    return [
        (0, (rec("6", 0), rec("5", 1)), None),
        (1, (), None),
    ]


def empty() -> list[
    tuple[int, tuple[tuple[str, datetime | None, str, str], ...], FailureKind | None]
]:
    return [(0, (), None), (1, (), None)]


def changed() -> list[
    tuple[int, tuple[tuple[str, datetime | None, str, str], ...], FailureKind | None]
]:
    return [
        (0, (rec("7", 0), rec("6", 1)), None),
        (1, (), None),
    ]


def make_convergence_runner(
    tmp_path: Path,
    fetcher: SequenceFetcher,
    *,
    store: SQLiteRetrievalStore | None = None,
) -> tuple[PartitionConvergenceRunner, SQLiteRetrievalStore]:
    actual_store = store or SQLiteRetrievalStore(tmp_path / "phase7.sqlite3")
    return (
        PartitionConvergenceRunner(
            fetcher=fetcher,
            store=actual_store,
            sleeper=lambda _seconds: None,
        ),
        actual_store,
    )


def run_convergence(
    tmp_path: Path,
    fetcher: SequenceFetcher,
    *,
    store: SQLiteRetrievalStore | None = None,
    scope_revision: str = "scope-v1",
):
    runner, actual_store = make_convergence_runner(tmp_path, fetcher, store=store)
    result = runner.run(
        run_id="phase7-run",
        scope_revision=scope_revision,
        query_id="q1",
        partition_id="moscow",
        base_url=BASE_URL,
        sorting="publication_time_desc",
        max_page=1,
    )
    return result, actual_store


def local_live_policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def clear_ci_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in CI_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize(
    "payload",
    [
        "curl 'https://hh.ru@evil.example/vacancies/project_manager' -H 'Cookie: hhtoken=secret'",
        "curl 'https://hh.ru/vacancies/project_manager' --url 'https://evil.example/' -H 'Cookie: hhtoken=secret'",
    ],
)
def test_malformed_curl_or_host_injection_is_rejected(payload: str) -> None:
    with pytest.raises(SessionInputError, match="HH host|allowed"):
        parse_session_input(payload)


def test_transport_request_host_injection_is_rejected_before_opener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_ci_env(monkeypatch)
    opener = CountingHTTPErrorOpener(403)
    material = parse_session_input("hhtoken=secret; hhuid=local")
    client = TransportAClient(material, policy=local_live_policy(), opener=opener)

    with pytest.raises(Phase3InputError, match="allowed HH search surface"):
        client.fetch(
            SearchRequest(
                query_id="q1",
                partition_id="moscow",
                url="https://evil.example/vacancies/project_manager?area=1",
                page_index=0,
            )
        )

    assert opener.calls == 0


def test_unexpected_exception_path_does_not_echo_secret_or_personal_data(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "HHTOKEN_ULTRA_SECRET_123"
    personal = "roman.private@example.com"
    monkeypatch.setattr(phase3, "_load_local_secret", lambda **_kwargs: "hhtoken=x")

    def explode(*_args, **_kwargs):
        raise RuntimeError(f"Cookie: hhtoken={secret}; email={personal}")

    monkeypatch.setattr(phase3, "run_transport_a_smoke", explode)

    code = phase3.main(["--url", BASE_URL])
    captured = capsys.readouterr()

    assert code == 1
    assert "UNEXPECTED_ERROR" in captured.err
    assert secret not in captured.err
    assert personal not in captured.err
    assert secret not in captured.out
    assert personal not in captured.out


def test_phase6_safe_result_does_not_echo_card_personal_or_payload_fields(tmp_path: Path) -> None:
    personal = "roman.private@example.com"
    private_company = "PRIVATE_PERSON_MARKER_ABC"
    payload = [
        (0, (rec("6", 0, title=personal, company_name=private_company),), None),
        (1, (), None),
    ]
    fetcher = SequenceFetcher(payload + payload + payload)

    result, _store = run_convergence(tmp_path, fetcher)
    rendered = json.dumps(result.as_dict(), ensure_ascii=False, default=str)

    assert result.completion is PartitionCompletion.COMPLETE
    assert personal not in rendered
    assert private_company not in rendered
    assert "https://hh.ru/vacancy/6" not in rendered


@pytest.mark.parametrize("ci_key", CI_ENV_KEYS)
def test_every_known_ci_surface_blocks_live_hh_even_with_all_runtime_flags(ci_key: str) -> None:
    with pytest.raises(LiveNetworkDenied, match="CI/cloud"):
        require_live_hh_allowed(local_live_policy(), environ={ci_key: "1"})


def test_false_empty_cannot_survive_full_reread(tmp_path: Path) -> None:
    fetcher = SequenceFetcher(empty() + stable())

    result, _store = run_convergence(tmp_path, fetcher)

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.reason is ConvergenceReason.STALE_EMPTY_BOUNDARY
    assert result.complete is False


def test_missing_mandatory_partition_propagates_to_declared_scope_incomplete() -> None:
    query = derive_query_completion(
        {"moscow": PartitionCompletion.COMPLETE},
        {"moscow", "russia_remote"},
    )
    precision = derive_precision_matrix_completion({"q1": query}, {"q1"})
    control = derive_control_audit_completion(
        {"control": PartitionCompletion.COMPLETE},
        {"control"},
    )
    scope = derive_scope_completion(precision, control)

    assert query.value == "QUERY_INCOMPLETE"
    assert precision is PrecisionMatrixCompletion.INCOMPLETE
    assert control is ControlAuditCompletion.COMPLETE
    assert scope is ScopeCompletion.INCOMPLETE


def test_scope_revision_change_after_convergence_failure_cannot_reuse_failed_identity(
    tmp_path: Path,
) -> None:
    first_fetcher = SequenceFetcher(stable() + changed())
    first, store = run_convergence(tmp_path, first_fetcher)

    assert first.failure is FailureKind.CONVERGENCE_FAILED
    assert first.completion is PartitionCompletion.INCOMPLETE

    second_fetcher = SequenceFetcher([])
    runner, _store = make_convergence_runner(tmp_path, second_fetcher, store=store)

    with pytest.raises(StoreIntegrityError, match="fingerprint"):
        runner.run(
            run_id="phase7-run",
            scope_revision="scope-v2",
            query_id="q1",
            partition_id="moscow",
            base_url=BASE_URL,
            sorting="publication_time_desc",
            max_page=1,
        )

    assert second_fetcher.requests == []


def test_convergence_failure_cannot_promote_to_partition_complete(tmp_path: Path) -> None:
    fetcher = SequenceFetcher(stable() + changed())

    result, _store = run_convergence(tmp_path, fetcher)

    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.reason is ConvergenceReason.PAGE_BOUNDARY_DRIFT
    assert result.complete is False


@pytest.mark.parametrize(
    ("status", "expected_failure"),
    [
        (403, FailureKind.SESSION_CHALLENGED),
        (429, FailureKind.RATE_LIMITED),
    ],
)
def test_protection_http_signal_opens_circuit_and_blocks_repeated_request(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    expected_failure: FailureKind,
) -> None:
    clear_ci_env(monkeypatch)
    opener = CountingHTTPErrorOpener(status)
    material = parse_session_input("hhtoken=secret; hhuid=local")
    client = TransportAClient(material, policy=local_live_policy(), opener=opener)
    request = SearchRequest(
        query_id="q1",
        partition_id="moscow",
        url=BASE_URL,
        page_index=0,
    )

    first = client.fetch(request)
    second = client.fetch(request)

    assert first.page.failure is expected_failure
    assert client.circuit.is_open is True
    assert client.circuit.failure is expected_failure
    assert second.page.failure is FailureKind.CIRCUIT_OPEN
    assert second.attempts == 0
    assert opener.calls == 1


def test_captcha_marker_opens_circuit_and_blocks_repeated_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_ci_env(monkeypatch)
    opener = CaptchaOpener()
    material = parse_session_input("hhtoken=secret; hhuid=local")
    client = TransportAClient(material, policy=local_live_policy(), opener=opener)
    request = SearchRequest(
        query_id="q1",
        partition_id="moscow",
        url=BASE_URL,
        page_index=0,
    )

    first = client.fetch(request)
    second = client.fetch(request)

    assert first.page.failure is FailureKind.SESSION_CHALLENGED
    assert client.circuit.is_open is True
    assert second.page.failure is FailureKind.CIRCUIT_OPEN
    assert second.attempts == 0
    assert opener.calls == 1
