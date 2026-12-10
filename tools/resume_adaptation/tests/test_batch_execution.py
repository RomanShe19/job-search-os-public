from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from resume_adaptation.cover_editorial_gate import (
    CANONICAL_SKILLS, PROJECT_POLICY, REDAKTURA_CHECKS, REDPOLITIKA_CHECKS,
)

from resume_adaptation import batch_execution as b


def id_for(i: int) -> str:
    return f"OPP-{i:04d}"


def vacancy_for(i: int) -> str:
    return str(137000000 + i)


def row_for(i: int) -> dict:
    return {
        "opportunity_id": id_for(i), "row_number": 900-i,
        "company": "Factual company", "source_class": "hh.ru",
        "url": f"https://hh.ru/vacancy/{vacancy_for(i)}",
        "priority": "P1", "geography_fit": "Подходит",
        "russia_fit": "Не требуется", "vacancy_status": "Активна",
        "search_scope": "Входит", "allowed": "Допущена",
        "fit_decision": "Откликаться", "duplicate_status": "Не дубль",
        "stage": "К отклику", "sent_date": "", "cover": "",
    }


def fresh_for(i: int) -> dict:
    return {
        "opportunity_id": id_for(i), "vacancy_id": vacancy_for(i),
        "url": f"https://hh.ru/vacancy/{vacancy_for(i)}",
        "evidence_status": "LIVE", "title": "Exact Live Vacancy",
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }


def form_for(i: int) -> dict:
    return {
        "opportunity_id": id_for(i), "vacancy_id": vacancy_for(i),
        "status": "ELIGIBLE",
        "form": {"vacancy_title": "Exact Live Vacancy", "response_letter_required": False},
    }


def prepared_for(i: int, **changes) -> b.PreparedFork:
    p = b.PreparedFork(
        opportunity_id=id_for(i), vacancy_id=vacancy_for(i),
        target_title="Exact Live Vacancy", fingerprint="sha256:" + "1"*64,
        full_visible_hash="sha256:" + "2"*64,
        master_hash=b.MASTER_HASH, canonical_fingerprint=b.CANONICAL_FINGERPRINT,
        full_visible_verified=True, protected_field_mutations=0,
        full_experience_with_prose=5, skill_count=28, course_count=4,
        education_count=1, language_count=2, cover_text="Fact-backed vacancy-specific cover",
        cover_bindable=True, created=True, pre_send_semantic_pass=True,
        fact_refs=("MASTER:PROFILE:1",),
    )
    return replace(p, **changes)


class FakeBackend:
    def __init__(self, n=10):
        self.rows = {id_for(i): row_for(i) for i in range(42, 42+n)}
        self.live = {id_for(i): fresh_for(i) for i in range(42, 42+n)}
        self.forms = {id_for(i): form_for(i) for i in range(42, 42+n)}
        self.forks = {id_for(i): prepared_for(i) for i in range(42, 42+n)}
        self.logged = set()
        self.prepares = []
        self.stages = []

    def pipeline_rows(self, opp):
        return [self.rows[opp]] if opp in self.rows else []

    def applicationlog_contains(self, opp):
        return opp in self.logged

    def fresh(self, opp):
        return self.live[opp]

    def form(self, opp):
        return self.forms[opp]

    def prepare(self, row, vacancy, form):
        self.prepares.append(row["opportunity_id"])
        return self.forks[row["opportunity_id"]]

    def stage(self, row, h, s, t):
        self.stages.append(row["opportunity_id"])
        return b.StagedReadback(row["opportunity_id"], h, s, t, "Готова", "=IF(...)", True)


def options(n=10, **kw):
    return replace(b.BatchOptions(tuple(id_for(i) for i in range(42,42+n)),
                                  mode="PREPARE_ONLY"), **kw)


def test_multi_ten_items_bounded_to_eight_and_exact_opps():
    backend=FakeBackend()
    result=b.run_batch(options(),backend)
    assert result["status"]=="PASS"
    assert result["counts"]["ready"]==8
    assert result["counts"]["fresh_checks"]==8
    assert result["ready_opps"]==list(backend.rows)[:8]
    assert len(set(backend.prepares))==8
    assert result["application_submits"]==result["pipeline_sent_writes"]==0
    assert result["counts"]["pipeline_q_readback"]==8


