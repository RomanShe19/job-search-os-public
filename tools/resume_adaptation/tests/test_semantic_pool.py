"""Adversarial #137 semantic pool and operator tests (synthetic only)."""
import hashlib
from datetime import datetime, timezone

import pytest

from resume_adaptation.batch_execution import BatchSystemicStop, StagedReadback
from resume_adaptation.cover_editorial_gate import (
    CANONICAL_SKILLS, PROJECT_POLICY, REDAKTURA_CHECKS, REDPOLITIKA_CHECKS,
)
from resume_adaptation.semantic_pool import (
    PoolBlock, PoolStop, QualifiedJD, ResumeFamily,
    SlotProof, SlotState, guard_exact_immutable_readback,
    guard_many_opps_one_slot, require_materialization_approval,
    require_per_opp_cover, route_family,
)
from resume_adaptation.semantic_operator import (
    OperatorOptions, execute,
)

HASH = "sha256:" + "a" * 64
MASTER = "sha256:" + "b" * 64
RESUME_ID = "c" * 32
FACTS = frozenset({"MASTER-1", "MASTER-2", "MASTER-3"})


def slot(state=SlotState.FROZEN_ACTIVE, **kwargs):
    base = dict(hh_resume_id=RESUME_ID, title="Менеджер IT-проектов",
                state=state, full_visible_sha256=HASH, master_sha256=MASTER,
                history_scope="SUB-0001:CONFIRMED_EXACT",
                first_used_opp="OPP-0001", full_visible_verified=True)
    base.update(kwargs)
    return SlotProof(**base)


def family(**kwargs):
    args = dict(family_id="it_delivery", version=1,
                professional_title="Менеджер IT-проектов",
                slot=slot(), core_requirements=frozenset({"delivery", "integrations"}),
                fact_refs=frozenset({"MASTER-1", "MASTER-2"}),
                excluded_requirements=frozenset({"medical_license"}))
    args.update(kwargs)
    return ResumeFamily(**args)


def jd(opp="OPP-0042", vacancy="136958019", **kwargs):
    args = dict(opportunity_id=opp, vacancy_id=vacancy,
                current_title="Руководитель проектов интеграции",
                core_requirements=frozenset({"delivery", "integrations"}),
                evidence_refs={"delivery": ("MASTER-1",), "integrations": ("MASTER-2",)},
                observed_at=datetime.now(timezone.utc).isoformat(),
                qualification_reviewed=True, source_status="LIVE")
    args.update(kwargs)
    return QualifiedJD(**args)


def test_routes_two_distinct_titles_to_same_frozen_id_without_edit():
    f = family()
    a = route_family(jd(), (f,), master_facts=FACTS, master_sha256=MASTER)
    b = route_family(jd("OPP-0057", "136281071", current_title="Финтех PM"),
                     (f,), master_facts=FACTS, master_sha256=MASTER)
    assert a.hh_resume_id == b.hh_resume_id == RESUME_ID
    assert a.family_id == b.family_id
    guard_many_opps_one_slot((a, b), frozen=f.slot,
                             observed_sha_by_opp={"OPP-0042": HASH, "OPP-0057": HASH})


@pytest.mark.parametrize("change", ["full_hash", "title", "resume_id", "mutation"])
def test_frozen_resume_rejects_all_direct_or_indirect_edits(change):
    f = family()
    a = route_family(jd(), (f,), master_facts=FACTS, master_sha256=MASTER)
    kwargs = dict(assignment=a, slot=f.slot, actual_hh_resume_id=RESUME_ID,
                  actual_title=f.slot.title, actual_full_visible_sha256=HASH,
                  master_sha256=MASTER, observed_full_visible_verified=True)
    if change == "full_hash":
        kwargs["actual_full_visible_sha256"] = "sha256:" + "d" * 64
    elif change == "title":
        kwargs["actual_title"] = "Переименовано"
    elif change == "resume_id":
        kwargs["actual_hh_resume_id"] = "e" * 32
    else:
        kwargs["requested_mutations"] = ("SHARED_PROFILE_SYNC",)
    with pytest.raises(PoolStop):
        guard_exact_immutable_readback(**kwargs)


