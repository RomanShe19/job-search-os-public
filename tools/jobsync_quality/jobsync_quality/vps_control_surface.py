"""Offline Linux control surface. Plans convey no execution or write authority."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from jobsync_quality import corporate_source_health_read_model as health
from jobsync_quality import phase5_corporate_status_view as view
from jobsync_quality import phase6_agent_read_interface as agent
from jobsync_quality.linux_sweep import run_sweep
from jobsync_quality.pipeline_readonly_slice import load_pipeline

# Unassigned Gate BR identities remain None: registration is not trust acceptance.
TIER1_VPS_PORTALS = {
    portal: {
        "corporate_source_id": source_id,
        "display_name": label,
        "career_url": url,
        "existing_pilot_module": module,
        "automation_mode": "READ_ONLY_MONITOR",
        "supported_actions": ("STATUS", "PLAN_READ_ONLY_SWEEP"),
    }
    for portal, source_id, label, url, module in (
        (
            "avito",
            "corp-avito",
            "Avito",
            "https://career.avito.com/",
            "jobsync_quality.avito_pilot",
        ),
        (
            "sber",
            "corp-sber",
            "Сбер",
            "https://developers.sber.ru/kak-v-sbere/vacancies",
            "jobsync_quality.sber_pilot",
        ),
        (
            "yandex",
            "corp-yandex",
            "Яндекс",
            "https://yandex.ru/jobs/",
            "jobsync_quality.yandex_pilot",
        ),
        ("kontur", None, "Контур", "https://kontur.ru/career", "jobsync_quality.kontur_pilot"),
        ("vk", None, "VK", "https://team.vk.company/", "jobsync_quality.linux_portal_adapters"),
        (
            "yadro",
            None,
            "YADRO",
            "https://careers.yadro.com/",
            "jobsync_quality.linux_portal_adapters",
        ),
    )
}
P0_JOB_BOARD_PORTALS = {
    "habr": {
        "display_name": "Habr Career",
        "tier": "P0_JOB_BOARD",
        "corporate_source_id": None,
        "career_url": "https://career.habr.com/vacancies",
        "existing_pilot_module": "jobsync_quality.linux_portal_adapters",
        "automation_mode": "READ_ONLY_MONITOR",
        "supported_actions": ("STATUS", "PLAN_READ_ONLY_SWEEP"),
    },
    "tbank": {
        "display_name": "Т-Банк",
        "tier": "TIER1_CORPORATE_EXTENDED",
        "corporate_source_id": None,
        "career_url": "https://www.tbank.ru/career/vacancies/all/moscow/",
        "existing_pilot_module": "jobsync_quality.linux_portal_adapters",
        "automation_mode": "READ_ONLY_MONITOR",
        "supported_actions": ("STATUS", "PLAN_READ_ONLY_SWEEP"),
    },
}
_ERRORS = (RuntimeError, OSError, ValueError, TypeError, KeyError, ImportError)


def hh_status() -> dict[str, Any]:
    """Use only the existing local status entrypoint, never action dispatch."""
    try:
        from hh_retrieval.vps_operator_cli import status_report

        report = status_report()
        return {
            "state": "LOCAL_STATUS_ONLY",
            "runtime": report,
            "live_readiness": "NOT_PROBED",
            "actions": {str(i): "NOT_PROBED" for i in range(1, 5)},
        }
    except _ERRORS:
        return {
            "state": "DEGRADED",
            "reason": "HH_LOCAL_STATUS_UNAVAILABLE",
            "live_readiness": "NOT_PROBED",
        }


def corporate_status(repo_root: Path, avito_root: Path, sber_root: Path) -> dict[str, Any]:
    try:
        projection = health.build_read_model(repo_root, avito_root, sber_root)
        structured = agent.build_agent_status(projection)
        lines = view.build_status_lines(projection)
        return {"state": "VALIDATED_LOCAL_PROJECTION", "agent_status": structured, "lines": lines}
    except _ERRORS:
        return {"state": "DEGRADED", "reason": "CORPORATE_EVIDENCE_UNAVAILABLE_OR_INVALID"}


def portal_rows(corporate: dict[str, Any]) -> list[dict[str, Any]]:
    sources = {s["source_id"]: s for s in corporate.get("agent_status", {}).get("sources", [])}
    rows = []
    for portal, entry in {**TIER1_VPS_PORTALS, **P0_JOB_BOARD_PORTALS}.items():
        source = sources.get(entry["corporate_source_id"], {})
        rows.append(
            {
                "portal_id": portal,
                **entry,
                "status": source.get("current_effective_trust_status", "UNKNOWN"),
                "readiness": "READ_ONLY_ADAPTER_READY",
                "execution_ready": False,
            }
        )
    return rows


def sweep_plan(portals: Sequence[str] | None = None) -> dict[str, Any]:
    selected = set(TIER1_VPS_PORTALS if portals is None else portals)
    if not selected or selected - (TIER1_VPS_PORTALS.keys() | P0_JOB_BOARD_PORTALS.keys()):
        raise ValueError("UNKNOWN_OR_EMPTY_PORTAL_SELECTION")
    steps = []
    for portal, entry in {**TIER1_VPS_PORTALS, **P0_JOB_BOARD_PORTALS}.items():
        if portal not in selected:
            continue
        if (
            entry["automation_mode"] != "READ_ONLY_MONITOR"
            or "PLAN_READ_ONLY_SWEEP" not in entry["supported_actions"]
        ):
            raise ValueError("READ_ONLY_MONITOR_REQUIRED")
        steps.append(
            {
                "portal_id": portal,
                **entry,
                "max_catalog_pages": 1,
                "execution_ready": False,
                "decision": "READ_ONLY_ADAPTER_READY",
            }
        )
    return {
        "state": "PLAN_ONLY",
        "read_only": True,
        "auto_apply": False,
        "network_calls": 0,
        "external_writes": 0,
        "max_portals": max(6, len(selected)),
        "steps": steps,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "portals", "sweep-plan", "sweep"):
        sub = commands.add_parser(name)
        sub.add_argument("--json", action="store_true")
        sub.add_argument("--state-dir", type=Path)
        sub.add_argument("--pipeline-snapshot", type=Path)
        sub.add_argument("--live-pipeline", action="store_true")
        if name == "sweep":
            sub.add_argument("--max-pages", type=int, choices=range(1, 51), default=None)
            sub.add_argument("--mode", choices=("smoke", "exhaust"), default="exhaust")
            sub.add_argument("--queries", nargs="+")
            sub.add_argument("--browser-import", type=Path)
            sub.add_argument("--match-matrix-only", action="store_true")
            sub.add_argument("--dry-run", action="store_true")
        if name in ("sweep-plan", "sweep"):
            sub.add_argument("--portals", nargs="+")
        else:
            sub.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[3])
            sub.add_argument("--avito-br-runtime-root", type=Path)
            sub.add_argument("--sber-br-runtime-root", type=Path)
    for name in (
        "telegram-sweep",
        "linkedin-sweep",
        "linkedin-outreach-check",
        "linkedin-draft-queue",
    ):
        sub = commands.add_parser(name)
        sub.add_argument("--json", action="store_true")
        if name == "linkedin-outreach-check":
            sub.add_argument("--input", type=Path, required=True)
            continue
        if name == "linkedin-draft-queue":
            sub.add_argument("--state-dir", type=Path)
            sub.add_argument("--pipeline-snapshot", type=Path)
            sub.add_argument("--live-pipeline", action="store_true")
            sub.add_argument("--mode", choices=("all", "active", "post-rejection"), default="all")
            sub.add_argument("--tiers", choices=("tier1", "tier1-1b", "all"), default="tier1-1b")
            sub.add_argument("--max-per-company", type=int, default=1)
            sub.add_argument("--limit", type=int, default=10)
            sub.add_argument("--markdown", action="store_true")
            continue
        sub.add_argument("--state-dir", type=Path)
        sub.add_argument("--pipeline-snapshot", type=Path)
        sub.add_argument("--live-pipeline", action="store_true")
        sub.add_argument("--max-pages", type=int, default=2 if name == "telegram-sweep" else 1)
        sub.add_argument("--match-matrix-only", action="store_true")
        sub.add_argument("--dry-run", action="store_true")
        if name == "telegram-sweep":
            sub.add_argument("--tier", choices=("core", "test", "optional", "all"), default="core")
            sub.add_argument("--channels", nargs="+")
            sub.add_argument("--days", type=int, default=14)
        else:
            sub.add_argument(
                "--queries",
                nargs="+",
                default=["Project Manager", "Delivery Manager", "Implementation Manager"],
            )
            sub.add_argument("--location", default="Russia")
            sub.add_argument("--delay-seconds", type=float, default=2.0)
            sub.add_argument("--browser-import", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        if args.command == "linkedin-outreach-check":
            from .linkedin_workflow import outreach_check

            result = outreach_check(json.loads(args.input.read_text()))
        elif args.command == "linkedin-draft-queue":
            from .linkedin_workflow import format_draft_queue_markdown, generate_draft_queue

            pipeline = load_pipeline(args.pipeline_snapshot, args.live_pipeline)
            result = generate_draft_queue(
                pipeline,
                args.state_dir,
                mode=args.mode,
                limit=args.limit,
                tiers=args.tiers,
                max_per_company=args.max_per_company,
            )
            if args.markdown and not args.json:
                print(format_draft_queue_markdown(result))
                return 0
        elif args.command in ("telegram-sweep", "linkedin-sweep"):
            from .linkedin_workflow import run_linkedin
            from .telegram_monitor import run_telegram

            if args.dry_run:
                result = dict(state="PLAN_ONLY", read_only=True, network_calls=0)
            else:
                pipeline = load_pipeline(args.pipeline_snapshot, args.live_pipeline)
                runner = run_telegram if args.command == "telegram-sweep" else run_linkedin
                result = runner(args, pipeline)
        elif args.command == "sweep":
            args.max_pages = args.max_pages or (1 if args.mode == "smoke" else 20)
            result = sweep_plan(args.portals)
            for step in result["steps"]:
                step["max_catalog_pages"] = args.max_pages
            if not args.dry_run:
                pipeline = load_pipeline(args.pipeline_snapshot, args.live_pipeline)
                result = run_sweep(
                    [s["portal_id"] for s in result["steps"]],
                    args.max_pages,
                    pipeline,
                    args.state_dir,
                    mode=args.mode,
                    queries=args.queries,
                    browser_import=args.browser_import,
                    match_matrix_only=args.match_matrix_only,
                )
        elif args.command == "sweep-plan":
            result = sweep_plan(args.portals)
        else:
            runtime = args.repo_root / "tools/jobsync_quality/.runtime"
            corporate = corporate_status(
                args.repo_root,
                args.avito_br_runtime_root or runtime / "avito",
                args.sber_br_runtime_root or runtime / "sber",
            )
            rows = portal_rows(corporate)
            result = {"read_only": True, "auto_apply": False, "portals": rows}
            if args.command == "status":
                pipeline = load_pipeline(args.pipeline_snapshot, args.live_pipeline)
                result["pipeline"] = {k: v for k, v in pipeline.items() if k != "rows"}
                from .linux_sweep import default_state_root

                for kind in ("telegram", "linkedin"):
                    root = (args.state_dir or default_state_root()) / "jobsync"
                    path = root / f"{kind}_latest.json"
                    try:
                        result[kind] = (
                            json.loads(path.read_text()) if path.exists() else {"state": "NOT_RUN"}
                        )
                    except (ValueError, OSError):
                        result[kind] = {"state": "DEGRADED_INVALID_ARTIFACT"}
                hh = hh_status()
                result.update(
                    hh=hh,
                    corporate=corporate,
                    state="DEGRADED"
                    if corporate["state"] == "DEGRADED" or hh["state"] == "DEGRADED"
                    else "LOCAL_STATUS_ONLY",
                )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except _ERRORS as error:
        reason = (
            "HH_TRANSPORT_LOCK_FORBIDDEN"
            if str(error) == "HH_TRANSPORT_LOCK_FORBIDDEN"
            else "INVALID_READ_ONLY_REQUEST"
        )
        print(json.dumps({"state": "FAILED_SAFE", "reason": reason}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
