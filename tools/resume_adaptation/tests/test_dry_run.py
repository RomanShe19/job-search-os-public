from dataclasses import replace

import pytest

from resume_adaptation.dry_run import DryRunItemState, run_hh_planning_dry_run
from resume_adaptation.errors import DryRunError
from resume_adaptation.hh_verification_adapter import (
    HHRequirementEvidence,
    HHVerificationEvidence,
)
from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationOperation,
    ApplicationChannel,
    Fact,
    MasterSnapshot,
    OperationType,
    PipelineOpportunityRecord,
)
from resume_adaptation.semantic_planner import (
    ADAPTER_REF,
    CONTRACT_DIGEST,
    SemanticPlan,
    SemanticPlannerError,
)


def _master() -> MasterSnapshot:
    fact = Fact(
        fact_id="EXP-1",
        text="Delivered B2B IT implementations.",
        source_locator="master:experience:1",
        source_revision="rev-1",
        section_id="EXPERIENCE",
    )
    return MasterSnapshot("doc-1", "rev-1", "sha256:master", {fact.fact_id: fact})


def _record(opportunity_id: str, vacancy_id: str) -> PipelineOpportunityRecord:
    return PipelineOpportunityRecord(
        row_number=int(vacancy_id) + 100,
        company="Example",
        vacancy_title="Delivery Manager",
        source="HeadHunter",
        source_class="HH",
        vacancy_url=f"https://hh.ru/vacancy/{vacancy_id}",
        checked_at="10.09.2026",
        vacancy_status="Активна",
        fit_decision="Откликаться",
        readiness="Не готова",
        adaptation_label="Лёгкая",
        resume_version="",
        stage="К отклику",
        opportunity_id=opportunity_id,
        priority="P1",
        application_channel=ApplicationChannel.HEADHUNTER,
        blockers=(),
    )


def _evidence(vacancy_id: str) -> HHVerificationEvidence:
    return HHVerificationEvidence(
        verification_id=f"verify-{vacancy_id}",
        run_completed_at="2026-09-10T07:00:00+00:00",
        source_qualification_id="qual-1",
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title="Delivery Manager",
        company_name="Example",
        source_state="PREPARATION_REQUIRED",
        vacancy_status="LIVE",
        qualification_state="ACTIONABLE",
        verified_at="2026-09-10T06:30:00+00:00",
        evidence_digest="sha256:" + vacancy_id.zfill(64),
        fit="APPLY",
        cv_adaptation="LIGHT",
        final_verifier=None,
        requirements=(
            HHRequirementEvidence(
                requirement_ref=f"HHREQ-{vacancy_id}-01",
                requirement="B2B IT implementation delivery",
                assessment="CONFIRMED",
            ),
        ),
        within_exact_ttl=True,
    )


def _metadata(**extra) -> dict[str, object]:
    return {
        "adapter_ref": ADAPTER_REF,
        "contract_digest": CONTRACT_DIGEST,
        "tools_used": 0,
        **extra,
    }


def _light_planner(opportunity, evidence, master):
    operation = AdaptationOperation(
        op_id=f"OP-{evidence.vacancy_id}",
        type=OperationType.EMPHASIZE,
        section_id="EXPERIENCE",
        fact_refs=("EXP-1",),
        vacancy_requirement_refs=(f"HHREQ-{evidence.vacancy_id}-01",),
        rationale="Directly relevant existing experience.",
    )
    return (
        SemanticPlan(
            decision=AdaptationDecision.LIGHT_ADAPTATION,
            operations=(operation,),
            material_gaps=(),
            reason="Use the existing implementation evidence.",
        ),
        _metadata(secret="must-not-leak"),
    )


def test_successful_read_only_p1_run_proposes_repeated_light_variant() -> None:
    report = run_hh_planning_dry_run(
        (_record("OPP-1", "1"), _record("OPP-2", "2")),
        (_evidence("1"), _evidence("2")),
        _master(),
        planner=_light_planner,
    )
    assert report.write_mode == "READ_ONLY"
    assert report.external_write_count == 0
    assert report.summary["planned"] == 2
    assert report.summary["light"] == 2
    assert report.summary["eligible_variant_proposals"] == 1
    assert report.reuse_groups[0].opportunity_ids == ("OPP-1", "OPP-2")
    assert report.reuse_groups[0].requires_human_approval is True
    assert "secret" not in report.items[0].planner_metadata


def test_semantic_decision_override_is_the_spec_decision() -> None:
    def planner(opportunity, evidence, master):
        return (
            SemanticPlan(
                decision=AdaptationDecision.MASTER_SUFFICIENT,
                operations=(),
                material_gaps=(),
                reason="Master is sufficient.",
            ),
            _metadata(),
        )

    report = run_hh_planning_dry_run(
        (_record("OPP-1", "1"),),
        (_evidence("1"),),
        _master(),
        planner=planner,
    )
    item = report.items[0]
    assert item.source_cv_adaptation == "LIGHT"
    assert item.runtime_decision is AdaptationDecision.MASTER_SUFFICIENT
    assert item.spec is not None
    assert item.spec.decision is AdaptationDecision.MASTER_SUFFICIENT
    assert report.summary["master_sufficient"] == 1


