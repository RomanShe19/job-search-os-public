from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request

import pytest

from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import (
    ExactVacancyRequest,
    ExactVacancyStatus,
    GroundTruthLabel,
    GroundTruthOrigin,
    Phase10ExactFetcher,
    Phase10GroundTruthStore,
    Phase10InputError,
    Phase10SafeState,
    build_manual_evidence,
    fetch_and_store_evidence,
    record_ground_truth_judgment,
    write_safe_report,
)
from hh_retrieval.runtime import RuntimePolicy


NOW = datetime(2026, 8, 22, 18, 0, tzinfo=UTC)


class FakeResponse:
    def __init__(self, *, status: int, url: str, body: bytes, read_error: BaseException | None = None) -> None:
        self.status = status
        self._url = url
        self._body = io.BytesIO(body)
        self._read_error = read_error
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if self._read_error is not None:
            raise self._read_error
        return self._body.read(size)

    def geturl(self) -> str:
        return self._url

    def close(self) -> None:
        self.closed = True


class QueueOpener:
    def __init__(self, *outcomes: FakeResponse | BaseException) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[Request, float]] = []

    def open(self, request: Request, *, timeout: float) -> FakeResponse:
        self.calls.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def live_policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def material():
    return parse_session_input("Cookie: hhtoken=private-token; _xsrf=private-xsrf")


def exact_url(vacancy_id: str = "123") -> str:
    return f"https://hh.ru/vacancy/{vacancy_id}"


def jsonld_html(*, vacancy_id: str = "123", description: str = "JD") -> bytes:
    payload = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "identifier": {"value": vacancy_id},
        "title": "Project Manager",
        "description": description,
        "hiringOrganization": {"name": "Example"},
    }
    return (
        '<script type="application/ld+json">'
        + json.dumps(payload, ensure_ascii=False)
        + "</script>"
    ).encode()


def test_exact_request_rejects_cross_host_userinfo_query_fragment_and_nondefault_port() -> None:
    bad_urls = [
        "https://evil.example/vacancy/123",
        "https://user:pass@hh.ru/vacancy/123",
        "https://hh.ru:444/vacancy/123",
        "https://hh.ru/vacancy/123?redirect=https://evil.example",
        "https://hh.ru/vacancy/123#fragment",
        "http://hh.ru/vacancy/123",
        "https://hh.ru/vacancy/124",
    ]
    for url in bad_urls:
        with pytest.raises(Phase10InputError):
            ExactVacancyRequest(vacancy_id="123", exact_url=url)


def test_leading_zero_and_noncanonical_vacancy_identity_are_rejected() -> None:
    for vacancy_id in ("00123", "0", "-1", "abc", "123/../../account"):
        with pytest.raises(Phase10InputError):
            ExactVacancyRequest(vacancy_id=vacancy_id, exact_url=exact_url(vacancy_id))


def test_final_url_identity_drift_fails_closed(tmp_path: Path) -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=exact_url("124"), body=jsonld_html(vacancy_id="124"))
    )
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url("123")),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )
    assert report.state is Phase10SafeState.FETCH_FAILED
    assert report.failure == FailureKind.TRANSPORT_HTTP_FAILED.value


def test_jsonld_identifier_mismatch_is_parse_drift(tmp_path: Path) -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=exact_url("123"), body=jsonld_html(vacancy_id="999"))
    )
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url("123")),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )
    assert report.failure == FailureKind.PARSE_DRIFT.value
    assert report.vacancy_status == ExactVacancyStatus.UNRESOLVED.value


def test_conflicting_exact_candidates_are_parse_drift_not_first_match_wins(tmp_path: Path) -> None:
    first = json.loads(jsonld_html().decode().split(">", 1)[1].split("<", 1)[0])
    second = dict(first)
    second["title"] = "Completely different title"
    body = (
        '<script type="application/ld+json">'
        + json.dumps(first)
        + "</script>"
        + '<script type="application/ld+json">'
        + json.dumps(second)
        + "</script>"
    ).encode()
    opener = QueueOpener(FakeResponse(status=200, url=exact_url(), body=body))
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url()),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )
    assert report.failure == FailureKind.PARSE_DRIFT.value


def test_read_oserror_uses_bounded_retry_and_never_leaks_exception_text(tmp_path: Path) -> None:
    opener = QueueOpener(
        FakeResponse(
            status=200,
            url=exact_url(),
            body=b"",
            read_error=OSError("Cookie: hhtoken=read-secret"),
        ),
        FakeResponse(status=200, url=exact_url(), body=jsonld_html()),
    )
    sleeps: list[float] = []
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=sleeps.append, clock=lambda: NOW
    )
    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url()),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )
    assert report.state is Phase10SafeState.EVIDENCE_READY
    assert report.attempts == 2
    assert sleeps == [2.0]
    assert "read-secret" not in json.dumps(report.as_dict())


def test_repeated_read_oserror_is_bounded_transport_failure(tmp_path: Path) -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=exact_url(), body=b"", read_error=OSError("secret-one")),
        FakeResponse(status=200, url=exact_url(), body=b"", read_error=OSError("secret-two")),
    )
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url()),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )
    assert report.state is Phase10SafeState.FETCH_FAILED
    assert report.failure == FailureKind.TRANSPORT_HTTP_FAILED.value
    assert report.attempts == 2
    assert "secret-one" not in json.dumps(report.as_dict())
    assert "secret-two" not in json.dumps(report.as_dict())