@pytest.mark.parametrize("scope", [
    (), ("OPP-0042","OPP-0042"), ("nope",), ("OPP-1",),
])
def test_scope_fail_closed_before_any_backend_access(scope):
    with pytest.raises(b.BatchContractError):
        b.run_batch(replace(options(),opps=scope),FakeBackend())


def test_limits_and_modes_rejected():
    for kw in ({"mode":"SUBMIT_AUTHORIZED"},{"max_ready":9},
               {"max_fresh_checks":14},{"max_candidates":3}):
        with pytest.raises(b.BatchContractError):
            b.run_batch(options(**kw),FakeBackend())


def test_plan_only_no_mutation():
    backend=FakeBackend()
    result=b.run_batch(options(mode="PLAN_ONLY"),backend)
    assert result["status"]=="PLAN_ONLY_COMPLETE"
    assert result["counts"]["planned"]==10
    assert result["counts"]["skipped"]==0
    assert result["counts"]["ready"]==0
    assert result["counts"]["fresh_checks"]==0
    assert backend.prepares==backend.stages==[]


def test_sheet_reorder_exact_id_not_row_index():
    backend=FakeBackend()
    backend.rows[id_for(42)]["row_number"]=12
    backend.rows[id_for(43)]["row_number"]=135
    assert b.run_batch(options(2,max_ready=2),backend)["ready_opps"]==[id_for(42),id_for(43)]


def test_duplicate_pipeline_match_halts():
    backend=FakeBackend()
    backend.pipeline_rows=lambda opp: [backend.rows[opp], backend.rows[opp]]
    r=b.run_batch(options(),backend)
    assert r["status"]=="STOPPED_SAFE"
    assert r["systemic_stop"]=="PIPELINE_EXACT_ID_NOT_UNIQUE"
    assert backend.prepares==[]


def test_applicationlog_and_sent_stages_skipped_without_overwrite():
    backend=FakeBackend()
    backend.logged.add(id_for(42))
    backend.rows[id_for(43)]["stage"]="Отклик отправлен"
    r=b.run_batch(options(4,max_ready=2),backend)
    assert r["counts"]["skipped"]==2
    assert r["ready_opps"]==[id_for(44),id_for(45)]
    assert id_for(42) not in backend.stages and id_for(43) not in backend.stages


def test_closed_and_response_impossible_are_item_local():
    backend=FakeBackend()
    backend.live[id_for(42)]["evidence_status"]="CLOSED"
    backend.forms[id_for(43)]["status"]="SKIPPED_NOT_ELIGIBLE"
    backend.forms[id_for(43)]["reason"]="HH_RESPONSE_NOT_POSSIBLE"
    r=b.run_batch(options(5,max_ready=3),backend)
    assert r["status"]=="PASS" and r["counts"]["skipped"]==2
    assert r["ready_opps"]==[id_for(44),id_for(45),id_for(46)]


def test_stale_freshness_blocks_item_and_continues():
    backend=FakeBackend()
    backend.live[id_for(42)]["observed_at"]="2026-10-01T00:00:00+00:00"
    r=b.run_batch(options(3,max_ready=2),backend)
    assert r["counts"]["blocked"]==1 and r["counts"]["ready"]==2
    assert id_for(42) not in backend.prepares


@pytest.mark.parametrize("change,reason", [
    ({"target_title":"Synonym Title"},"BLOCKED_TITLE_NOT_EXACT"),
    ({"full_experience_with_prose":4},"FULL_VISIBLE_COMPLETENESS_FAILURE"),
    ({"skill_count":27},"FULL_VISIBLE_COMPLETENESS_FAILURE"),
    ({"course_count":3},"FULL_VISIBLE_COMPLETENESS_FAILURE"),
    ({"protected_field_mutations":1},"FULL_VISIBLE_INTEGRITY_FAILURE"),
    ({"full_visible_verified":False},"FULL_VISIBLE_INTEGRITY_FAILURE"),
    ({"master_hash":"sha256:"+"a"*64},"MASTER_OR_CANONICAL_DRIFT"),
    ({"fingerprint":b.CANONICAL_FINGERPRINT},"FORBIDDEN_CANONICAL_OR_LEGACY_FORK"),
    ({"fingerprint":b.LEGACY_FINGERPRINT},"FORBIDDEN_CANONICAL_OR_LEGACY_FORK"),
    ({"fact_refs":()},"MASTER_FACTREF_TRACE_MISSING"),
    ({"unsupported_claims":("Invented budget",)},"UNSUPPORTED_VACANCY_CLAIMS"),
    ({"opportunity_id":"OPP-0043"},"FORK_CROSS_OPP_BINDING"),
])
def test_adversarial_fork_evidence(change,reason):
    backend=FakeBackend()
    backend.forks[id_for(42)]=prepared_for(42,**change)
    r=b.run_batch(options(1,max_ready=1),backend)
    assert r["items"][0]["reason"]==reason
    assert backend.stages==[]


