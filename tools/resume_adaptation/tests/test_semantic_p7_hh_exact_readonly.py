"""No-network tests for bounded HH exact URL discovery and the no-send launcher."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

import pytest

from resume_adaptation import semantic_p7_hh_exact_readonly as subject


class Status(Enum):
    LIVE = "LIVE"
    CLOSED = "CLOSED"
    ARCHIVED = "ARCHIVED"
    UNRESOLVED = "UNRESOLVED"


class Reason(Enum):
    SESSION_CHALLENGED = "SESSION_CHALLENGED"
    RATE_LIMITED = "RATE_LIMITED"
    PARSE_DRIFT = "PARSE_DRIFT"
    SESSION_EXPIRED = "SESSION_EXPIRED"


def success(candidate, *, status=Status.LIVE, change=None):
    e = dict(
        vacancy_id=candidate.vacancy_id,
        exact_url=candidate.exact_url,
        vacancy_status=status,
        title="Delivery Manager",
        company_name="Confirmed Employer",
        description="Current full job description and responsibilities",
        evidence_digest="sha256:" + "a" * 64,
        retrieved_at=datetime(2026, 10, 13, 11, 0, tzinfo=timezone.utc),
        published_at=None,
        work_format="Remote",
        area="Moscow",
        source_kind=SimpleNamespace(name="AUTOMATED_HH_HTML"),
    )
    e.update(change or {})
    return SimpleNamespace(evidence=SimpleNamespace(**e), failure=None,
                           terminal_observation=None, attempts=1)


def failure(candidate, *, reason=Reason.SESSION_CHALLENGED):
    return SimpleNamespace(evidence=None, failure=reason,
                           terminal_observation=None, attempts=1)


def test_three_exact_preliminary_ids_are_frozen():
    assert [x.vacancy_id for x in subject.CANDIDATES] == [
        "138072991", "137485303", "138070548",
    ]
    assert all(x.exact_url.startswith("https://hh.ru/vacancy/") for x in subject.CANDIDATES)
    assert "134674373" not in [x.vacancy_id for x in subject.CANDIDATES]


def test_happy_path_preserves_full_jd_but_not_ready_to_send():
    called = []

    def get(candidate):
        called.append(candidate.vacancy_id)
        return success(candidate)

    report = subject.audit_candidates(get)
    assert called == ["138072991", "137485303", "138070548"]
    assert report["candidates_observed"] == 3
    assert all(r["status"] == "LIVE" for r in report["records"])
    assert all(r["review_state"] == "UNREVIEWED_FULL_JD" for r in report["records"])
    assert "Current full job description" in report["records"][0]["description"]
    assert report["hh_response_history"] == "NOT_CHECKED"
    assert report["user_consent_to_send"] == "NOT_REQUESTED"
    assert report["opp_assigned"] is False
    assert report["release_ready"] is False
    assert report["google_sheets_writes"] == report["hh_submit_attempts"] == 0


@pytest.mark.parametrize("reason", list(Reason))
def test_systemic_errors_stop_on_first_url(reason):
    called = []

    def get(candidate):
        called.append(candidate.vacancy_id)
        return failure(candidate, reason=reason)

    result = subject.audit_candidates(get)
    assert len(called) == 1
    assert result["systemic_stop"] == reason.name
    assert result["records"][0]["review_state"] == "FAIL_CLOSED"


@pytest.mark.parametrize("change,code", [
    ({"vacancy_id": "999999999"}, "P7_HH_EXACT_IDENTITY_DRIFT"),
    ({"exact_url": "https://hh.ru/vacancy/999999999"}, "P7_HH_EXACT_IDENTITY_DRIFT"),
    ({"vacancy_status": Status.UNRESOLVED}, "P7_HH_EXACT_STATUS_UNPROVEN"),
    ({"description": ""}, "P7_HH_EXACT_JD_EVIDENCE_INVALID"),
    ({"evidence_digest": "sha256:bad"}, "P7_HH_EXACT_JD_EVIDENCE_INVALID"),
    ({"retrieved_at": datetime(2026, 10, 13)}, "P7_HH_EXACT_TIMESTAMP_UNPROVEN"),
])
def test_drift_stops_instead_of_continuing(change, code):
    observed = []

    def get(candidate):
        observed.append(candidate.vacancy_id)
        return success(candidate, change=change)

    result = subject.audit_candidates(get)
    assert result["systemic_stop"] == code
    assert len(observed) == 1
    assert result["records"][0]["status"] == "UNRESOLVED"


def test_closed_evidence_not_application_ready():
    records = subject.audit_candidates(lambda c: success(c, status=Status.CLOSED))["records"]
    assert all(r["review_state"] == "NOT_LIVE_HOLD" for r in records)


def test_restricted_terminal_not_fabricated_full_jd():
    def get(candidate):
        return SimpleNamespace(
            evidence=None, failure=None, attempts=1,
            terminal_observation=SimpleNamespace(
                vacancy_id=candidate.vacancy_id,
                exact_url=candidate.exact_url,
                vacancy_status=Status.ARCHIVED,
            ),
        )

    report = subject.audit_candidates(get)
    assert all(r["review_state"] == "TERMINAL_HOLD" for r in report["records"])
    assert not any("description" in r for r in report["records"])


def test_terminal_target_change_stops():
    def get(candidate):
        return SimpleNamespace(evidence=None, failure=None, attempts=1,
            terminal_observation=SimpleNamespace(vacancy_id="11111111",
                exact_url=candidate.exact_url, vacancy_status=Status.ARCHIVED))

    result = subject.audit_candidates(get)
    assert result["systemic_stop"] == "P7_HH_EXACT_TERMINAL_IDENTITY_DRIFT"


def test_multifetch_retries_are_not_accepted():
    def get(candidate):
        out = success(candidate)
        out.attempts = 2
        return out

    result = subject.audit_candidates(get)
    assert result["systemic_stop"] == "P7_HH_EXACT_MULTIPLE_ATTEMPTS_UNPROVEN"


def test_ambiguous_result_stops():
    def get(candidate):
        out = success(candidate)
        out.failure = Reason.PARSE_DRIFT
        return out

    result = subject.audit_candidates(get)
    assert result["systemic_stop"] == "P7_HH_EXACT_RESULT_AMBIGUOUS"


@pytest.mark.parametrize("ids", [
    (),
    (subject.CANDIDATES[0],) * 2,
    (subject.ExactCandidate("00000000", "invented"),),
    subject.CANDIDATES + (subject.CANDIDATES[0],),
])
def test_allowlist_refuses_invalid_request_sets(ids):
    with pytest.raises(subject.P7ExactReadOnlyStop, match="ALLOWLIST_INVALID"):
        subject.audit_candidates(lambda c: success(c), candidates=ids)


def test_zero_argument_main_refuses_any_input_without_network(monkeypatch, capsys):
    monkeypatch.setattr(subject, "_fetch_browser", lambda _: pytest.fail("NETWORK_CALLED"))
    assert subject.main(("send",)) == 2
    assert subject.main(("--approve",)) == 2
    assert subject.main(("138072991",)) == 2
    assert "UNSUPPORTED_ARGUMENT" in capsys.readouterr().err


def test_main_success_report_is_local_and_never_claims_send(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(subject, "_fetch_browser", success)
    monkeypatch.setattr(subject, "_is_windows", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert subject.main(()) == 0
    outputs = capsys.readouterr().out.splitlines()
    assert outputs[0].startswith("P7_HH_EXACT_READONLY_REPORT=")
    assert outputs[1] == "P7_HH_EXACT_UNREVIEWED=3"
    assert "P7_GOOGLE_PRODUCTION_WRITES_DISABLED" in outputs
    assert "P7_NO_HH_SUBMIT" in outputs
    path = Path(outputs[0].split("=", 1)[1])
    assert path.is_file()
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["records"][0]["vacancy_id"] == "138072991"
    assert doc["records"][0]["company_name"] == "Confirmed Employer"
    assert doc["opp_assigned"] is False


def test_main_challenge_saves_holding_report_and_fails(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(subject, "_fetch_browser", failure)
    monkeypatch.setattr(subject, "_is_windows", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert subject.main(()) == 2
    assert "P7_HH_EXACT_READONLY_STOP=SESSION_CHALLENGED" in capsys.readouterr().out
    paths = list(tmp_path.rglob("*.json"))
    assert len(paths) == 1
    assert len(json.loads(paths[0].read_text(encoding="utf-8"))["records"]) == 1


def test_main_uses_xdg_state_without_windows_localappdata(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(subject, "_fetch_browser", success)
    monkeypatch.setattr(subject, "_is_windows", lambda: False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("JOB_SEARCH_OS_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert subject.main(()) == 0
    assert len(list((tmp_path / "job-search-os" / "P7HHExactReadOnly").glob("*.json"))) == 1


def test_symlink_report_directory_fail_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(subject, "_is_windows", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    external = tmp_path / "foreign"
    external.mkdir()
    link = tmp_path / "JobSearchOS"
    try:
        link.symlink_to(external, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Host disallows symlinks; Windows WinError 1314 is expected")
    with pytest.raises(subject.P7ExactReadOnlyStop, match="REPORT_SYMLINK_REFUSED"):
        subject._write_local_report({"hello": "world"}, at=datetime.now(timezone.utc))


def test_runtime_reuses_existing_get_only_fetcher_not_application_surface():
    source = Path(subject.__file__).read_text(encoding="utf-8")
    assert "hh_retrieval.browser_exact_transport import BrowserNativeExactFetcher" in source
    assert "hh_retrieval.phase10 import ExactVacancyRequest" in source
    for forbidden in ("submit_once(", "run_trusted_p7", "P7GoogleWriteTransport",
                      "P7LocalReceiptBoundPort", "ApplicationLog!", "requests.post("):
        assert forbidden not in source