def test_unpublished_unknown_is_not_free_even_after_rejection():
    with pytest.raises(PoolStop, match="APPROVAL_REQUIRED"):
        require_materialization_approval(
            slot(SlotState.UNKNOWN_HOLD, history_scope="NONE",
                 first_used_opp=None), allowed_exact_ids=frozenset({RESUME_ID}))
    with pytest.raises(PoolStop, match="UNPUBLISHED_NOT_PROOF"):
        slot(SlotState.FREE_VERIFIED, history_scope="DRAFT_UNPUBLISHED",
             first_used_opp=None).validate()


def test_positive_free_requires_exact_id_allowlist():
    free = slot(SlotState.FREE_VERIFIED,
                history_scope="HH_AND_SHEETS_CONFIRMED_NO_USE",
                first_used_opp=None)
    with pytest.raises(PoolStop):
        require_materialization_approval(free, allowed_exact_ids=frozenset())
    require_materialization_approval(free, allowed_exact_ids=frozenset({RESUME_ID}))


def test_unsupported_central_requirement_and_soft_synonym_never_route():
    f = family()
    with pytest.raises(PoolBlock, match="CENTRAL_MUST_HAVE"):
        route_family(jd(unsupported_central=frozenset({"security_admin"})), (f,),
                     master_facts=FACTS, master_sha256=MASTER)
    with pytest.raises(PoolBlock, match="FAMILY_NOT_SUPPORTED"):
        route_family(jd(core_requirements=frozenset({"delivery", "unproved_stack"}),
                        evidence_refs={"delivery": ("MASTER-1",),
                                       "unproved_stack": ("MASTER-3",)}), (f,),
                     master_facts=FACTS, master_sha256=MASTER)


def test_operator_requires_actual_must_have_review_and_user_owned_communication_proof():
    f = family()
    base = dict(master_facts=FACTS, master_sha256=MASTER)
    with pytest.raises(PoolBlock, match="JD_MUST_HAVE_DESIRABLE_REVIEW_MISSING"):
        route_family(jd(qualification_reviewed=False), (f,), **base)
    with pytest.raises(PoolBlock, match="USER_OWNED_MECHANIC_UNCONFIRMED"):
        route_family(
            jd(user_owned_requirements=frozenset({"phone_zoom_availability"}),
               desirable_requirements=frozenset({"seo_agency_experience"})),
            (f,), **base,
        )
    # Desirable SEO is not a central must-have. Applicant mechanics require
    # separate explicit evidence, not an inferred master experience fact.
    assigned = route_family(
        jd(user_owned_requirements=frozenset({"phone_zoom_availability"}),
           user_owned_confirmed=frozenset({"phone_zoom_availability"}),
           desirable_requirements=frozenset({"seo_agency_experience"})),
        (f,), **base,
    )
    assert assigned.hh_resume_id == RESUME_ID
    with pytest.raises(PoolBlock, match="JD_REQUIREMENT_CLASSIFICATION_CONFLICT"):
        route_family(
            jd(desirable_requirements=frozenset({"delivery"})), (f,), **base,
        )
    with pytest.raises(PoolBlock, match="JD_USER_CONFIRMATION_OUTSIDE_SCOPE"):
        route_family(
            jd(user_owned_confirmed=frozenset({"phone_zoom_availability"})),
            (f,), **base,
        )


def test_operator_blocks_unattested_calls_before_hh_and_sheets():
    provider = FakeProvider([row("OPP-0080", "136999834")])
    provider.fresh_qualified_jd = lambda opp: jd(
        opp, "136999834",
        user_owned_requirements=frozenset({"phone_zoom_availability"}),
        desirable_requirements=frozenset({"seo_agency_experience"}),
    )
    result = execute(
        OperatorOptions(("OPP-0080",), "issue137-availability-gate", "PREPARE_ONLY"),
        provider, families=(family(),), master_facts=FACTS,
        master_sha256=MASTER,
    )
    assert result["items"][0]["reason"] == "USER_OWNED_MECHANIC_UNCONFIRMED"
    assert result["ready"] == 0
    assert result["hh_cover_binds"] == result["hstq_live_readbacks"] == 0
    assert provider.stage_calls == []


def test_no_evidence_or_ambiguous_top1_block():
    f = family()
    with pytest.raises(PoolBlock):
        route_family(jd(evidence_refs={"delivery": ("MASTER-1",)}), (f,),
                     master_facts=FACTS, master_sha256=MASTER)
    other = family(family_id="second_family")
    with pytest.raises(PoolBlock, match="AMBIGUOUS_TOP1"):
        route_family(jd(), (f, other), master_facts=FACTS, master_sha256=MASTER)


