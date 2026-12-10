from __future__ import annotations

import argparse
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence

from .activity_progress import activity_progress
from .bootstrap import SessionInputError
from .browser_exact_transport import BrowserNativeExactFetcher
from .phase15_secret import Phase15SecretError
from .pipeline_refresh import PipelineRefreshError, ensure_fresh_pipeline_snapshot
from .process_failure_recovery import refresh_lifecycle_receipts_after_failure
from .process_pipeline_context import (
    PipelineProcessMode,
    inspect_pipeline_process_context,
    qualification_bound_pipeline_replay,
)
from .process_progress import process_progress_status
from .process_service import ProcessResult, ProcessServiceError, process
from .qualification_config import QualificationConfigError, load_qualification_config
from .qualification_state import (
    QualificationStateError,
    default_qualification_root,
    validate_qualification_root,
)
from .qualification_work_state import ProcessBusyError
from .runtime import LiveNetworkDenied


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="HH Job Search Operator / canonical process")
    parser.add_argument("--runtime-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--qualification-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--verification-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--qualification-config", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--source-specific-search-period-days", type=int, choices=(30,))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    current = datetime.now(UTC)
    try:
        pipeline_context = inspect_pipeline_process_context(
            operator_root=args.runtime_root,
            qualification_root=args.qualification_root,
            verification_root=args.verification_root,
        )
        if pipeline_context.mode is PipelineProcessMode.FRESH_ONLINE_REQUIRED:
            _preflight_pipeline(args, now=current)

        replay = (
            qualification_bound_pipeline_replay()
            if pipeline_context.mode is PipelineProcessMode.QUALIFICATION_BOUND_REPLAY
            else nullcontext()
        )
        with replay:
            with activity_progress(
                operation="process",
                label="Processing HH vacancies...",
                enabled=not args.json,
                status_reader=lambda: process_progress_status(
                    operator_root=args.runtime_root,
                    qualification_root=args.qualification_root,
                    verification_root=args.verification_root,
                ),
            ):
                result = process(
                    operator_root=args.runtime_root,
                    qualification_root=args.qualification_root,
                    verification_root=args.verification_root,
                    qualification_config=args.qualification_config,
                    now=None,
                    fetcher=BrowserNativeExactFetcher(),
                    source_specific_search_period_days=args.source_specific_search_period_days,
                )
        _emit_result(result, machine=args.json)
        return 0 if result.state == "COMPLETE" else 2
    except PipelineRefreshError:
        return _emit_failure("PIPELINE_REFRESH_REQUIRED", machine=args.json)
    except (QualificationConfigError, QualificationStateError):
        return _emit_failure("PROCESS_FAILED_CLOSED", machine=args.json)
    except ProcessBusyError:
        return _emit_failure("PROCESS_BUSY", machine=args.json)
    except ProcessServiceError:
        _refresh_failure_receipts(args)
        return _emit_failure("PROCESS_FAILED_CLOSED", machine=args.json)
    except (Phase15SecretError, SessionInputError):
        _refresh_failure_receipts(args)
        return _emit_failure("SESSION_UNAVAILABLE", machine=args.json)
    except LiveNetworkDenied:
        _refresh_failure_receipts(args)
        return _emit_failure("SOURCE_FETCH_FAILED", machine=args.json)
    except Exception:
        _refresh_failure_receipts(args)
        return _emit_failure("UNEXPECTED_LOCAL_ERROR", machine=args.json, unexpected=True)


def _preflight_pipeline(args: argparse.Namespace, *, now: datetime) -> None:
    qroot = validate_qualification_root(args.qualification_root or default_qualification_root())
    config = load_qualification_config(qroot, args.qualification_config)
    ensure_fresh_pipeline_snapshot(config, now=now)


def _refresh_failure_receipts(args: argparse.Namespace) -> None:
    """Best-effort metadata refresh; never replaces the original fail-closed outcome."""
    try:
        refresh_lifecycle_receipts_after_failure(
            operator_root=args.runtime_root,
            qualification_root=args.qualification_root,
            verification_root=args.verification_root,
        )
    except Exception:
        return


def _emit_result(result: ProcessResult, *, machine: bool) -> None:
    if machine:
        print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
        return
    if result.state == "COMPLETE":
        print("HH process complete")
    else:
        print("HH process stopped safely")
    if result.retrieval_state is not None:
        print(
            f"Новых/изменённых в свежей проверке: "
            f"{result.retrieval_new + result.retrieval_changed}"
        )
    print(f"Разобрано в этом запуске: {result.semantic_reviewed}")
    print(f"Осталось разобрать: {result.semantic_pending}")
    print(f"Точно проверено в этом запуске: {result.verification_resolved}")
    print(f"Ждут точной проверки: {result.verification_pending}")
    if result.network_blocker is not None:
        print(f"Точная проверка остановлена безопасно: {result.network_blocker}")


def _emit_failure(
    reason_code: str,
    *,
    machine: bool,
    unexpected: bool = False,
) -> int:
    if machine:
        print(
            json.dumps(
                {
                    "state": "STOPPED_SAFE",
                    "reason_code": reason_code,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    else:
        print("HH process stopped safely")
        print(f"Reason: {reason_code}")
    return 1 if unexpected else 2


if __name__ == "__main__":
    raise SystemExit(main())
