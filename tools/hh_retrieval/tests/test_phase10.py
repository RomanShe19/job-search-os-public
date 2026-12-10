from __future__ import annotations

import io
import json
import sqlite3
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import (
    ExactSourceKind,
    ExactVacancyRequest,
    ExactVacancyStatus,
    GroundTruthLabel,
    GroundTruthOrigin,
    Phase10ExactFetcher,
    Phase10GroundTruthStore,
    Phase10InputError,
    Phase10SafeState,
    Phase10StoreIntegrityError,
    build_manual_evidence,
    fetch_and_store_evidence,
    record_ground_truth_judgment,
)
from hh_retrieval.runtime import RuntimePolicy


NOW = datetime(2026, 8, 22, 17, 0, tzinfo=UTC)


class FakeResponse:
    def __init__(self, *, status: int, url: str, body: bytes) -> None:
        self.status = status
        self._url = url
        self._body = io.BytesIO(body)
        self.closed = False

    def read(self, size: int = -1) -> bytes:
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
        if not self.outcomes:
            raise AssertionError("unexpected extra HTTP request")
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
    return parse_session_input("Cookie: hhtoken=super-secret; _xsrf=also-secret")


def exact_url(vacancy_id: str = "123") -> str:
    return f"https://hh.ru/vacancy/{vacancy_id}"


def request(vacancy_id: str = "123") -> ExactVacancyRequest:
    return ExactVacancyRequest(vacancy_id=vacancy_id, exact_url=exact_url(vacancy_id))


def jsonld_html(
    *,
    vacancy_id: str = "123",
    title: str = "Delivery Manager",
    company: str = "Example Co",
    description: str = "<p>Own delivery and integrations.</p>",
) -> bytes:
    payload = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "identifier": {"@type": "PropertyValue", "value": vacancy_id},
        "title": title,
        "description": description,
        "hiringOrganization": {"@type": "Organization", "name": company},
        "jobLocation": {"address": {"addressLocality": "Москва"}},
        "datePosted": "2026-08-20T10:00:00+03:00",
    }
    return (
        '<html><script type="application/ld+json">'
        + json.dumps(payload, ensure_ascii=False)
        + "</script></html>"
    ).encode()


def initial_state_html(
    *,
    vacancy_id: str = "123",
    archived: bool = False,
    closed: bool = False,
    include_account_noise: bool = False,
) -> bytes:
    state: dict[str, object] = {
        "vacancyView": {
            "vacancyId": vacancy_id,
            "name": "Implementation Manager",
            "company": {"visibleName": "Example Co"},
            "description": "<p>Implement enterprise integrations.</p>",
            "area": {"name": "Москва"},
            "links": {"desktop": exact_url(vacancy_id)},
            "archived": archived,
            "closed": closed,
        }
    }
    if include_account_noise:
        state["applicant"] = {
            "email": "private@example.test",
            "session": "hhtoken=must-not-persist",
        }
    return (
        '<html><template id="HH-Lux-InitialState">'
        + json.dumps(state, ensure_ascii=False)
        + "</template></html>"
    ).encode()


def http_error(status: int, *, body: bytes = b"", location: str | None = None) -> HTTPError:
    headers = Message()
    if location is not None:
        headers["Location"] = location
    return HTTPError(exact_url(), status, "synthetic", headers, io.BytesIO(body))


def test_automated_jsonld_fetch_persists_allowlisted_full_jd_and_safe_report(tmp_path: Path) -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=exact_url(), body=jsonld_html()),
    )
    fetcher = Phase10ExactFetcher(
        material(),
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
        clock=lambda: NOW,
    )
    store = Phase10GroundTruthStore(tmp_path / "ground-truth.sqlite3")

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.state is Phase10SafeState.EVIDENCE_READY
    assert report.source_kind == ExactSourceKind.AUTOMATED_HH_HTML.value
    assert report.vacancy_status == ExactVacancyStatus.LIVE.value
    assert report.failure is None
    assert report.attempts == 1
    assert report.jd_char_count > 10
    assert report.evidence_digest.startswith("sha256:")
    assert report.vacancy_ref_digest.startswith("sha256:")
    assert report.circuit_open is False
    assert report.circuit_failure is None

    evidence = store.latest_evidence("123")
    assert evidence is not None
    assert evidence.vacancy_id == "123"
    assert evidence.exact_url == exact_url()
    assert evidence.title == "Delivery Manager"
    assert evidence.company_name == "Example Co"
    assert "delivery and integrations" in evidence.description
    assert evidence.vacancy_status is ExactVacancyStatus.LIVE
    assert evidence.is_live is True
    assert evidence.source_kind is ExactSourceKind.AUTOMATED_HH_HTML

    safe_text = json.dumps(report.as_dict(), ensure_ascii=False)
    assert "123" not in safe_text
    assert exact_url() not in safe_text
    assert "Delivery Manager" not in safe_text
    assert "Example Co" not in safe_text
    assert "super-secret" not in safe_text
    assert "also-secret" not in safe_text