def test_cross_opp_duplicate_or_hash_drift_cannot_be_multi_opp_proof():
    f = family()
    a = route_family(jd(), (f,), master_facts=FACTS, master_sha256=MASTER)
    with pytest.raises(PoolStop):
        guard_many_opps_one_slot((a, a), frozen=f.slot,
                                 observed_sha_by_opp={"OPP-0042": HASH})
    b = route_family(jd("OPP-0057", "136281071"), (f,),
                     master_facts=FACTS, master_sha256=MASTER)
    with pytest.raises(PoolStop):
        guard_many_opps_one_slot((a, b), frozen=f.slot,
                                 observed_sha_by_opp={"OPP-0042": HASH,
                                                      "OPP-0057": "sha256:" + "e" * 64})


COVER = ("Здравствуйте!\n\nВ OSMI Cards координирую B2B-внедрения и интеграции.\n\n"
         "В Tapper контролировал подготовку к запуску платёжного продукта.\n\n"
         "Буду рад обсудить мой опыт и ваши задачи на интервью.")


def review(opp, vacancy, cover=COVER, both=True):
    return {
        "schema_version": 1, "status": "PASS", "opportunity_id": opp,
        "vacancy_id": vacancy,
        "cover_sha256": "sha256:" + hashlib.sha256(cover.encode("utf8")).hexdigest(),
        "canonical_skills": CANONICAL_SKILLS,
        "project_policy": PROJECT_POLICY, "reviewer": "assistant_editorial_manual",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "checks": {
            "redaktura": {k: "PASS" for k in REDAKTURA_CHECKS},
            **({"redpolitika": {k: "PASS" for k in REDPOLITIKA_CHECKS}} if both else {}),
        },
        "evidence_note": "Manual factual editorial review; vacancy duties were checked against accepted master references and no unsupported experience was added.",
    }


def test_both_editorial_skills_and_exact_vacancy_cover_required():
    require_per_opp_cover(opp="OPP-0042", vacancy_id="136958019",
                          cover=COVER, editorial_review=review("OPP-0042", "136958019"),
                          observed_bound_cover=COVER)
    with pytest.raises(ValueError, match="TWO_SKILLS_REQUIRED"):
        require_per_opp_cover(opp="OPP-0042", vacancy_id="136958019",
                              cover=COVER, editorial_review=review("OPP-0042", "136958019", both=False),
                              observed_bound_cover=COVER)
    with pytest.raises(ValueError, match="PAYLOAD_OR_OPP_DRIFT"):
        require_per_opp_cover(opp="OPP-0042", vacancy_id="136958019",
                              cover=COVER, editorial_review=review("OPP-0057", "136281071"),
                              observed_bound_cover=COVER)
    with pytest.raises(PoolStop, match="NOT_BOUND_EXACT"):
        require_per_opp_cover(opp="OPP-0042", vacancy_id="136958019",
                              cover=COVER, editorial_review=review("OPP-0042", "136958019"),
                              observed_bound_cover="different")


def row(opp, vacancy):
    return dict(opportunity_id=opp, url=f"https://hh.ru/vacancy/{vacancy}",
                source_class="hh.ru", priority="P1",
                geography_fit="Подходит", russia_fit="Не требуется",
                vacancy_status="Активна", search_scope="Входит", allowed="Допущена",
                fit_decision="Откликаться", duplicate_status="Не дубль",
                stage="К отклику", sent_date=None)