def test_invalid_planner_plan_is_caught_by_spec_verifier() -> None:
    def planner(opportunity, evidence, master):
        return (
            SemanticPlan(
                decision=AdaptationDecision.LIGHT_ADAPTATION,
                operations=(),
                material_gaps=(),
                reason="Invalid injected plan.",
            ),
            _metadata(),
        )

    report = run_hh_planning_dry_run(
        (_record("OPP-1", "1"),),
        (_evidence("1"),),
        _master(),
        planner=planner,
    )
    assert report.items[0].state is DryRunItemState.SPEC_FAILED
    assert report.items[0].verification is not None
    assert "ADAPTATION_HAS_NO_OPERATIONS" in report.items[0].verification.errors
    assert report.items[0].plan_signature is None


def test_item_level_planner_failure_isolated() -> None:
    def planner(opportunity, evidence, master):
        if evidence.vacancy_id == "1":
            raise SemanticPlannerError("PLANNER_OPERATION_UNKNOWN_FACT_REF")
        return _light_planner(opportunity, evidence, master)

    report = run_hh_planning_dry_run(
        (_record("OPP-1", "1"), _record("OPP-2", "2")),
        (_evidence("1"), _evidence("2")),
        _master(),
        planner=planner,
    )
    assert report.summary["planner_failed"] == 1
    assert report.summary["planned"] == 1


def test_systemic_planner_failure_trips_batch_circuit_breaker() -> None:
    def planner(opportunity, evidence, master):
        raise SemanticPlannerError("PLANNER_RUNTIME_VERSION_UNREVIEWED")

    with pytest.raises(DryRunError, match="DRY_RUN_SYSTEMIC_PLANNER_FAILURE"):
        run_hh_planning_dry_run(
            (_record("OPP-1", "1"), _record("OPP-2", "2")),
            (_evidence("1"), _evidence("2")),
            _master(),
            planner=planner,
        )


def test_unreviewed_planner_metadata_fails_closed() -> None:
    def planner(opportunity, evidence, master):
        plan, _metadata_value = _light_planner(opportunity, evidence, master)
        return plan, {"adapter_ref": "unreviewed", "contract_digest": "bad", "tools_used": 1}

    with pytest.raises(DryRunError, match="DRY_RUN_PLANNER_METADATA_CONTRACT_MISMATCH"):
        run_hh_planning_dry_run(
            (_record("OPP-1", "1"),),
            (_evidence("1"),),
            _master(),
            planner=planner,
        )


def test_duplicate_opportunity_id_fails_before_any_model_call() -> None:
    calls = 0

    def planner(opportunity, evidence, master):
        nonlocal calls
        calls += 1
        return _light_planner(opportunity, evidence, master)

    with pytest.raises(DryRunError, match="DRY_RUN_DUPLICATE_OPPORTUNITY_ID"):
        run_hh_planning_dry_run(
            (_record("OPP-1", "1"), _record("OPP-1", "2")),
            (_evidence("1"), _evidence("2")),
            _master(),
            planner=planner,
        )
    assert calls == 0


def test_duplicate_hh_vacancy_id_fails_entire_collision_set_before_model_call() -> None:
    calls = 0

    def planner(opportunity, evidence, master):
        nonlocal calls
        calls += 1
        return _light_planner(opportunity, evidence, master)

    with pytest.raises(DryRunError, match="DRY_RUN_DUPLICATE_HH_VACANCY_ID"):
        run_hh_planning_dry_run(
            (_record("OPP-1", "1"), _record("OPP-2", "1")),
            (_evidence("1"),),
            _master(),
            planner=planner,
        )
    assert calls == 0


def test_blocked_pipeline_item_never_reaches_planner() -> None:
    calls = 0

    def planner(opportunity, evidence, master):
        nonlocal calls
        calls += 1
        return _light_planner(opportunity, evidence, master)

    blocked = replace(
        _record("OPP-0036", "36"),
        vacancy_url="",
        blockers=("MISSING_EXACT_URL",),
    )
    report = run_hh_planning_dry_run(
        (blocked,),
        (),
        _master(),
        planner=planner,
    )
    assert calls == 0
    assert report.candidate_count == 1
    assert report.blocking_issue_count == 1
    assert report.summary["planned"] == 0


def test_context_hash_depends_only_on_input_context_not_model_output() -> None:
    first = run_hh_planning_dry_run(
        (_record("OPP-1", "1"),),
        (_evidence("1"),),
        _master(),
        planner=_light_planner,
    )

    def master_planner(opportunity, evidence, master):
        return (
            SemanticPlan(
                decision=AdaptationDecision.MASTER_SUFFICIENT,
                operations=(),
                material_gaps=(),
                reason="Master sufficient.",
            ),
            _metadata(),
        )

    second = run_hh_planning_dry_run(
        (_record("OPP-1", "1"),),
        (_evidence("1"),),
        _master(),
        planner=master_planner,
    )
    assert first.context_hash == second.context_hash
