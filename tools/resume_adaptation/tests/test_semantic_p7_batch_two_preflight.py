"""P7 two-vacancy scope, source integrity and duplicate guards (offline)."""
from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import datetime, timezone

import pytest

import resume_adaptation.semantic_p7_batch_two_preflight as batch
from resume_adaptation.semantic_p7_batch_two_preflight import (
    IDS, _duplicate_hits, _read_jd, _popup_decision,
)


def _packet() -> dict:
    records = []
    for vacancy, company, title in (
        ("138072991", "Инсап", "Delivery менеджер"),
        ("138070548", "Fix Price. IT", "Менеджер проекта (IT-проект в сфере Ecommerce)"),
        ("137485303", "Movavi", "IT Project Manager"),
    ):
        records.append({
            "vacancy_id": vacancy,
            "company_name": company,
            "title": title,
            "description": "Exact job description in authenticated evidence. " * 5,
            "exact_url": f"https://hh.ru/vacancy/{vacancy}",
            "status": "LIVE",
            "review_state": "UNREVIEWED_FULL_JD",
            "evidence_sha256": "sha256:" + "a" * 64,
            "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
        })
    return {"schema": "p7-hh-exact-readonly-v1", "systemic_stop": None,
            "hh_submit_attempts": 0, "google_sheets_writes": 0,
            "records": records}


def _write(tmp_path, packet: dict):
    target = tmp_path / "exact.json"
    target.write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
    return target


def test_exact_two_candidate_scope_no_movavi(tmp_path):
    records = _read_jd(_write(tmp_path, _packet()))
    assert {r["vacancy_id"] for r in records} == set(IDS)
    assert len(records) == 2


@pytest.mark.parametrize("mutation,expected", [
    (("company_name", "Wrong"), "P7_REVIEWED_JD_IDENTITY_DRIFT"),
    (("status", "ARCHIVED"), "P7_REVIEWED_JD_IDENTITY_DRIFT"),
    (("exact_url", "https://hh.ru/vacancy/1"), "P7_REVIEWED_JD_IDENTITY_DRIFT"),
])
def test_identity_and_current_status_fail_closed(tmp_path, mutation, expected):
    packet = _packet()
    packet["records"][0][mutation[0]] = mutation[1]
    with pytest.raises(RuntimeError, match=expected):
        _read_jd(_write(tmp_path, packet))


def test_transport_failure_report_is_not_qualified(tmp_path):
    packet = _packet()
    packet["systemic_stop"] = "TRANSPORT_BROWSER_FAILED"
    with pytest.raises(RuntimeError, match="P7_JD_REPORT_UNVERIFIED"):
        _read_jd(_write(tmp_path, packet))


def test_pipeline_exact_url_duplicate_is_detected():
    rows = [["ID", "Компания"], ["BATCH", "Different", "https://hh.ru/vacancy/138070548"]]
    found = _duplicate_hits("138070548", "Fix Price. IT", rows, [["submission_id"]])
    assert found == ["PIPELINE_ROW_2"]


def test_no_duplicate_for_distinct_vacancy_and_employer():
    rows = [["ID", "Компания"], ["BATCH", "Unrelated", "https://hh.ru/vacancy/999888777"]]
    assert _duplicate_hits("138072991", "Инсап", rows, [["submission_id"]]) == []


class _Popup:
    def __init__(self, *, labels=("Менеджер IT-проектов",),
                 state="VACANCY_POPUP_CHOOSER_OBSERVED",
                 scope="HH_MAGRITTE_RESUME_CARDS", selected=1):
        self.state = state
        self.observation_scope = scope
        self.resume_option_count = len(labels)
        self.selected_radio_count = selected
        self.resume_labels = labels


def test_popup_title_evidence_never_proves_exact_resume_binding():
    result = _popup_decision(_Popup(), "Менеджер IT-проектов")
    assert result == "HH_CHOOSER_FAMILY_TITLE_OBSERVED_NOT_BOUND"
    assert "EXACT" not in result and "READY" not in result


@pytest.mark.parametrize("popup,expected", [
    (_Popup(labels=("Другая профессия",)), "HOLD_HH_FAMILY_TITLE_NOT_UNIQUE_IN_CHOOSER"),
    (_Popup(labels=("Менеджер IT-проектов", "Менеджер IT-проектов")), "HOLD_HH_FAMILY_TITLE_NOT_UNIQUE_IN_CHOOSER"),
    (_Popup(scope="POPUP_DIALOG"), "HOLD_HH_POPUP_CHOOSER_UNVERIFIED"),
    (_Popup(selected=0), "HOLD_HH_POPUP_CHOOSER_UNVERIFIED"),
    (_Popup(state="VACANCY_POPUP_DOM_UNVERIFIED"), "HOLD_HH_POPUP_CHOOSER_UNVERIFIED"),
])
def test_popup_title_qualification_fails_closed(popup, expected):
    assert _popup_decision(popup, "Менеджер IT-проектов") == expected



def test_two_popup_observations_without_legacy_form_route(tmp_path, monkeypatch):
    """Regression: route timeout is avoided, both candidates observed, no submits."""
    data = tmp_path / "JobSearchOS" / "P7HHExactReadOnly"
    data.mkdir(parents=True)
    (data / batch.SOURCE).write_text(
        json.dumps(_packet(), ensure_ascii=False), encoding="utf-8",
    )
    observed = []
    class _SafePopup:
        def __init__(self, vacancy_id):
            self.vacancy_id = vacancy_id
            self.state = "VACANCY_POPUP_CHOOSER_OBSERVED"
            self.observation_scope = "HH_MAGRITTE_RESUME_CARDS"
            self.resume_labels = (batch.IDS[vacancy_id][1],)
            self.resume_option_count = 1
            self.selected_radio_count = 1

        def safe_summary(self):
            return {"vacancy_id": self.vacancy_id, "state": self.state}

    class _Surface:
        def __init__(self, *, timeout_seconds):
            assert timeout_seconds == 60.0

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def inspect_form(self, **_):
            raise AssertionError("The legacy direct form route must never be invoked")

        def inspect_vacancy_popup(self, *, vacancy_id):
            observed.append(vacancy_id)
            return _SafePopup(vacancy_id)

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(batch, "_read_sheet", lambda: (
        [["ID пакета", "Компания"]] + [["x", "other"]] * 2,
        [["submission_id", "opportunity_id"], ["SUB-0001", "OPP-0033"]],
    ))
    monkeypatch.setattr(batch, "_identity", lambda _profile: tmp_path)
    monkeypatch.setattr(batch, "_backup_root", lambda: tmp_path / "backup")
    monkeypatch.setattr(batch, "temporary_exact_extension", lambda _root: nullcontext())
    monkeypatch.setattr(batch, "BrowserNativeApplicationSurface", _Surface)

    assert batch.main() == 0
    assert observed == ["138072991", "138070548"]
    receipts = list((tmp_path / "JobSearchOS" / "P7HHBatchPrep").glob("pre-send-*.json"))
    assert len(receipts) == 1
    receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
    assert len(receipt["items"]) == 2
    assert all(
        item["decision"] == "HH_CHOOSER_FAMILY_TITLE_OBSERVED_NOT_BOUND"
        and item["hh_applied_status_current"] == "UNKNOWN_REQUIRES_NEW_PRE_SEND"
        for item in receipt["items"]
    )
    assert receipt["hh_submit_attempts"] == receipt["google_sheets_writes"] == 0
    assert receipt["production_pre_send_ready"] == 0