def test_structured_archived_page_is_exact_evidence_not_false_live(tmp_path: Path) -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=exact_url(), body=initial_state_html(archived=True)),
    )
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.state is Phase10SafeState.EVIDENCE_READY
    assert report.vacancy_status == ExactVacancyStatus.ARCHIVED.value
    evidence = store.latest_evidence("123")
    assert evidence is not None
    assert evidence.is_live is False
    assert evidence.vacancy_status is ExactVacancyStatus.ARCHIVED


def test_structured_closed_page_is_exact_evidence(tmp_path: Path) -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=exact_url(), body=initial_state_html(closed=True)),
    )
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.state is Phase10SafeState.EVIDENCE_READY
    assert report.vacancy_status == ExactVacancyStatus.CLOSED.value
    assert store.latest_evidence("123").is_live is False  # type: ignore[union-attr]


def test_missing_exact_schema_is_parse_drift_and_not_persisted(tmp_path: Path) -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=exact_url(), body=b"<html>ordinary vacancy-looking page</html>"),
    )
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.state is Phase10SafeState.FETCH_FAILED
    assert report.failure == FailureKind.PARSE_DRIFT.value
    assert report.vacancy_status == ExactVacancyStatus.UNRESOLVED.value
    assert store.latest_evidence("123") is None


def test_404_without_exact_evidence_is_unresolved_not_archive_guess(tmp_path: Path) -> None:
    opener = QueueOpener(http_error(404, body=b"<html>not found</html>"))
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.state is Phase10SafeState.FETCH_FAILED
    assert report.failure == FailureKind.TRANSPORT_HTTP_FAILED.value
    assert report.vacancy_status == ExactVacancyStatus.UNRESOLVED.value
    assert store.latest_evidence("123") is None


def test_404_with_explicit_archived_structured_evidence_can_be_persisted(tmp_path: Path) -> None:
    opener = QueueOpener(http_error(404, body=initial_state_html(archived=True)))
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.state is Phase10SafeState.EVIDENCE_READY
    assert report.vacancy_status == ExactVacancyStatus.ARCHIVED.value
    assert report.failure is None


def test_transient_transport_failure_retries_once_then_succeeds(tmp_path: Path) -> None:
    opener = QueueOpener(
        URLError("Cookie: hhtoken=do-not-leak"),
        FakeResponse(status=200, url=exact_url(), body=jsonld_html()),
    )
    sleeps: list[float] = []
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=sleeps.append, clock=lambda: NOW
    )
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.state is Phase10SafeState.EVIDENCE_READY
    assert report.attempts == 2
    assert sleeps == [2.0]
    assert "do-not-leak" not in json.dumps(report.as_dict())


def test_protection_failure_opens_shared_circuit_and_does_not_persist(tmp_path: Path) -> None:
    opener = QueueOpener(http_error(403), FakeResponse(status=200, url=exact_url(), body=jsonld_html()))
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.state is Phase10SafeState.FETCH_FAILED
    assert report.failure == FailureKind.SESSION_CHALLENGED.value
    assert report.circuit_open is True
    assert report.circuit_failure == FailureKind.SESSION_CHALLENGED.value
    assert len(opener.calls) == 1
    assert store.latest_evidence("123") is None


def test_login_redirect_is_session_expired(tmp_path: Path) -> None:
    opener = QueueOpener(http_error(302, location="/account/login?backurl=%2Fvacancy%2F123"))
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.failure == FailureKind.SESSION_EXPIRED.value
    assert report.circuit_open is True


def test_account_noise_in_authenticated_state_is_not_persisted(tmp_path: Path) -> None:
    opener = QueueOpener(
        FakeResponse(
            status=200,
            url=exact_url(),
            body=initial_state_html(include_account_noise=True),
        )
    )
    fetcher = Phase10ExactFetcher(
        material(), policy=live_policy(), opener=opener, sleeper=lambda _seconds: None, clock=lambda: NOW
    )
    db_path = tmp_path / "gt.sqlite3"
    store = Phase10GroundTruthStore(db_path)

    report = fetch_and_store_evidence(fetcher=fetcher, request=request(), store=store)

    assert report.state is Phase10SafeState.EVIDENCE_READY
    raw_db = db_path.read_bytes()
    assert b"private@example.test" not in raw_db
    assert b"hhtoken=must-not-persist" not in raw_db


def test_manual_exact_source_fallback_can_record_closed_evidence(tmp_path: Path) -> None:
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    payload = {
        "schema_version": 1,
        "vacancy_id": "456",
        "exact_url": exact_url("456"),
        "title": "Technical Project Manager",
        "company_name": "Manual Example",
        "description": "Reviewed from the exact HH vacancy source.",
        "vacancy_status": "CLOSED",
        "area": "Москва",
        "work_format": "REMOTE",
        "published_at": "2026-08-01T10:00:00+03:00",
        "updated_at": None,
    }

    evidence = build_manual_evidence(
        payload,
        reviewed_at=NOW,
        ack_exact_source_reviewed=True,
    )
    digest = store.store_evidence(evidence)

    assert digest == evidence.evidence_digest
    loaded = store.latest_evidence("456")
    assert loaded is not None
    assert loaded.source_kind is ExactSourceKind.MANUAL_EXACT_SOURCE
    assert loaded.vacancy_status is ExactVacancyStatus.CLOSED
    assert loaded.is_live is False