class FakeProvider:
    """Synthetic only; NEVER live staging or HH authorization."""

    def __init__(self, rows):
        self.rows = rows
        self.logged = set()
        self.stage_calls = []
        self.hh_writes = 0

    def pipeline_rows(self, opp):
        return [r for r in self.rows if r["opportunity_id"] == opp]

    def applicationlog_contains(self, opp):
        return opp in self.logged

    def fresh_qualified_jd(self, opp):
        r = self.pipeline_rows(opp)[0]
        return jd(opp, r["url"].split("/")[-1])

    def hh_form(self, opp, vacancy_id):
        return {"vacancy_id": vacancy_id,
                "vacancy_title": self.fresh_qualified_jd(opp).current_title,
                "already_applied": False,
                # Deliberately contradict the old HH initial-state flag:
                # genuine expanded UI identity is authoritative.
                "response_allowed": False, "response_impossible": True,
                "chooser_observation_state": "EXPANDED_READ_ONLY",
                "candidate_resume_ids": (RESUME_ID,),
                "selected_resume_id": RESUME_ID}

    def observed_frozen_resume(self, hh_resume_id):
        return dict(hh_resume_id=hh_resume_id, title="Менеджер IT-проектов",
                    full_visible_sha256=HASH, full_visible_verified=True)

    def reviewed_cover(self, opp, vacancy_id):
        # This review is synthetic and not accepted as a real editorial decision.
        cover = COVER.replace("координирую B2B", f"координирую B2B {opp}")
        return cover, review(opp, vacancy_id, cover=cover)

    def bind_cover(self, opp, vacancy_id, assignment, cover):
        return cover

    def stage_hst(self, row, date, version, cover):
        self.stage_calls.append(row["opportunity_id"])
        return StagedReadback(row["opportunity_id"], date, version, cover,
                              "Готова", "=IF(AND(H1,S1,T1),\"Готова\",\"\")", True)


def test_operator_synthetic_two_ready_same_frozen_id_and_true_q_contract():
    provider = FakeProvider([row("OPP-0042", "136958019"),
                             row("OPP-0057", "136281071")])
    result = execute(OperatorOptions(("OPP-0042", "OPP-0057"),
                                      "issue137-test", "PREPARE_ONLY",
                                      max_ready=2),
                     provider, families=(family(),), master_facts=FACTS,
                     master_sha256=MASTER)
    assert result["ready"] == 2
    assert result["hstq_live_readbacks"] == 2
    assert [i["hh_resume_id"] for i in result["items"]] == [RESUME_ID, RESUME_ID]
    assert result["application_submits"] == 0
    assert result["q_direct_writes"] == 0
    assert result["status"] == "SIMULATED_ONLY"  # Never an actual production PASS


def test_editorial_host_safety_refusal_is_systemic_stop_not_a_fake_pass():
    provider = FakeProvider([row("OPP-0080", "136999834")])

    def denied_review(opp, vacancy):
        raise BatchSystemicStop("EDITORIAL_HOST_SAFETY_REFUSED")

    provider.reviewed_cover = denied_review
    result = execute(
        OperatorOptions(("OPP-0080",), "issue137-editorial-refused", "PREPARE_ONLY"),
        provider, families=(family(),), master_facts=FACTS,
        master_sha256=MASTER,
    )
    assert result["status"] == "STOPPED_SAFE"
    assert result["systemic_stop"] == "EDITORIAL_HOST_SAFETY_REFUSED"
    assert result["ready"] == result["hh_cover_binds"] == 0
    assert result["hstq_live_readbacks"] == result["application_submits"] == 0
    assert provider.stage_calls == []


def test_operator_plan_only_zero_mutations_and_rejected_submit_mode():
    provider = FakeProvider([row("OPP-0042", "136958019")])
    result = execute(OperatorOptions(("OPP-0042",), "issue137-safe"),
                     provider, families=(), master_facts=FACTS,
                     master_sha256=MASTER)
    assert result["status"] == "PLAN_ONLY_COMPLETE"
    assert result["ready"] == 0 and result["hstq_live_readbacks"] == 0
    assert provider.stage_calls == []
    with pytest.raises(ValueError, match="SUBMIT_REQUIRES_NEW"):
        OperatorOptions(("OPP-0042",), "issue137-safe", "SUBMIT_AUTHORIZED").validate()


def test_duplicate_scope_and_conflicting_pipeline_row_stop():
    with pytest.raises(ValueError, match="OPP_SCOPE_INVALID"):
        OperatorOptions(("OPP-0042", "OPP-0042"), "issue137-safe").validate()
    provider = FakeProvider([row("OPP-0042", "136958019"),
                             row("OPP-0042", "136958019")])
    result = execute(OperatorOptions(("OPP-0042",), "issue137-safe"),
                     provider, families=(), master_facts=FACTS, master_sha256=MASTER)
    assert result["status"] == "STOPPED_SAFE"
    assert result["systemic_stop"] == "PIPELINE_EXACT_ROW_NOT_UNIQUE"

