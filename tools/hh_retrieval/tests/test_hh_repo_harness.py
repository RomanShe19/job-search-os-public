from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
HH_ROOT = ROOT / "tools" / "hh_retrieval"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_root_agent_router_is_compact_and_routes_current_hh_state() -> None:
    router = ROOT / "AGENTS.md"
    assert router.is_file()
    text = _text(router)

    assert len(text.splitlines()) <= 160
    assert (ROOT / "research/process/INDEX.md").is_file()
    for contract in (
        "research/process/INDEX.md",
        "JOB_SEARCH_OS_MODE_B_EXECUTION_PLAN_2026-12-03.md",
        "HH_FOUR_ACTION_OPERATOR_PRODUCT_DECISION_2026-10-16.md",
        "HH_CHROMIUM_EXTENSION_TRANSPORT_LOCK_2026-10-04.md",
        "HH_VPS_CHROMIUM_AUTHORIZATION_2026-10-16.md",
        "tools/hh_retrieval/AGENTS.md",
    ):
        assert contract in text
    for invariant in (
        "Setka и GetMatch — RETIRED (2026-12-03)",
        "Auto-apply отсутствует",
        "Pipeline L", "последний фактически проверенный статус",
        "ApplicationLog", "supersedes_submission_id", "write → read-back",
        "Freshness barrier", "Challenge/CAPTCHA", "WebDriver/CDP",
        "cookies", "authorization headers", "DPAPI vault",
        "не заменять его прямым", "read transport не создаёт HH write authority",
    ):
        assert invariant in text


def test_current_hh_override_records_released_workers6_and_s0_next() -> None:
    text = _text(ROOT / "research" / "process" / "CURRENT_STATE_HH_OVERRIDE_2026-09-08.md")

    assert "POST-MVP G0–G7 CLOSED" in text
    assert "ISSUE #20 CLOSED" in text
    assert "WORKERS=6 RELEASED" in text
    assert "STABILIZATION EXECUTION NOT STARTED" in text
    assert "S0 NEXT" in text
    assert "3702 = 2064 NEW + 1638 CHANGED" in text
    assert "3692 semantic completed / 0 pending / 10 history duplicate" in text
    assert "186" in text and "all unique" in text
    assert "169 resolved / 17 no-target / 0 pending" in text
    assert "semantic_workers=6" in text
    assert "56c711b62796f83aad2a9e3fef4a31976aa55b57" in text
    assert "469f0dc19ef75b41a195212ecace5f28cddb88d0" in text
    assert "67.5145s" in text
    assert "CURRENT_STATE_HH_OVERRIDE_2026-09-05_STAGE7.md" in text
    assert "auto-apply" in text.lower()


def test_workers6_release_acceptance_is_exact_head_bound() -> None:
    text = _text(
        ROOT
        / "research"
        / "process"
        / "HH_WORKERS_6_PRODUCTIONIZATION_ACCEPTANCE_2026-09-08.md"
    )

    assert "RELEASED TO `main` / PASS" in text
    assert "PR #35" in text
    assert "56c711b62796f83aad2a9e3fef4a31976aa55b57" in text
    assert "469f0dc19ef75b41a195212ecace5f28cddb88d0" in text
    assert "240 = 120 NEW + 120 CHANGED" in text
    assert "240/240" in text
    assert "failure markers `0`" in text
    assert "incomplete attempts `0`" in text
    assert "67.5145s" in text
    assert "semantic_workers=6" in text
    assert "jit_limit<=20" in text
    assert "HH_WORKERS_6_PRODUCTIONIZATION_GATE_PASS" in text


def test_post_mvp_closeout_records_g7_issue20_and_workers6_release() -> None:
    text = _text(ROOT / "research" / "process" / "HH_OPERATOR_POST_MVP_CLOSEOUT_2026-09-08.md")

    assert "CLOSED THROUGH G7" in text
    assert "ISSUE #20 CLOSED" in text
    assert "WORKERS=6 RELEASED" in text
    assert "3702 = 2064 NEW + 1638 CHANGED" in text
    assert "3692 completed / 0 pending / 10 HISTORY_DUPLICATE" in text
    assert "186" in text and "all unique" in text
    assert "169 resolved / 17 no-target / 0 pending" in text
    assert "Issue #20 is closed as completed" in text
    assert "1.8431x" in text
    assert "38.7729s" in text
    assert "PR #35" in text
    assert "67.5145s" in text
    assert "Immediate next gate: **S0 readiness**" in text


