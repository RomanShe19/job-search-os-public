from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import tempfile
from pathlib import Path

from .phase10 import Phase10GroundTruthStore, Phase10InputError, Phase10StoreIntegrityError
from .phase15 import (
    DEFAULT_REUSE_TTL_HOURS,
    PHASE15_CONFIG_SCHEMA_VERSION,
    Phase15InputError,
    Phase15IntegrityError,
    default_config_path,
    validate_phase14_input,
)
from .phase15_secret import (
    Phase15SecretError,
    default_phase15_home,
    default_secret_path,
    seal_session_secret,
    unseal_session_secret,
)


class Phase15BootstrapError(RuntimeError):
    """Raised when one-time local Phase 15 configuration cannot be established safely."""


def discover_phase14_pair(
    runtime_root: Path,
    *,
    expected_input_digest: str | None = None,
) -> tuple[Path, Path]:
    root = runtime_root.expanduser().resolve(strict=False)
    dryrun_root = root / "phase14-dryrun"
    if not dryrun_root.is_dir():
        raise Phase15BootstrapError("Phase 14 dry-run directory was not found.")
    pairs: list[tuple[int, Path, Path]] = []
    for handoff in dryrun_root.glob("*/handoff.jsonl"):
        report = handoff.parent / "safe-report.json"
        if not (
            handoff.is_file()
            and report.is_file()
            and not handoff.is_symlink()
            and not report.is_symlink()
        ):
            continue
        if expected_input_digest is not None:
            try:
                payload = json.loads(report.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict) or payload.get("output_digest") != expected_input_digest:
                continue
        stamp = max(handoff.stat().st_mtime_ns, report.stat().st_mtime_ns)
        pairs.append((stamp, handoff.resolve(), report.resolve()))
    if not pairs:
        raise Phase15BootstrapError("No matching complete Phase 14 handoff/safe-report pair was found.")
    pairs.sort(key=lambda item: item[0], reverse=True)
    return pairs[0][1], pairs[0][2]


def discover_phase10_store(runtime_root: Path) -> Path:
    root = runtime_root.expanduser().resolve(strict=False)
    matches = sorted(
        path.resolve()
        for path in root.glob("phase10-ground-truth-*.sqlite3")
        if path.is_file() and not path.is_symlink()
    )
    if len(matches) != 1:
        raise Phase15BootstrapError(
            "Phase 15 requires exactly one auto-discovered Phase 10 store; pass --phase10-store explicitly."
        )
    return matches[0]


def parse_excluded_ids(text: str) -> tuple[str, ...]:
    values = tuple(part.strip() for part in text.split(",") if part.strip())
    for value in values:
        if not value.isdecimal() or value.startswith("0"):
            raise Phase15BootstrapError("Excluded vacancy IDs must be canonical positive decimals.")
    if len(set(values)) != len(values):
        raise Phase15BootstrapError("Excluded vacancy IDs contain duplicates.")
    return values


