"""Linux four-action glue. No submit entrypoint; authenticated gates stay upstream."""
from __future__ import annotations

import argparse
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("status", "action1", "action2", "action3", "action4"):
        sub = commands.add_parser(name)
        sub.add_argument("--json", action="store_true")
        if name == "action1":
            sub.add_argument("--mode", choices=("routine", "recover"), default="routine")
            sub.add_argument("--dry-run", action="store_true")
        elif name == "action2":
            sub.add_argument("--packet", type=Path, required=True)
            sub.add_argument("--acceptances", type=Path, required=True,
                             help="JSON: approved_targets, cover_acceptances, inspected_count")
            sub.add_argument("--installed-root", type=Path, required=True)
            sub.add_argument("--run-id", required=True)
            sub.add_argument("--mode", choices=("PREPARE_ONLY", "PLAN_ONLY"), default="PLAN_ONLY")
        elif name == "action3":
            sub.add_argument("--targets", type=Path, required=True, help="JSON array of Action3Target objects")
            sub.add_argument("--create-store-if-missing", action="store_true")
        elif name == "action4":
            for flag in ("consent", "invalidation-store", "replay-store", "signing-key"):
                sub.add_argument("--" + flag, type=Path, required=True)
            sub.add_argument("--preflight-only", action="store_true", default=True)
    return parser


def _read(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def status_report() -> dict:
    from . import vps_extension_launcher as vps
    from .action3_jd_invalidation import _load, default_invalidation_store_path
    from .browser_extension_get_only import _discover_m23_extension
    from .qualification_codex import resolve_semantic_model
    from .runtime_paths import default_state_root

    try:
        version = subprocess.run(["codex", "--version"], capture_output=True, text=True,
                                 check=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        version = "UNAVAILABLE"
    ready = False
    try:
        installed = _discover_m23_extension(vps.PROFILE, expected_source_root=vps.EXTENSION_ROOT)
        ready = installed.extension_id == vps.EXTENSION_ID
    except Exception:
        pass  # Discovery errors may contain private profile information.
    store = default_invalidation_store_path()
    try:
        _load(store)
        store_status = "VALID"
    except Exception:
        store_status = "INVALID" if store.exists() else "MISSING"
    return dict(state_root=str(default_state_root()), codex_cli=version,
                semantic_model=resolve_semantic_model(), extension_installed=ready,
                extension_live_readiness="NOT_PROBED", invalidation_store=str(store),
                invalidation_store_status=store_status)


def action1(args: argparse.Namespace) -> int:
    from . import operator_cli, verification_cli

    steps = [(operator_cli.main, ["recover" if args.mode == "recover" else "run"]),
             (operator_cli.main, ["qualify"]),
             (verification_cli.main, ["--sourcing-only", "--semantic-workers", "6", "--use-semantic-cache"])]
    if args.dry_run:
        print(json.dumps({"steps": [argv for _, argv in steps], "partitions": 36,
                          "max_page": 9, "sheets_writes": 0, "hh_submits": 0}))
        return 0
    for entrypoint, argv in steps:
        result = entrypoint(argv + (["--json"] if args.json else []))
        if result:
            return result
    return 0


def action2(args: argparse.Namespace) -> dict:
    from resume_adaptation.issue144_prepare_only import run_prepare_only
    from resume_adaptation.vps_application_runtime import build_vps_prepare_runtime
    from resume_adaptation.vps_sheets_oauth_port import vps_sheets_oauth_port

    approvals = _read(args.acceptances)
    return run_prepare_only(_read(args.packet), vps_sheets_oauth_port(),
                            installed_root=args.installed_root, run_id=args.run_id,
                            inspected_count=approvals["inspected_count"],
                            approved_targets=approvals["approved_targets"],
                            cover_acceptances=approvals["cover_acceptances"],
                            mode=args.mode, runtime=build_vps_prepare_runtime())


def action3(args: argparse.Namespace) -> dict:
    from .action3_jd_invalidation import default_invalidation_store_path
    from .action3_targeted_refresh import Action3Target, run_targeted_action3_refresh
    from .phase10 import Phase10GroundTruthStore
    from .runtime_paths import default_state_root

    root = default_state_root() / "hh_verification" / "targeted_exact_refresh"
    return run_targeted_action3_refresh(
        [Action3Target(**item) for item in _read(args.targets)],
        store_path=default_invalidation_store_path(),
        ground_truth_store=Phase10GroundTruthStore(root / "ground_truth.sqlite3"),
        receipt_path=root / "latest.json", create_if_missing=args.create_store_if_missing)


def action4(args: argparse.Namespace) -> dict:
    from resume_adaptation.semantic_authorized_submit import ApprovedTarget, SendAuthority
    from resume_adaptation.semantic_p7_linux_consent import (
        LinuxSendConsent,
        _private,
        verify_linux_send_consent,
    )

    from .action3_jd_invalidation import assert_not_invalidated

    raw = _read(args.consent)
    authority = dict(raw["authority"])
    authority["targets"] = tuple(ApprovedTarget(**t) for t in authority["targets"])
    authority["consent_bindings"] = tuple(tuple(b) for b in authority["consent_bindings"])
    raw["authority"] = SendAuthority(**authority)
    raw["bindings"] = tuple(tuple(b) for b in raw["bindings"])
    consent = LinuxSendConsent(**raw)
    _private(args.signing_key)
    verify_linux_send_consent(consent, signing_key=args.signing_key.read_bytes())
    _private(args.replay_store.parent, True)
    _private(args.replay_store)
    nonces = _read(args.replay_store)
    if (not isinstance(nonces, list)
            or any(not isinstance(n, str) or len(n) != 64 for n in nonces)
            or consent.nonce in nonces):
        raise ValueError("REPLAY_STORE_INVALID_OR_CONSUMED")
    for target, binding in zip(consent.authority.targets, consent.bindings, strict=True):
        assert_not_invalidated(args.invalidation_store, opportunity_id=target.opportunity_id,
                               vacancy_id=target.vacancy_id, accepted_exact_jd_sha256=binding[1])
    return {"status": "PREFLIGHT_PASS", "hh_submits": 0, "consent_consumed": False}


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        if args.action == "action1":
            return action1(args)
        result = status_report() if args.action == "status" else globals()[args.action](args)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        if args.action == "action3" and any(
                item.get("state") == "UNKNOWN" for item in result.get("items", [])):
            return 1
        return 0
    except Exception:
        print(json.dumps({"status": "STOPPED_SAFE", "reason": "LOCAL_PREFLIGHT_OR_DISPATCH_FAILED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
