from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request

import pytest

from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.contracts import FullJDRecord
from hh_retrieval.phase10 import (
    ExactSourceKind,
    ExactVacancyRequest,
    ExactVacancyStatus,
    FullJDEvidence,
    GroundTruthLabel,
    GroundTruthOrigin,
    Phase10ExactFetcher,
    Phase10FetchError,
    Phase10FullJDFetcher,
    Phase10GroundTruthStore,
    Phase10InputError,
    build_manual_evidence,
    fetch_and_store_evidence,
    record_ground_truth_judgment,
)
from hh_retrieval.runtime import RuntimePolicy


NOW = datetime(2026, 8, 22, 18, 30, tzinfo=UTC)


class FakeResponse:
    def __init__(self, *, status: int, url: str, body: bytes) -> None:
        self.status = status
        self._url = url
        self._body = io.BytesIO(body)

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def geturl(self) -> str:
        return self._url

    def close(self) -> None:
        return None


class QueueOpener:
    def __init__(self, *responses: FakeResponse) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[Request, float]] = []

    def open(self, request: Request, *, timeout: float) -> FakeResponse:
        self.calls.append((request, timeout))
        return self.responses.pop(0)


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


def jsonld_html(*, title: str = "Project Manager", company: str = "Example") -> str:
    payload = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "identifier": {"value": "123"},
        "title": title,
        "description": "<p>Own delivery and integrations.</p>",
        "hiringOrganization": {"name": company},
    }
    return '<script type="application/ld+json">' + json.dumps(payload) + "</script>"


def initial_state_html(*, title: str = "Project Manager", company: str = "Example") -> str:
    state = {
        "vacancyView": {
            "vacancyId": "123",
            "name": title,
            "company": {"visibleName": company},
            "description": "<p>Own delivery and integrations.</p>",
            "links": {"desktop": exact_url()},
        }
    }
    return '<template id="HH-Lux-InitialState">' + json.dumps(state) + "</template>"


def manual_evidence(store: Phase10GroundTruthStore) -> FullJDEvidence:
    evidence = build_manual_evidence(
        {
            "schema_version": 1,
            "vacancy_id": "123",
            "exact_url": exact_url(),
            "title": "Project Manager",
            "company_name": "Example",
            "description": "Exact-source reviewed JD.",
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
    return evidence


def test_existing_full_jd_fetcher_contract_has_explicit_phase10_adapter() -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=exact_url(), body=jsonld_html().encode())
    )
    detailed = Phase10ExactFetcher(
        material(),
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
        clock=lambda: NOW,
    )
    adapter = Phase10FullJDFetcher(detailed)

    record = adapter.fetch("123", exact_url())

    assert isinstance(record, FullJDRecord)
    assert record.vacancy_id == "123"
    assert record.exact_url == exact_url()
    assert record.title == "Project Manager"
    assert record.is_live is True


def test_full_jd_adapter_failure_is_stable_and_never_leaks_raw_page() -> None:
    opener = QueueOpener(
        FakeResponse(
            status=200,
            url=exact_url(),
            body=b"<html>Cookie: hhtoken=must-not-leak</html>",
        )
    )
    adapter = Phase10FullJDFetcher(
        Phase10ExactFetcher(
            material(),
            policy=live_policy(),
            opener=opener,
            sleeper=lambda _seconds: None,
            clock=lambda: NOW,
        )
    )

    with pytest.raises(Phase10FetchError) as caught:
        adapter.fetch("123", exact_url())

    text = str(caught.value)
    assert "PARSE_DRIFT" in text
    assert "hhtoken" not in text.lower()
    assert "must-not-leak" not in text


def test_reason_code_rejects_credential_like_identifier_before_safe_report(tmp_path: Path) -> None:
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    evidence = manual_evidence(store)

    for reason in (
        "hhtoken-secret",
        "cookie_value",
        "authorization-bearer",
        "_xsrf_secret",
    ):
        with pytest.raises(Phase10InputError, match="reason_code"):
            record_ground_truth_judgment(
                store=store,
                vacancy_id="123",
                evidence_digest=evidence.evidence_digest,
                origin=GroundTruthOrigin.CAPABILITY_SAMPLE,
                label=GroundTruthLabel.UNCERTAIN,
                reason_code=reason,
                adjudicated_at=NOW,
            )


def test_conflicting_initial_state_and_jsonld_fail_closed(tmp_path: Path) -> None:
    body = (
        initial_state_html(title="Project Manager", company="Example A")
        + jsonld_html(title="Different Role", company="Example B")
    ).encode()
    fetcher = Phase10ExactFetcher(
        material(),
        policy=live_policy(),
        opener=QueueOpener(FakeResponse(status=200, url=exact_url(), body=body)),
        sleeper=lambda _seconds: None,
        clock=lambda: NOW,
    )

    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url()),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )

    assert report.failure == "PARSE_DRIFT"
    assert report.evidence_digest is None


def test_compatible_initial_state_and_jsonld_prefer_structured_status(tmp_path: Path) -> None:
    state = {
        "vacancyView": {
            "vacancyId": "123",
            "name": "Project Manager",
            "company": {"visibleName": "Example"},
            "description": "<p>Own delivery and integrations.</p>",
            "links": {"desktop": exact_url()},
            "archived": True,
        }
    }
    body = (
        '<template id="HH-Lux-InitialState">'
        + json.dumps(state)
        + "</template>"
        + jsonld_html()
    ).encode()
    fetcher = Phase10ExactFetcher(
        material(),
        policy=live_policy(),
        opener=QueueOpener(FakeResponse(status=200, url=exact_url(), body=body)),
        sleeper=lambda _seconds: None,
        clock=lambda: NOW,
    )

    report = fetch_and_store_evidence(
        fetcher=fetcher,
        request=ExactVacancyRequest("123", exact_url()),
        store=Phase10GroundTruthStore(tmp_path / "gt.sqlite3"),
    )

    assert report.failure is None
    assert report.source_kind == ExactSourceKind.AUTOMATED_HH_HTML.value
    assert report.vacancy_status == ExactVacancyStatus.ARCHIVED.value