def bootstrap(
    *,
    runtime_root: Path,
    handoff_path: Path | None,
    phase14_safe_report_path: Path | None,
    phase10_store_path: Path | None,
    config_path: Path,
    progress_store_path: Path,
    session_secret_path: Path,
    safe_report_dir: Path,
    excluded_vacancy_ids: tuple[str, ...],
    expected_input_digest: str,
    expected_target_count: int,
    raw_session: str | None,
    reuse_existing_session_vault: bool,
    replace_session_vault: bool,
) -> Path:
    if not isinstance(expected_input_digest, str) or not expected_input_digest.strip():
        raise Phase15BootstrapError("Expected Phase 14 input digest must be explicit.")
    if (handoff_path is None) != (phase14_safe_report_path is None):
        raise Phase15BootstrapError(
            "--handoff and --phase14-safe-report must be supplied together."
        )
    if handoff_path is None:
        handoff, phase14_report = discover_phase14_pair(
            runtime_root,
            expected_input_digest=expected_input_digest,
        )
    else:
        if phase14_safe_report_path is None:
            raise Phase15BootstrapError("Phase 14 safe report path is required with handoff.")
        handoff = _existing_non_symlink_file(handoff_path, "Phase 14 handoff")
        phase14_report = _existing_non_symlink_file(
            phase14_safe_report_path, "Phase 14 safe report"
        )

    phase10 = (
        discover_phase10_store(runtime_root)
        if phase10_store_path is None
        else _existing_non_symlink_file(phase10_store_path, "Phase 10 store")
    )
    config = _target_non_symlink_file(config_path, "Phase 15 config")
    progress = _target_non_symlink_file(progress_store_path, "Phase 15 progress store")
    session_path = _target_non_symlink_file(session_secret_path, "Phase 15 session vault")
    reports = _target_non_symlink_directory(safe_report_dir, "Phase 15 safe report directory")

    workspace = os.environ.get("GITHUB_WORKSPACE")
    if workspace:
        workspace_path = Path(workspace).expanduser().resolve(strict=False)
        for path in (config, handoff, phase14_report, phase10, progress, session_path, reports):
            try:
                path.resolve(strict=False).relative_to(workspace_path)
            except ValueError:
                continue
            raise Phase15BootstrapError("Phase 15 live material must remain outside GITHUB_WORKSPACE.")

    candidates, input_digest = validate_phase14_input(
        handoff_path=handoff,
        safe_report_path=phase14_report,
    )
    if input_digest != expected_input_digest:
        raise Phase15BootstrapError(
            "Selected Phase 14 handoff digest does not match the explicitly accepted input digest."
        )
    candidate_ids = {candidate.vacancy_id for candidate in candidates}
    excluded_set = set(excluded_vacancy_ids)
    if not excluded_set.issubset(candidate_ids):
        raise Phase15BootstrapError("Excluded IDs are not a subset of the selected Phase 14 corpus.")
    if isinstance(expected_target_count, bool) or not isinstance(expected_target_count, int):
        raise Phase15BootstrapError("Expected target count must be an integer.")
    if expected_target_count < 0:
        raise Phase15BootstrapError("Expected target count must be non-negative.")
    computed_target_count = len(candidates) - len(excluded_vacancy_ids)
    if computed_target_count != expected_target_count:
        raise Phase15BootstrapError(
            "Computed Phase 15 target count does not match the explicitly accepted target count."
        )

    Phase10GroundTruthStore(phase10)
    if reuse_existing_session_vault:
        if raw_session is not None:
            raise Phase15BootstrapError("Raw session cannot be supplied when reusing an existing vault.")
        unseal_session_secret(path=session_path)
    else:
        if raw_session is None:
            raise Phase15BootstrapError("A local HH session is required to provision the DPAPI vault.")
        seal_session_secret(
            raw_session,
            path=session_path,
            replace=replace_session_vault,
        )

    payload = {
        "schema_version": PHASE15_CONFIG_SCHEMA_VERSION,
        "handoff_path": str(handoff),
        "phase14_safe_report_path": str(phase14_report),
        "phase10_store_path": str(phase10),
        "progress_store_path": str(progress),
        "session_secret_path": str(session_path),
        "safe_report_dir": str(reports),
        "excluded_vacancy_ids": list(excluded_vacancy_ids),
        "expected_target_count": expected_target_count,
        "inter_request_delay_seconds": 2.0,
        "reuse_ttl_hours": DEFAULT_REUSE_TTL_HOURS,
    }
    _write_config_atomic(config, payload)
    return config


def _existing_non_symlink_file(path: Path, label: str) -> Path:
    expanded = path.expanduser()
    if expanded.is_symlink():
        raise Phase15BootstrapError(f"{label} must not be a symbolic link.")
    try:
        resolved = expanded.resolve(strict=True)
    except OSError as exc:
        raise Phase15BootstrapError(f"{label} must be an existing regular file.") from exc
    if not resolved.is_file():
        raise Phase15BootstrapError(f"{label} must be an existing regular file.")
    return resolved


def _target_non_symlink_file(path: Path, label: str) -> Path:
    expanded = path.expanduser()
    if expanded.is_symlink():
        raise Phase15BootstrapError(f"{label} must not be a symbolic link.")
    if expanded.exists() and not expanded.is_file():
        raise Phase15BootstrapError(f"{label} must be a regular file path.")
    return expanded.resolve(strict=False)


def _target_non_symlink_directory(path: Path, label: str) -> Path:
    expanded = path.expanduser()
    if expanded.is_symlink():
        raise Phase15BootstrapError(f"{label} must not be a symbolic link.")
    if expanded.exists() and not expanded.is_dir():
        raise Phase15BootstrapError(f"{label} must be a directory path.")
    return expanded.resolve(strict=False)