def test_manual_fallback_requires_explicit_exact_source_ack() -> None:
    with pytest.raises(Phase10InputError, match="exact-source review acknowledgment"):
        build_manual_evidence(
            {
                "schema_version": 1,
                "vacancy_id": "456",
                "exact_url": exact_url("456"),
                "title": "TPM",
                "company_name": "Example",
                "description": "JD",
                "vacancy_status": "LIVE",
                "area": None,
                "work_format": None,
                "published_at": None,
                "updated_at": None,
            },
            reviewed_at=NOW,
            ack_exact_source_reviewed=False,
        )


def test_manual_fallback_rejects_unknown_fields_and_secret_material() -> None:
    base = {
        "schema_version": 1,
        "vacancy_id": "456",
        "exact_url": exact_url("456"),
        "title": "TPM",
        "company_name": "Example",
        "description": "JD",
        "vacancy_status": "LIVE",
        "area": None,
        "work_format": None,
        "published_at": None,
        "updated_at": None,
    }
    with pytest.raises(Phase10InputError, match="unexpected field"):
        build_manual_evidence(
            {**base, "applicant_email": "private@example.test"},
            reviewed_at=NOW,
            ack_exact_source_reviewed=True,
        )
    with pytest.raises(Phase10InputError, match="credential-like"):
        build_manual_evidence(
            {**base, "description": "Cookie: hhtoken=secret"},
            reviewed_at=NOW,
            ack_exact_source_reviewed=True,
        )


def test_sampled_record_can_be_judged_against_immutable_exact_evidence(tmp_path: Path) -> None:
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    evidence = build_manual_evidence(
        {
            "schema_version": 1,
            "vacancy_id": "789",
            "exact_url": exact_url("789"),
            "title": "Delivery Manager",
            "company_name": "Example",
            "description": "Owns delivery, project execution and integrations.",
            "vacancy_status": "LIVE",
            "area": "Россия",
            "work_format": "REMOTE",
            "published_at": None,
            "updated_at": None,
        },
        reviewed_at=NOW,
        ack_exact_source_reviewed=True,
    )
    store.store_evidence(evidence)

    report = record_ground_truth_judgment(
        store=store,
        vacancy_id="789",
        evidence_digest=evidence.evidence_digest,
        origin=GroundTruthOrigin.CONTROL_ONLY,
        label=GroundTruthLabel.RELEVANT,
        reason_code="role_scope_confirmed",
        adjudicated_at=NOW,
    )

    assert report.state is Phase10SafeState.JUDGMENT_RECORDED
    assert report.judgment_origin == GroundTruthOrigin.CONTROL_ONLY.value
    assert report.judgment_label == GroundTruthLabel.RELEVANT.value
    assert report.reason_code == "role_scope_confirmed"
    judgments = store.judgments("789")
    assert len(judgments) == 1
    assert judgments[0].evidence_digest == evidence.evidence_digest


def test_judgment_cannot_launder_to_a_different_evidence_digest(tmp_path: Path) -> None:
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    evidence = build_manual_evidence(
        {
            "schema_version": 1,
            "vacancy_id": "789",
            "exact_url": exact_url("789"),
            "title": "Delivery Manager",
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

    with pytest.raises(Phase10StoreIntegrityError, match="evidence digest"):
        record_ground_truth_judgment(
            store=store,
            vacancy_id="789",
            evidence_digest="sha256:" + "0" * 64,
            origin=GroundTruthOrigin.L0_REJECT,
            label=GroundTruthLabel.IRRELEVANT,
            reason_code="domain_mismatch",
            adjudicated_at=NOW,
        )


def test_evidence_and_judgments_are_immutable(tmp_path: Path) -> None:
    path = tmp_path / "gt.sqlite3"
    store = Phase10GroundTruthStore(path)
    evidence = build_manual_evidence(
        {
            "schema_version": 1,
            "vacancy_id": "999",
            "exact_url": exact_url("999"),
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
    record_ground_truth_judgment(
        store=store,
        vacancy_id="999",
        evidence_digest=evidence.evidence_digest,
        origin=GroundTruthOrigin.CAPABILITY_SAMPLE,
        label=GroundTruthLabel.UNCERTAIN,
        reason_code="needs_human_context",
        adjudicated_at=NOW,
    )

    with sqlite3.connect(path) as connection:
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            connection.execute("UPDATE full_jd_evidence SET title = 'mutated'")
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            connection.execute("DELETE FROM ground_truth_judgments")


def test_unknown_phase10_store_schema_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "gt.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE phase10_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO phase10_meta(key, value) VALUES ('schema_version', '999')")

    with pytest.raises(Phase10StoreIntegrityError, match="schema version"):
        Phase10GroundTruthStore(path)
