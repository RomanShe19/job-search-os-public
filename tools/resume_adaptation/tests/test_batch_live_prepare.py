from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from resume_adaptation import batch_live_prepare as m
from resume_adaptation.batch_execution import BatchItemBlock, BatchSystemicStop


def test_exact_existing_fork_is_reused_without_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    opp, vacancy, title = "OPP-0068", "134901345", "Менеджер проектов (Офис)"
    raw = "an_exact_dummy_resume_1234567"
    fingerprint = "sha256:" + hashlib.sha256(raw.encode()).hexdigest()
    path = m._root() / (opp + "-" + vacancy + ".json")
    path.write_text(json.dumps({
        "schema_version": 1,
        "opportunity_id": opp, "vacancy_id": vacancy, "title": title,
        "fork_fingerprint": fingerprint,
        "canonical_fingerprint": m.CANONICAL_FINGERPRINT,
        "master_hash": m.MASTER_HASH
    }), encoding="utf8")
    monkeypatch.setattr(m, "resolve_resume_id_by_fingerprint", lambda _: raw)
    monkeypatch.setattr(m, "profile_resume_fingerprints", lambda: {fingerprint})
    fp, created, record = m._create_or_reuse(opp, vacancy, title)
    assert fp == fingerprint
    assert created is False
    assert record["opportunity_id"] == opp


@pytest.mark.parametrize("field,value", [
    ("opportunity_id", "OPP-9999"),
    ("vacancy_id", "100000009"),
    ("title", "Synonym not original"),
    ("master_hash", "sha256:" + "0" * 64),
])
def test_durable_fork_misbound_stop(tmp_path, monkeypatch, field, value):
    monkeypatch.setattr(m, "resolve_resume_id_by_fingerprint", lambda _: "raw")
    valid = {"opportunity_id": "OPP-0065", "vacancy_id": "135891040",
             "title": "Проектный менеджер", "master_hash": m.MASTER_HASH,
             "canonical_fingerprint": m.CANONICAL_FINGERPRINT,
             "fork_fingerprint": "sha256:" + "a" * 64}
    valid[field] = value
    with pytest.raises(BatchSystemicStop, match="DURABLE_FORK_BINDING_DRIFT"):
        m._identity(valid, "OPP-0065", "135891040", "Проектный менеджер")


def test_pending_copy_ambiguous_zero_delta_does_not_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    opp, vac, title = "OPP-0065", "135891040", "Проектный менеджер"
    p = m._root() / f"{opp}-{vac}.pending.json"
    p.write_text(json.dumps({
        "opportunity_id": opp, "vacancy_id": vac, "title": title,
        "baseline": [m.CANONICAL_FINGERPRINT],
        "created_at": "2026-10-08T08:43:25+00:00"}),encoding="utf8")
    monkeypatch.setattr(m,"profile_resume_fingerprints",
                        lambda: {m.CANONICAL_FINGERPRINT})
    class MustNotCopy:
        def __init__(self,*args,**kwargs):
            raise AssertionError("COPY_MUST_NEVER_RETRY")
    monkeypatch.setattr(m,"BrowserNativeApplicationSurface",MustNotCopy)
    with pytest.raises(BatchSystemicStop, match="AMBIGUOUS_FORK_CREATION_NO_RETRY"):
        m._create_or_reuse(opp,vac,title)
    assert p.is_file()


def test_mandatory_cover_blocks_before_any_copy(monkeypatch):
    def no_copy(*args,**kwargs):
        raise AssertionError("COVER_BLOCK_BEFORE_HH_WRITE")
    monkeypatch.setattr(m,"_create_or_reuse",no_copy)
    with pytest.raises(BatchItemBlock,match="COVER_MANDATORY_MISSING"):
        m.prepare(
            "OPP-0064",
            {"vacancy_id":"134674373","title":"Руководитель проектов (ИТ)",
             "evidence_status":"LIVE","url":"https://hh.ru/vacancy/134674373"},
            {"status":"ELIGIBLE","form":{
                "vacancy_title":"Руководитель проектов (ИТ)",
                "already_applied":False,"response_allowed":True,
                "response_letter_required":True,"cover_control_count":1}},
            {"url":"https://hh.ru/vacancy/134674373","cover":""},
            SimpleNamespace(),SimpleNamespace())


def test_receipt_writing_is_bounded_and_atomic(tmp_path):
    path=tmp_path/"out.json"
    m._write(path,{"status":"STOPPED_SAFE"})
    assert json.loads(path.read_text(encoding="utf8"))["status"]=="STOPPED_SAFE"
    m._write(path,{"status":"PARTIAL"})
    assert json.loads(path.read_text(encoding="utf8"))["status"]=="PARTIAL"