def test_required_cover_never_downgraded_to_na():
    backend=FakeBackend()
    backend.forms[id_for(42)]["form"]["response_letter_required"]=True
    backend.forks[id_for(42)]=prepared_for(42,cover_text=None)
    r=b.run_batch(options(1,max_ready=1),backend)
    assert r["items"][0]["reason"]=="ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE"
    assert backend.stages==[]
    backend.forks[id_for(42)]=prepared_for(42,cover_text="Accepted and traceable")
    backend.rows[id_for(42)]["cover"]="Accepted and traceable"
    r=b.run_batch(options(1,max_ready=1),backend)
    assert r["ready_opps"]==[id_for(42)]


def test_accepted_cover_drift_not_permitted():
    backend=FakeBackend()
    backend.rows[id_for(42)]["cover"]="Approved original"
    backend.forks[id_for(42)]=prepared_for(42,cover_text="Altered")
    r=b.run_batch(options(1,max_ready=1),backend)
    assert r["items"][0]["reason"]=="ACCEPTED_COVER_CHANGED_OR_DOWNGRADED"


def test_form_systemic_stops_before_any_fork():
    backend=FakeBackend()
    backend.forms[id_for(42)]["status"]="STOPPED_SYSTEMIC"
    backend.forms[id_for(42)]["reason"]="SYSTEMIC_HH_FORM_SURFACE:APP_EXTENSION_RUNTIME_UNAVAILABLE"
    r=b.run_batch(options(),backend)
    assert r["status"]=="STOPPED_SAFE" and len(r["items"])==1
    assert r["counts"]["fresh_checks"]==1
    assert backend.prepares==[]


def test_form_local_user_answer_missing_continues():
    backend=FakeBackend()
    backend.forms[id_for(42)]["status"]="BLOCKED_ITEM_LOCAL"
    backend.forms[id_for(42)]["reason"]="MANDATORY_USER_ANSWER_MISSING"
    r=b.run_batch(options(3,max_ready=2),backend)
    assert r["counts"]["blocked"]==1 and r["counts"]["ready"]==2


def test_pipeline_readback_wrong_opp_and_bad_q_stops_or_blocks():
    backend=FakeBackend()
    def wrong(row,h,s,t): return b.StagedReadback("OPP-9999",h,s,t,"Готова","=IF(...)",True)
    backend.stage=wrong
    r=b.run_batch(options(2,max_ready=2),backend)
    assert r["status"]=="STOPPED_SAFE"
    assert r["systemic_stop"]=="PIPELINE_CROSS_OPP_READBACK"
    backend=FakeBackend()
    def bad_q(row,h,s,t): return b.StagedReadback(row["opportunity_id"],h,s,t,"Не готова","=IF(...)",True)
    backend.stage=bad_q
    r=b.run_batch(options(1,max_ready=1),backend)
    assert r["items"][0]["reason"]=="PRE_SEND_FORMULA_Q_NOT_READY"


def test_reuse_restart_does_not_create_forks():
    backend=FakeBackend(n=3)
    for opp in backend.forks:
        backend.forks[opp]=replace(backend.forks[opp],created=False)
    first=b.run_batch(options(3,max_ready=3),backend)
    second=b.run_batch(options(3,max_ready=3),backend)
    assert first["counts"]["fork_reused"]==second["counts"]["fork_reused"]==3
    assert first["counts"]["fork_created"]==second["counts"]["fork_created"]==0