def test_stabilization_plan_starts_at_s0_on_released_workers6() -> None:
    text = _text(ROOT / "research" / "process" / "HH_PRODUCTION_STABILIZATION_PLAN_2026-09-08.md")

    assert "RECONCILED PLAN / WORKERS=6 RELEASED / EXECUTION NOT STARTED / S0 NEXT" in text
    assert "production default `semantic_workers=6`" in text
    assert "hard cap `6`" in text
    assert ">=2` COMPLETE ordinary ROUTINE cycles" in text or ">=2" in text
    assert ">=1` natural non-zero NEW/CHANGED cycle" in text or ">=1" in text
    assert "PARTIAL_ZERO_DELTA_ONLY" in text
    assert "STOPPED_SAFE` is **not PASS**" in text
    assert "pipeline_refresh_source" in text
    assert "HANDOFF_NOT_TRIGGERED" in text
    assert "HH_STABILIZATION_PASS" in text
    assert "STEADY_STATE_OPERATION" in text
    assert "S0 readiness" in text


def test_stabilization_audit_is_post_workers6_and_does_not_reuse_old_pass() -> None:
    text = _text(
        ROOT
        / "research"
        / "process"
        / "HH_PRODUCTION_STABILIZATION_PLAN_AUDIT_2026-09-08.md"
    )

    assert "post-workers6" in text
    assert "old audit PASS could not survive changed assumptions" in text
    assert "historical 97/100" in text
    assert "current Setka/application routing is preserved" in text
    assert "Static UltraReview/Verify/root-cause/workspace review: **PASS**" in text
    assert "S0 status: **NEXT GATE; not claimed PASS" in text
    assert "exact-head targeted repository-harness executable gate" in text


def test_historical_mvpc_state_and_release_records_remain_preserved() -> None:
    old_state = _text(ROOT / "research" / "process" / "CURRENT_STATE_HH_OVERRIDE_2026-09-04.md")
    release = _text(
        ROOT
        / "research"
        / "process"
        / "HH_ROUTINE_OPERATOR_MVPBC_RELEASE_ACCEPTANCE_2026-09-04.md"
    )

    assert "codex-cli-0.150.1-mvpb-v5" in old_state
    assert "ACCEPTED / LOCKED" in old_state
    assert "MVP-C" in old_state
    assert "ARCHIVED → SKIP_CLOSED" in old_state
    assert "MVP-B+C RELEASED TO `main`" in old_state
    assert "Status: **RELEASED TO `main` / PASS**" in release
    assert "#16" in release
    assert "zero changed files" in release
    assert "AgentShield PASS is not claimed" in release


def test_historical_mvpc_implementation_record_remains_preserved() -> None:
    text = _text(
        ROOT
        / "research"
        / "process"
        / "HH_ROUTINE_OPERATOR_MVPC_IMPLEMENTATION_AND_ULTRAREVIEW_2026-09-04.md"
    )

    assert "IMPLEMENTED" in text
    assert "USER-LOCAL LIVE ACCEPTANCE PENDING" in text
    assert "ACTIONABLE + HOLD_VERIFY" in text
    assert "independent final verifier" in text
    assert "pipeline_write_count=0" in text
    assert "AgentShield PASS is not claimed" in text
    assert ".\\hh.ps1 qualify" in text
    assert ".\\hh.ps1 verify" in text
    assert "PR #16 remains draft/open/unmerged" in text


def test_historical_mvp_a_release_state_remains_preserved() -> None:
    text = _text(ROOT / "research" / "process" / "CURRENT_STATE_HH_OVERRIDE_2026-09-02.md")

    assert "G1 = GO_FULL_MVP / PASS" in text
    assert "G2 = GO_ROUTINE / PASS" in text
    assert "Operator MVP-A user-local Windows/HH live acceptance = PASS" in text
    assert "Operator MVP-A = RELEASED TO `main` / PASS" in text
    assert "HH_ROUTINE_OPERATOR_MVPA_RELEASE_ACCEPTANCE_2026-09-02.md" in text


def test_hh_local_instructions_route_current_state_and_preserve_security() -> None:
    text = _text(HH_ROOT / "AGENTS.md")

    assert "CURRENT_STATE_HH_OVERRIDE_2026-09-08.md" in text
    assert "HH_WORKERS_6_PRODUCTIONIZATION_ACCEPTANCE_2026-09-08.md" in text
    assert "HH_OPERATOR_POST_MVP_CLOSEOUT_2026-09-08.md" in text
    assert "HH_PRODUCTION_STABILIZATION_PLAN_2026-09-08.md" in text
    assert "PR #19" not in text or "Stage 7" in text
    assert "PR #35" in text
    assert "codex-cli-0.150.1-mvpb-v5" in text
    assert "semantic_workers=6" in text
    assert "ACTIONABLE + HOLD_VERIFY" in text
    assert "pipeline_write_count=0" in text
    assert "auto-apply" in text
    assert "Challenge/CAPTCHA" in text
    assert "WebDriver/CDP" in text
    assert "HH retrieval fan-out stays sequential" in text