def _write_config_atomic(path: Path, payload: dict[str, object]) -> None:
    if path.is_symlink():
        raise Phase15BootstrapError("Phase 15 config path must not be a symbolic link.")
    if path.exists() and not path.is_file():
        raise Phase15BootstrapError("Phase 15 config path must be a regular file.")
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        if path.read_bytes() != text.encode("utf-8"):
            raise Phase15BootstrapError("Phase 15 config read-back verification failed.")
    except OSError as exc:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise Phase15BootstrapError("Phase 15 config could not be written safely.") from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase15-bootstrap",
        description="One-time local bootstrap for Phase 15 self-hosted HH verification.",
    )
    parser.add_argument("--runtime-root", default=".runtime")
    parser.add_argument("--handoff")
    parser.add_argument("--phase14-safe-report")
    parser.add_argument("--phase10-store")
    parser.add_argument("--config")
    parser.add_argument("--progress-store")
    parser.add_argument("--session-vault")
    parser.add_argument("--safe-report-dir")
    parser.add_argument(
        "--expected-input-digest",
        required=True,
        help="Exact accepted Phase 14 handoff digest; auto-discovery and validation are bound to it.",
    )
    parser.add_argument(
        "--expected-target-count",
        type=int,
        required=True,
        help="Explicit accepted target count; bootstrap fails if exclusions/input resolve differently.",
    )
    parser.add_argument(
        "--exclude-vacancy-id",
        action="append",
        default=[],
        help="Canonical HH vacancy ID to exclude from Phase 15; repeat for multiple IDs.",
    )
    parser.add_argument(
        "--reuse-existing-session-vault",
        action="store_true",
        help="Reuse and validate an existing CurrentUser DPAPI vault instead of prompting.",
    )
    parser.add_argument(
        "--replace-session-vault",
        action="store_true",
        help="Explicitly replace an existing session vault after hidden local input.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        home = default_phase15_home()
        if args.exclude_vacancy_id:
            excluded = parse_excluded_ids(",".join(args.exclude_vacancy_id))
        else:
            excluded = parse_excluded_ids(
                input(
                    "Local HISTORY/duplicate HH vacancy IDs to exclude, comma-separated "
                    "(Enter for none): "
                )
            )
        raw_session = None
        if not args.reuse_existing_session_vault:
            raw_session = getpass.getpass(
                "Paste current HH Cookie header or Copy-as-cURL (input hidden): "
            )
        config = bootstrap(
            runtime_root=Path(args.runtime_root).expanduser().resolve(strict=False),
            handoff_path=Path(args.handoff).expanduser() if args.handoff else None,
            phase14_safe_report_path=(
                Path(args.phase14_safe_report).expanduser() if args.phase14_safe_report else None
            ),
            phase10_store_path=(
                Path(args.phase10_store).expanduser() if args.phase10_store else None
            ),
            config_path=Path(args.config).expanduser() if args.config else default_config_path(),
            progress_store_path=(
                Path(args.progress_store).expanduser()
                if args.progress_store
                else home / "phase15-progress.sqlite3"
            ),
            session_secret_path=(
                Path(args.session_vault).expanduser() if args.session_vault else default_secret_path()
            ),
            safe_report_dir=(
                Path(args.safe_report_dir).expanduser() if args.safe_report_dir else home / "reports"
            ),
            excluded_vacancy_ids=excluded,
            expected_input_digest=args.expected_input_digest,
            expected_target_count=args.expected_target_count,
            raw_session=raw_session,
            reuse_existing_session_vault=bool(args.reuse_existing_session_vault),
            replace_session_vault=bool(args.replace_session_vault),
        )
    except (
        Phase15BootstrapError,
        Phase15InputError,
        Phase15IntegrityError,
        Phase15SecretError,
        Phase10InputError,
        Phase10StoreIntegrityError,
        OSError,
    ):
        print("PHASE15_BOOTSTRAP_ERROR: local bootstrap failed safely.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE15_BOOTSTRAP_UNEXPECTED_ERROR: bootstrap failed safely.", file=sys.stderr)
        return 1
    print(f"PHASE15_BOOTSTRAP=PASS\nCONFIG={config}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
