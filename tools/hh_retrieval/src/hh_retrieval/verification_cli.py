from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from .activity_progress import activity_progress
from .bootstrap import SessionInputError
from .browser_exact_transport import BrowserNativeExactFetcher
from .phase15_secret import Phase15SecretError
from .qualification_state import (
    QualificationStateError,
    default_qualification_root,
    validate_qualification_root,
)
from .qualification_work_state import ProcessBusyError, assert_process_available
from .runtime import LiveNetworkDenied
from .verification_models import VerificationReasonCode, VerificationResult, VerificationState
from .verification_service import VerificationServiceError, verify
from .verification_state import VerificationBusyError, VerificationStateError


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="HH Job Search Operator / MVP-C verification")
    parser.add_argument("--runtime-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--qualification-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--verification-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--qualification-config", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--semantic-workers", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--sourcing-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--use-semantic-cache", action="store_true")
    parser.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        qroot = validate_qualification_root(args.qualification_root or default_qualification_root())
        assert_process_available(qroot)
        with activity_progress(
            operation="verify",
            label="Verifying exact vacancies...",
            enabled=not args.json,
        ):
            result = verify(
                operator_root=args.runtime_root,
                qualification_root=qroot,
                verification_root=args.verification_root,
                qualification_config=args.qualification_config,
                fetcher=BrowserNativeExactFetcher(),
                semantic_workers=args.semantic_workers,
                sourcing_only=args.sourcing_only,
                **({"use_semantic_cache": True} if args.use_semantic_cache else {}),
            )
        _emit_result(result, machine=args.json)
        return 0
    except ProcessBusyError:
        return _emit_failure(VerificationReasonCode.VERIFICATION_BUSY, machine=args.json)
    except VerificationBusyError:
        return _emit_failure(VerificationReasonCode.VERIFICATION_BUSY, machine=args.json)
    except VerificationServiceError as exc:
        return _emit_failure(exc.reason_code, machine=args.json)
    except (Phase15SecretError, SessionInputError):
        return _emit_failure(VerificationReasonCode.SESSION_UNAVAILABLE, machine=args.json)
    except LiveNetworkDenied:
        return _emit_failure(VerificationReasonCode.SOURCE_FETCH_FAILED, machine=args.json)
    except (QualificationStateError, VerificationStateError):
        return _emit_failure(VerificationReasonCode.LOCAL_STATE_INVALID, machine=args.json)
    except Exception:
        return _emit_failure(
            VerificationReasonCode.UNEXPECTED_LOCAL_ERROR,
            machine=args.json,
            unexpected=True,
        )


def _emit_result(result: VerificationResult, *, machine: bool) -> None:
    if machine:
        print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
        return
    if result.state is VerificationState.NO_TARGETS:
        print("MVP-C verification complete")
        print("0 ACTIONABLE/HOLD_VERIFY vacancies to verify")
        return
    print("MVP-C verification complete")
    print(f"{int(result.counts.get('ready', 0))} READY")
    print(f"{int(result.counts.get('preparation_required', 0))} need CV preparation")
    holds = int(result.counts.get("hold_verify", 0)) + int(
        result.counts.get("source_unresolved", 0)
    )
    print(f"{holds} remain HOLD_VERIFY")
    skipped = sum(
        int(result.counts.get(key, 0))
        for key in (
            "skip_closed",
            "skip_geo",
            "skip_scope",
            "skip_objective_blocker",
            "skip_fit",
        )
    )
    print(f"{skipped} skipped after exact/full-JD verification")
    if result.pipeline_packet_ref:
        print(f"{len(result.ready_ids)} READY rows staged for Pipeline handoff")


def _emit_failure(
    reason_code: VerificationReasonCode,
    *,
    machine: bool,
    unexpected: bool = False,
) -> int:
    if machine:
        print(
            json.dumps(
                {
                    "state": VerificationState.STOPPED_SAFE.value,
                    "reason_code": reason_code.value,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    else:
        print("MVP-C verification stopped safely.")
        print(f"Reason: {reason_code.value}")
        if reason_code in {
            VerificationReasonCode.QUALIFICATION_REQUIRED,
            VerificationReasonCode.QUALIFICATION_CONTRACT_STALE,
            VerificationReasonCode.QUALIFICATION_INPUT_DRIFT,
        }:
            print("Run .\\hh.ps1 qualify, then run .\\hh.ps1 verify again.")
        else:
            print("No READY/Pipeline handoff was emitted for this failed run.")
    return 1 if unexpected else 2


if __name__ == "__main__":
    raise SystemExit(main())