def test_hh_readme_exposes_process_and_released_workers6_boundary() -> None:
    text = _text(HH_ROOT / "README.md")

    assert "CURRENT_STATE_HH_OVERRIDE_2026-09-08.md" in text
    assert "HH_WORKERS_6_PRODUCTIONIZATION_ACCEPTANCE_2026-09-08.md" in text
    assert "HH_OPERATOR_POST_MVP_CLOSEOUT_2026-09-08.md" in text
    assert "HH_PRODUCTION_STABILIZATION_PLAN_2026-09-08.md" in text
    assert ".\\hh.ps1 process" in text
    assert "FULL_RECOVERY" in text
    assert "CandidateBatch" in text
    assert "codex-cli-0.150.1-mvpb-v5" in text
    assert "semantic_workers=6" in text
    assert "pipeline_write_count=0" in text
    assert "no auto-apply" in text.lower()
    assert "67.5145s" in text


def test_qualification_example_routes_current_operating_fields() -> None:
    payload = json.loads(_text(HH_ROOT / "config" / "qualification.example.json"))

    assert payload["schema_version"] == 1
    assert payload["jit_limit"] == 20
    assert payload["pipeline_snapshot_max_age_hours"] == 24
    assert payload["semantic_workers"] == 6
    assert payload["pipeline_refresh_source"].endswith("pipeline-source.csv")
    assert payload["profile_fact_pack"].endswith("profile-fact-pack.json")


def test_mvpc_workflow_covers_targeted_verification_and_lint() -> None:
    text = _text(ROOT / ".github" / "workflows" / "hh-operator-mvpc.yml")

    assert "HH Operator MVP-C CI" in text
    assert "test_browser_exact_transport.py" in text
    assert "test_verification_restricted_terminal.py" in text
    assert "test_activity_progress.py" in text
    assert "test_verification_codex.py" in text
    assert "test_preparation_verifier.py" in text
    assert "test_verification_service.py" in text
    assert "test_verification_state.py" in text
    assert "test_verification_cli.py" in text
    assert "test_phase10_final_ultrareview.py" in text
    assert "ruff check ." in text


def test_operator_runbook_preserves_live_and_security_boundaries() -> None:
    text = _text(ROOT / "research" / "process" / "HH_ROUTINE_OPERATOR_RUNBOOK_V1_2026-09-02.md")

    assert "-AllowRecovery" in text
    assert "BASELINE_ESTABLISHED" in text
    assert "SEEN_UNCHANGED" in text
    assert "%LOCALAPPDATA%\\JobSearchOS\\hh_operator\\" in text
    assert "cookies / Copy-as-cURL" in text
    assert "DPAPI vault" in text


def test_live_acceptance_record_is_safe_and_marks_pass() -> None:
    text = _text(
        ROOT / "research" / "process" / "HH_ROUTINE_OPERATOR_MVPA_LIVE_ACCEPTANCE_2026-09-02.md"
    )

    assert "Status: **PASS**" in text
    assert "HH_OPERATOR_MVPA_LIVE_SMOKE_PASS" in text
    assert "new=0" in text or '"new":0' in text
    assert "candidate_batch_ref=null" in text or '"candidate_batch_ref":null' in text
    assert "runtime returned to `READY` after the run" in text
    assert "No cookies, auth headers, DPAPI vault" in text


def test_release_acceptance_records_exact_main_readback() -> None:
    text = _text(
        ROOT / "research" / "process" / "HH_ROUTINE_OPERATOR_MVPA_RELEASE_ACCEPTANCE_2026-09-02.md"
    )

    assert "Status: **RELEASED TO `main` / PASS**" in text
    assert "#14" in text
    assert "02f41c10e6bf56b23288c5291c0ab71cf7e10a4c" in text
    assert "c8caccf4a4cc99942137d68a392abad931c2044f" in text
    assert "ceede16785c50abba4596c1ca72bc034648df509" in text
    assert "MVP-B" in text


def test_live_acceptance_script_is_windows_powershell_51_compatible() -> None:
    text = _text(HH_ROOT / "scripts" / "hh-operator-live-acceptance.ps1")

    assert "ConvertFrom-Json -Depth" not in text
    assert "ConvertFrom-Json" in text
    assert "Windows PowerShell 5.1" in text


def test_local_runtime_and_secret_artifacts_remain_ignored() -> None:
    text = _text(HH_ROOT / ".gitignore")
    required = {
        ".runtime/",
        ".secrets/",
        "*.sqlite3",
        "*.db",
        "*.cookies",
        "*.hhraw.html",
        "raw_hh/",
    }

    for pattern in required:
        assert pattern in text
