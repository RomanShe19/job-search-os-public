from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from resume_adaptation import issue144_prepare_only as prepare
from resume_adaptation.batch_execution import BatchContractError

OPP = "OPP-0099"
VAC = "123456789"
COVER = ("Здравствуйте!\n\nВ проекте управлял внедрением IT-решений и координировал команду."
         "\n\nСобирал требования и контролировал сроки запуска."
         "\n\nБуду рад обсудить мой опыт и ваши задачи на интервью.")


def packet():
    from resume_adaptation.issue130_master_projection import MASTER_V2_HASH
    visible = "sha256:" + "a" * 64
    resume_id = "c" * 32
    return {
        "items": {OPP: {
            "vacancy_id": VAC, "company": "Synthetic Co", "title": "Project Manager",
            "cover": COVER, "jd_sha256": "sha256:" + "a" * 64,
            "evidence_refs": {"delivery": ["MASTER-153-636c263e9a"]},
            "unsupported_central": [], "qualification_reviewed": True,
            "review": {"schema_version": 2}, "editorial_evidence_schema": 2,
        }},
        "families": {OPP: {
            "family_id": "it_delivery", "version": 1,
            "professional_title": "Менеджер IT-проектов",
            "slot": {"hh_resume_id": resume_id, "title": "Менеджер IT-проектов",
                     "state": "FROZEN_ACTIVE", "full_visible_sha256": visible,
                     "master_sha256": MASTER_V2_HASH, "history_scope": "HH_AND_SHEETS_VERIFIED",
                     "first_used_opp": "OPP-0001", "full_visible_verified": True},
            "core_requirements": ["delivery"], "fact_refs": ["MASTER-153-636c263e9a"],
            "excluded_requirements": [],
        }},
    }


def targets():
    return [{"opportunity_id": OPP, "vacancy_id": VAC,
             "company": "Synthetic Co", "title": "Project Manager"}]


def acceptances(p=None):
    p = p or packet()
    return {OPP: {"opportunity_id": OPP, "vacancy_id": VAC,
                  "cover_sha256": prepare.cover_sha256(p["items"][OPP]["cover"]),
                  "accepted": True}}


def valid_call(monkeypatch):
    from resume_adaptation import semantic_native_host as native
    monkeypatch.setattr(native.NativeSource, "pipeline_rows", lambda self, opp: [{
        "opportunity_id": opp, "company": "Synthetic Co", "title": "Project Manager",
        "source_class": "hh.ru", "url": "https://hh.ru/vacancy/" + VAC,
        "geography_fit": "Подходит", "russia_fit": "Подтверждено",
        "vacancy_status": "Активна", "search_scope": "Входит",
        "allowed": "Допущена", "fit_decision": "С натяжкой", "duplicate_status": "Не дубль",
        "resume_version": "", "stage": "К отклику", "sent_date": "",
        "priority": "P2",
    }])
    monkeypatch.setattr(native.NativeSource, "applicationlog_contains", lambda self, opp: False)
    result = prepare.run_prepare_only(
        packet(), object(), installed_root=Path("/synthetic/extension"),
        run_id="issue144-test", inspected_count=1, approved_targets=targets(),
        cover_acceptances=acceptances(), mode="PLAN_ONLY",
    )
    assert result["mode"] == "PLAN_ONLY"
    assert result["ready"] == 0
    assert result["items"][0]["status"] == "PLANNED"
    assert result["application_submits"] == 0


@pytest.mark.parametrize("kwargs,reason", [
    ({"mode": "SUBMIT_AUTHORIZED"}, "ISSUE144_PREPARE_MODE_INVALID"),
    ({"inspected_count": 26}, "ISSUE144_INSPECTED_LIMIT_INVALID"),
    ({"inspected_count": 0}, "ISSUE144_INSPECTED_COUNT_BELOW_TARGETS"),
    ({"approved_targets": []}, "ISSUE144_APPROVED_TARGET_SCOPE_MISMATCH"),
    ({"cover_acceptances": {}}, "ISSUE144_COVER_ACCEPTANCE_SCOPE_MISMATCH"),
])
def test_seam_fails_closed_before_native_execution(monkeypatch, kwargs, reason):
    monkeypatch.setattr(prepare, "run_native", lambda *a, **k: pytest.fail("native called"))
    args = dict(packet=packet(), port=object(), installed_root=Path("/synthetic"),
                run_id="issue144-test", inspected_count=1,
                approved_targets=targets(), cover_acceptances=acceptances())
    args.update(kwargs)
    with pytest.raises(BatchContractError, match=reason):
        prepare.run_prepare_only(**args)


def test_plan_only_runs_actual_native_semantic_execute_without_external_io(monkeypatch):
    valid_call(monkeypatch)


def test_eight_ready_cap_is_explicit_not_silent_truncation(monkeypatch):
    p = packet()
    monkeypatch.setattr(prepare, "run_native", lambda *a, **kw: (kw["options"].max_ready, kw["options"].opps))
    got = prepare.run_prepare_only(p, object(), installed_root=Path("/synthetic"),
        run_id="issue144-test", inspected_count=1, approved_targets=targets(),
        cover_acceptances=acceptances(), mode="PLAN_ONLY")
    assert got == (1, (OPP,))


@pytest.mark.parametrize("mutation,reason", [
    (lambda p: p["items"][OPP].update(vacancy_id="123456780"),
     "ISSUE144_PACKET_PIPELINE_IDENTITY_MISMATCH"),
    (lambda p: p["items"][OPP].update(editorial_evidence_schema=1),
     "ISSUE144_SCHEMA2_EDITORIAL_EVIDENCE_REQUIRED"),
    (lambda p: p["items"][OPP].update(cover=COVER + "x"),
     "ISSUE144_EXACT_USER_COVER_ACCEPTANCE_REQUIRED"),
])
def test_packet_identity_editorial_and_cover_must_match(monkeypatch, mutation, reason):
    p = packet()
    mutation(p)
    monkeypatch.setattr(prepare, "run_native", lambda *a, **k: pytest.fail("native called"))
    with pytest.raises(BatchContractError, match=reason):
        prepare.run_prepare_only(
            p, object(), installed_root=Path("/synthetic"), run_id="issue144-test",
            inspected_count=1, approved_targets=targets(), cover_acceptances=acceptances(),
        )


def test_per_opp_family_and_approval_scope_are_exact(monkeypatch):
    p = packet()
    p["families"] = {}
    monkeypatch.setattr(prepare, "run_native", lambda *a, **k: pytest.fail("native called"))
    with pytest.raises(BatchContractError, match="ISSUE144_PER_OPP_FAMILY_SCOPE_REQUIRED"):
        prepare.run_prepare_only(
            p, object(), installed_root=Path("/synthetic"), run_id="issue144-test",
            inspected_count=1, approved_targets=targets(), cover_acceptances=acceptances(),
        )


def test_more_than_ten_targets_rejected_before_native(monkeypatch):
    p = packet()
    p["items"] = {f"OPP-{i:04d}": deepcopy(p["items"][OPP]) for i in range(10, 21)}
    p["families"] = {opp: {"family_id": "it_delivery"} for opp in p["items"]}
    monkeypatch.setattr(prepare, "run_native", lambda *a, **k: pytest.fail("native called"))
    with pytest.raises(BatchContractError, match="ISSUE144_PREPARED_LIMIT_INVALID"):
        prepare.run_prepare_only(
            p, object(), installed_root=Path("/synthetic"), run_id="issue144-test",
            inspected_count=25, approved_targets=[], cover_acceptances={},
        )
