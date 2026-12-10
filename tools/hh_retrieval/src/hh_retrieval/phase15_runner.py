from __future__ import annotations

import json
import re
import sys
import traceback

from . import phase15

_SAFE_TOKEN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_SAFE_REASON_BY_MESSAGE = {
    "Phase 15 received non-terminal exact-source evidence.": "NON_TERMINAL_EVIDENCE",
    "Phase 10 exact evidence identity disagrees with Phase 14.": "IDENTITY_MISMATCH",
    "Phase 10 exact evidence title disagrees with Phase 14.": "TITLE_METADATA_DRIFT",
    "Phase 10 exact evidence company disagrees with Phase 14.": "COMPANY_METADATA_DRIFT",
    "Phase 10 exact evidence predates the Phase 14 observation.": "EVIDENCE_PREDATES_PHASE14",
    "Phase 10 exact evidence timestamp is implausibly in the future.": "EVIDENCE_FUTURE",
}


def _safe_token(value: str) -> str:
    return value if _SAFE_TOKEN.fullmatch(value) is not None else "UNKNOWN"


def _safe_failure_site(exc: Exception) -> str:
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return "UNKNOWN"
    return _safe_token(frames[-1].name)


def _safe_failure_reason(exc: Exception) -> str:
    if not isinstance(exc, phase15.Phase15IntegrityError):
        return "UNKNOWN"
    return _SAFE_REASON_BY_MESSAGE.get(str(exc), "UNKNOWN")


def main() -> int:
    stage = "LOAD_CONFIG"
    try:
        config = phase15.load_config()
        stage = "RUN_LIVE"
        report = phase15.run_live(
            config,
            self_hosted_actions=True,
            ack_platform_risk=True,
        )
        stage = "WRITE_SAFE_REPORT"
        phase15.write_safe_report(config, report)
    except Exception as exc:
        print(f"PHASE15_SAFE_FAILURE_STAGE={stage}", file=sys.stderr)
        print(
            f"PHASE15_SAFE_FAILURE_KIND={_safe_token(type(exc).__name__)}",
            file=sys.stderr,
        )
        print(f"PHASE15_SAFE_FAILURE_SITE={_safe_failure_site(exc)}", file=sys.stderr)
        print(f"PHASE15_SAFE_FAILURE_REASON={_safe_failure_reason(exc)}", file=sys.stderr)
        print(
            "PHASE15_ERROR: verification stopped safely; exception messages and locals were suppressed.",
            file=sys.stderr,
        )
        return 2

    print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if report.state == phase15.PHASE15_STATE_COMPLETE else 3


if __name__ == "__main__":
    raise SystemExit(main())