def test_recent_months_user_permission_does_not_prove_never_submitted():
    """A screenshot and no sends 'in recent months' is not all-time history."""
    recent_only = slot(
        SlotState.FREE_VERIFIED, history_scope="USER_CONFIRMED_RECENT_MONTHS_ONLY",
        first_used_opp=None,
    )
    with pytest.raises(PoolStop, match="UNPUBLISHED_NOT_PROOF_OF_FREE_SLOT"):
        require_materialization_approval(
            recent_only, allowed_exact_ids=frozenset({RESUME_ID}),
        )


def test_reserved_pre_send_slot_supports_two_unsent_distinct_opps():
    """A new unsent HH family can serve two PRE_SEND drafts without fake history."""
    reserved = slot(
        SlotState.RESERVED_PRE_SEND,
        first_used_opp=None,
        history_scope="HH_AND_SHEETS_CONFIRMED_NO_USE",
    )
    f = family(slot=reserved)
    a = route_family(jd(), (f,), master_facts=FACTS, master_sha256=MASTER)
    b = route_family(
        jd("OPP-0067", "136400333", current_title="B2B IT Account Manager"),
        (f,), master_facts=FACTS, master_sha256=MASTER,
    )
    guard_many_opps_one_slot(
        (a, b), frozen=reserved,
        observed_sha_by_opp={"OPP-0042": HASH, "OPP-0067": HASH},
    )
    assert a.hh_resume_id == b.hh_resume_id
    assert reserved.first_used_opp is None


@pytest.mark.parametrize(
    ("history_scope", "first_used_opp"),
    [
        ("UNKNOWN_DRAFT", None),
        ("HH_AND_SHEETS_CONFIRMED_NO_USE", "OPP-0001"),
        ("USER_ALL_TIME_ATTESTED_CURRENT_12_DRAFT_IDS", "OPP-0001"),
    ],
)
def test_reserved_slot_rejects_missing_clean_no_send_evidence(history_scope, first_used_opp):
    with pytest.raises(PoolStop, match="PRE_SEND_SLOT_NO_SUBMISSION_PROOF_REQUIRED"):
        slot(
            SlotState.RESERVED_PRE_SEND,
            history_scope=history_scope,
            first_used_opp=first_used_opp,
        ).validate()



@pytest.mark.parametrize(
    ("patch", "expected_reason"),
    [
        ({"chooser_observation_state": "NOT_FOUND"}, "HH_ACTUAL_CHOOSER_UNVERIFIED"),
        ({"chooser_observation_state": "UNVERIFIED_LEGACY"}, "HH_ACTUAL_CHOOSER_UNVERIFIED"),
        ({"candidate_resume_ids": ()}, "HH_EXACT_RESUME_NOT_PRESENT_IN_CHOOSER"),
        ({"selected_resume_id": "other-id"}, "HH_EXACT_RESUME_NOT_SELECTED_IN_UI"),
    ],
)
def test_operator_does_not_write_when_real_chooser_exact_identity_is_unproven(
    patch, expected_reason,
):
    provider = FakeProvider([row("OPP-0057", "136281071")])
    real_form = provider.hh_form

    def altered_form(opp, vacancy):
        return {**real_form(opp, vacancy), **patch}

    provider.hh_form = altered_form
    result = execute(
        OperatorOptions(("OPP-0057",), "issue137-actual-ui-gate", "PREPARE_ONLY"),
        provider, families=(family(),), master_facts=FACTS,
        master_sha256=MASTER,
    )
    assert result["items"][0]["status"] == "BLOCKED_ITEM_LOCAL"
    assert result["items"][0]["reason"] == expected_reason
    assert result["ready"] == 0
    assert result["hh_cover_binds"] == result["hstq_live_readbacks"] == 0
    assert result["application_submits"] == 0
    assert provider.stage_calls == []


def test_operator_respects_actual_ui_not_stale_initial_response_flag():
    provider = FakeProvider([row("OPP-0057", "136281071")])
    result = execute(
        OperatorOptions(("OPP-0057",), "issue137-user-ui-proof", "PREPARE_ONLY", max_ready=1),
        provider, families=(family(),), master_facts=FACTS,
        master_sha256=MASTER,
    )
    assert result["ready"] == 1
    assert result["items"][0]["status"] == "READY"
    assert result["status"] == "SIMULATED_ONLY"
    assert provider.hh_form("OPP-0057", "136281071")["response_allowed"] is False
    assert provider.stage_calls == ["OPP-0057"]