def test_visible_challenge_signal_cannot_coexist_with_exact_success(tmp_path: Path) -> None:
    body = (
        "<html><body>Подтвердите, что вы не робот</body>"
        + jsonld_html().decode()
        + "</html>"
    ).encode()
    opener = QueueOpener(FakeResponse(status=200, url=exact_url(), body=body))
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url()),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )
    assert report.failure == FailureKind.SESSION_CHALLENGED.value
    assert report.circuit_open is True


def test_benign_captcha_metadata_inside_structured_state_does_not_false_challenge(tmp_path: Path) -> None:
    state = {
        "vacancyView": {
            "vacancyId": "123",
            "name": "Project Manager",
            "company": {"visibleName": "Example"},
            "description": "JD",
            "links": {"desktop": exact_url()},
        },
        "captchaSid": "benign-internal-metadata",
    }
    body = (
        '<template id="HH-Lux-InitialState">'
        + json.dumps(state)
        + "</template>"
    ).encode()
    opener = QueueOpener(FakeResponse(status=200, url=exact_url(), body=body))
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url()),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )
    assert report.state is Phase10SafeState.EVIDENCE_READY
    assert report.circuit_open is False


def test_manual_payload_cannot_smuggle_account_or_session_fields() -> None:
    payload = {
        "schema_version": 1,
        "vacancy_id": "123",
        "exact_url": exact_url(),
        "title": "PM",
        "company_name": "Example",
        "description": "JD",
        "vacancy_status": "LIVE",
        "area": None,
        "work_format": None,
        "published_at": None,
        "updated_at": None,
        "session": "hhtoken=secret",
    }
    with pytest.raises(Phase10InputError):
        build_manual_evidence(payload, reviewed_at=NOW, ack_exact_source_reviewed=True)


def test_safe_report_refuses_overwrite_and_symlink(tmp_path: Path) -> None:
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    evidence = build_manual_evidence(
        {
            "schema_version": 1,
            "vacancy_id": "123",
            "exact_url": exact_url(),
            "title": "PM",
            "company_name": "Example",
            "description": "JD",
            "vacancy_status": "LIVE",
            "area": None,
            "work_format": None,
            "published_at": None,
            "updated_at": None,
        },
        reviewed_at=NOW,
        ack_exact_source_reviewed=True,
    )
    store.store_evidence(evidence)
    report = record_ground_truth_judgment(
        store=store,
        vacancy_id="123",
        evidence_digest=evidence.evidence_digest,
        origin=GroundTruthOrigin.CAPABILITY_SAMPLE,
        label=GroundTruthLabel.UNCERTAIN,
        reason_code="capability_probe",
        adjudicated_at=NOW,
    )
    output = tmp_path / "safe.json"
    write_safe_report(output, report)
    with pytest.raises(Phase10InputError, match="overwrite"):
        write_safe_report(output, report)

    target = tmp_path / "target.json"
    target.write_text("x", encoding="utf-8")
    symlink = tmp_path / "link.json"
    try:
        symlink.symlink_to(target)
    except OSError:
        pytest.skip("symlink unavailable")
    with pytest.raises(Phase10InputError, match="symbolic link"):
        write_safe_report(symlink, report)


def test_ground_truth_store_rejects_symlink_path(tmp_path: Path) -> None:
    target = tmp_path / "real.sqlite3"
    target.write_bytes(b"")
    symlink = tmp_path / "link.sqlite3"
    try:
        symlink.symlink_to(target)
    except OSError:
        pytest.skip("symlink unavailable")
    with pytest.raises(Phase10InputError, match="symbolic link"):
        Phase10GroundTruthStore(symlink)


def test_judgment_reason_code_and_origin_are_bounded(tmp_path: Path) -> None:
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    evidence = build_manual_evidence(
        {
            "schema_version": 1,
            "vacancy_id": "123",
            "exact_url": exact_url(),
            "title": "PM",
            "company_name": "Example",
            "description": "JD",
            "vacancy_status": "LIVE",
            "area": None,
            "work_format": None,
            "published_at": None,
            "updated_at": None,
        },
        reviewed_at=NOW,
        ack_exact_source_reviewed=True,
    )
    store.store_evidence(evidence)
    with pytest.raises(Phase10InputError):
        record_ground_truth_judgment(
            store=store,
            vacancy_id="123",
            evidence_digest=evidence.evidence_digest,
            origin=GroundTruthOrigin.L1_REJECT,
            label=GroundTruthLabel.IRRELEVANT,
            reason_code="../../READY/write",
            adjudicated_at=NOW,
        )


def test_report_never_contains_jd_title_company_url_or_raw_vacancy_id(tmp_path: Path) -> None:
    description = "Distinctive full JD secret-free public text marker 987654321"
    opener = QueueOpener(
        FakeResponse(status=200, url=exact_url(), body=jsonld_html(description=description))
    )
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url()),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )
    text = json.dumps(report.as_dict(), ensure_ascii=False)
    for forbidden in (
        "Project Manager",
        "Example",
        description,
        exact_url(),
        '"vacancy_id"',
        "private-token",
        "private-xsrf",
    ):
        assert forbidden not in text