def test_hh_twenty_resume_cap_blocks_new_copy_before_pending_or_click(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    opp, vid, title = "OPP-0068", "134901345", "Менеджер проектов (Офис)"
    fingerprints = {m.CANONICAL_FINGERPRINT} | {"sha256:" + format(i, "064x") for i in range(1,20)}
    assert len(fingerprints)==20
    monkeypatch.setattr(m, "profile_resume_fingerprints", lambda: set(fingerprints))
    class NeverDispatch:
        def __init__(self,*args,**kwargs):
            raise AssertionError("HH_CLONE_MUST_NOT_DISPATCH_AT_CAPACITY")
    monkeypatch.setattr(m,"BrowserNativeApplicationSurface",NeverDispatch)
    with pytest.raises(BatchItemBlock,match="HH_PROFILE_CAPACITY_20_NEW_FORK_UNAVAILABLE"):
        m._create_or_reuse(opp,vid,title)
    assert not (m._root()/(opp+"-"+vid+".pending.json")).exists()


def test_hh_twenty_resume_cap_adjudicates_pending_zero_delta_without_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA",str(tmp_path))
    opp,vid,title="OPP-0065","135891040","Проектный менеджер"
    baseline={m.CANONICAL_FINGERPRINT} | {"sha256:" + format(i, "064x") for i in range(1,20)}
    journal=m._root()/(opp+"-"+vid+".pending.json")
    journal.write_text(json.dumps({
        "opportunity_id":opp,"vacancy_id":vid,"title":title,
        "baseline":sorted(baseline),"created_at":"2026-10-08T08:43:25+00:00"
    }),encoding="utf8")
    calls=[]
    def read_only():
        calls.append(True)
        return set(baseline)
    monkeypatch.setattr(m,"profile_resume_fingerprints",read_only)
    class NeverDispatch:
        def __init__(self,*args,**kwargs):
            raise AssertionError("HH_CLONE_RETRY_FORBIDDEN")
    monkeypatch.setattr(m,"BrowserNativeApplicationSurface",NeverDispatch)
    with pytest.raises(BatchItemBlock,match="HH_PROFILE_CAPACITY_20_NO_FORK_CREATED"):
        m._create_or_reuse(opp,vid,title)
    assert len(calls)==2
    assert journal.is_file()



def test_reassigned_old_source_cannot_recreate_even_from_stale_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA",str(tmp_path))
    opp, vid, title = "OPP-0050", "134681533", "Project Manager (IT)"
    archive=m._root()/(opp+"-"+vid+".reassigned-to-OPP-0065.json")
    archive.write_text('{"mode":"USER_AUTHORIZED_REASSIGNED_UNSENT"}',encoding="utf8")
    class NeverCopy:
        def __init__(self,*args,**kwargs):
            raise AssertionError("REASSIGNED_SOURCE_MUST_NOT_CLONE_AGAIN")
    monkeypatch.setattr(m,"BrowserNativeApplicationSurface",NeverCopy)
    with pytest.raises(BatchItemBlock,match="FORK_SOURCE_REASSIGNED_UNSENT_NO_NEW_COPY"):
        m._create_or_reuse(opp,vid,title)


def test_direct_prepare_rejects_unreviewed_cover_before_any_hh_write(monkeypatch):
    cover=("Здравствуйте!\n\n"
           "В OSMI Cards координирую IT-внедрения и задачи команды разработки.\n\n"
           "В Tapper улучшал процесс подключения клиентских проектов на 35%.\n\n"
           "Буду рад обсудить мой опыт и ваши задачи на интервью.")
    def never(*args,**kwargs):
        raise AssertionError("HH_MUST_NOT_BE_TOUCHED_WITHOUT_BOTH_SKILLS")
    monkeypatch.setattr(m,"_create_or_reuse",never)
    with pytest.raises(BatchItemBlock,match="COVER_EDITORIAL_REVIEW_MISSING"):
        m.prepare("OPP-0068",
            {"vacancy_id":"134901345","title":"Менеджер проектов (Офис)",
             "evidence_status":"LIVE","url":"https://hh.ru/vacancy/134901345"},
            {"status":"ELIGIBLE","form":{"vacancy_title":"Менеджер проектов (Офис)",
                "already_applied":False,"response_allowed":True,
                "response_letter_required":False,"cover_control_count":1}},
            {"url":"https://hh.ru/vacancy/134901345","cover":cover},
            SimpleNamespace(),SimpleNamespace())