def accepted_editorial_review(opp, vacancy, content):
    return {
        "schema_version": 1, "status": "PASS",
        "opportunity_id": opp, "vacancy_id": vacancy,
        "cover_sha256": "sha256:" + hashlib.sha256(content.encode("utf8")).hexdigest(),
        "canonical_skills": CANONICAL_SKILLS, "project_policy": PROJECT_POLICY,
        "reviewer": "assistant_editorial_manual",
        "reviewed_at": "2026-10-08T11:00:00+00:00",
        "checks": {
            "redaktura": {x: "PASS" for x in REDAKTURA_CHECKS},
            "redpolitika": {x: "PASS" for x in REDPOLITIKA_CHECKS},
        },
        "evidence_note": (
            "Test-only review fixture: verified concrete reader need, chosen facts, "
            "visible paragraph rhythm and accepted cover genre against the exact "
            "opportunity. This is not a real editorial approval for an application."
        ),
    }


def test_future_submit_needs_new_exact_allowlist_and_v2():
    for allow,snap,good in [
        (None,"resume-snapshot:v2:OPP-0042:x",True),
        (frozenset({"OPP-0043"}),"resume-snapshot:v2:OPP-0042:x",True),
        (frozenset({"OPP-0042"}),"resume-snapshot:v1:OPP-0042:x",True),
        (frozenset({"OPP-0042"}),"resume-snapshot:v2:OPP-0042:x",False),
    ]:
        with pytest.raises(b.BatchSystemicStop):
            b.future_submit_guard(opp="OPP-0042",approved_allowlist=allow,
                                  snapshot_reference=snap,exact_fork_verified=good)
    with pytest.raises(b.BatchSystemicStop,match="EXACT_MANDATORY_COVER_BINDING_REQUIRED"):
        b.future_submit_guard(opp="OPP-0042",approved_allowlist=frozenset({"OPP-0042"}),
                              snapshot_reference="resume-snapshot:v2:OPP-0042:RSNAP2-abc:sha256:abc",
                              exact_fork_verified=True,exact_cover_bound=False)
    example=("Здравствуйте!\n\n"
             "В OSMI Cards координировал B2B IT-проекты и задачи команды.\n\n"
             "В Tapper улучшал процессы подключения и согласования запуска.\n\n"
             "Буду рад обсудить мой опыт и ваши задачи на интервью.")
    with pytest.raises(b.BatchSystemicStop,match="EXACT_MANDATORY_EDITORIAL_REVIEW_REQUIRED"):
        b.future_submit_guard(
            opp="OPP-0042",approved_allowlist=frozenset({"OPP-0042"}),
            snapshot_reference="resume-snapshot:v2:OPP-0042:RSNAP2-abc:sha256:abc",
            exact_fork_verified=True,exact_cover_bound=True,cover_text=example)
    b.future_submit_guard(
        opp="OPP-0042",approved_allowlist=frozenset({"OPP-0042"}),
        snapshot_reference="resume-snapshot:v2:OPP-0042:RSNAP2-abc:sha256:abc",
        exact_fork_verified=True,exact_cover_bound=True,cover_text=example,
        vacancy_id="134681533",
        editorial_review=accepted_editorial_review("OPP-0042","134681533",example))
    assert b.future_submission_pacing_seconds("SUBMITTED_CONFIRMED")==5
    assert b.future_submission_pacing_seconds("NOT_SUBMITTED_CONFIRMED")==0
    with pytest.raises(b.BatchSystemicStop):
        b.future_submission_pacing_seconds("SUBMISSION_STATE_AMBIGUOUS")


def test_future_submit_cannot_use_hash_and_bound_cover_as_substitute_for_format():
    bad="В OSMI Cards координирую B2B IT-проекты. " \
        "В Tapper улучшал процессы подключения. " \
        "Буду рад обсудить мой опыт и ваши задачи на интервью."
    with pytest.raises(b.BatchSystemicStop,match="EXACT_MANDATORY_COVER_FORMAT_REQUIRED"):
        b.future_submit_guard(
            opp="OPP-0065",approved_allowlist=frozenset({"OPP-0065"}),
            snapshot_reference="resume-snapshot:v2:OPP-0065:RSNAP2-abc:sha256:abc",
            exact_fork_verified=True,exact_cover_bound=True,cover_text=bad)
