"""Issue #137: exact normal vacancy-page popup observation, no HH submission.

Runs ONLY through the installed Chromium Phase15 extension surface, and never
marks a vacancy READY without independent master, exact-ID and Sheets gates.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

from .hh_application_surface import (
    BrowserNativeApplicationSurface, HHApplicationSurfaceError,
)

_VACANCY = re.compile(r"^[1-9][0-9]{5,15}$")


def inspect_popups_from_freshness(path: Path, max_candidates: int = 13) -> dict[str, object]:
    source = json.loads(path.read_text(encoding="utf-8"))
    rows = source.get("rows")
    if (
        not isinstance(rows, list)
        or source.get("mode") != "READ_ONLY"
        or source.get("stop_reason") is not None
        or source.get("checks") != len(rows)
        or not 1 <= len(rows) <= max_candidates <= 13
    ):
        raise ValueError("POPUP_FRESHNESS_RECEIPT_INVALID")
    seen: set[str] = set()
    output: list[dict[str, object]] = []
    stop: str | None = None
    started = time.monotonic()
    for row in rows:
        opp, vacancy = row.get("opportunity_id"), row.get("vacancy_id")
        if (
            not isinstance(opp, str)
            or not re.fullmatch(r"OPP-[0-9]{4,}", opp)
            or not isinstance(vacancy, str)
            or not _VACANCY.fullmatch(vacancy)
            or row.get("url") != f"https://hh.ru/vacancy/{vacancy}"
            or opp in seen
        ):
            raise ValueError("POPUP_FRESHNESS_IDENTITY_INVALID")
        seen.add(opp)
        if row.get("evidence_status") != "LIVE":
            output.append({"opportunity_id": opp, "vacancy_id": vacancy,
                "status": "SKIPPED_NOT_LIVE"})
            continue
        try:
            with BrowserNativeApplicationSurface(timeout_seconds=45) as surface:
                observed = surface.inspect_vacancy_popup(vacancy_id=vacancy)
            if observed.state == "VACANCY_POPUP_DOM_UNVERIFIED":
                stop = "SYSTEMIC_HH_POPUP_SURFACE:APP_POPUP_DOM_SCHEMA_UNVERIFIED"
                output.append({
                    "opportunity_id": opp, "vacancy_id": vacancy,
                    "status": "STOPPED_SYSTEMIC",
                    "reason": stop,
                    "form": observed.safe_summary(),
                    "exact_resume_id_verified": False,
                    "ready": False,
                })
                break
            output.append({
                "opportunity_id": opp, "vacancy_id": vacancy,
                "status": "UI_CHOOSER_OBSERVED_NOT_BOUND",
                "form": observed.safe_summary(),
                "exact_resume_id_verified": False,
                "ready": False,
            })
        except HHApplicationSurfaceError as exc:
            if exc.code == "APP_POPUP_VACANCY_ARCHIVED":
                output.append({"opportunity_id": opp, "vacancy_id": vacancy,
                    "status": "SKIPPED_ARCHIVED", "reason": exc.code,
                    "exact_resume_id_verified": False, "ready": False})
                continue
            stop = "SYSTEMIC_HH_POPUP_SURFACE:" + exc.code
            output.append({"opportunity_id": opp, "vacancy_id": vacancy,
                "status": "STOPPED_SYSTEMIC", "reason": stop})
            break
    return {
        "schema_version": 1,
        "mode": "POPUP_READ_ONLY",
        "source_receipt": str(path),
        "checks": len(output),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "stop_reason": stop,
        "rows": output,
        "ready": 0,
        "application_submits": 0,
        "applicationlog_appends": 0,
        "pipeline_writes": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Observe real HH vacancy popup; no send")
    parser.add_argument("--freshness-receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.output.exists():
            raise ValueError("POPUP_RECEIPT_ALREADY_EXISTS")
        result = inspect_popups_from_freshness(args.freshness_receipt)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in result.items() if k != "rows"}, ensure_ascii=False))
        for row in result["rows"]:
            print(json.dumps({k: v for k, v in row.items() if k != "form"}, ensure_ascii=False))
            form = row.get("form")
            if isinstance(form, dict) and isinstance(form.get("dom_diagnostic"), dict):
                print("DOM_DIAGNOSTIC:" + json.dumps(
                    form["dom_diagnostic"], ensure_ascii=False, separators=(",", ":")
                ))
        return 2 if result["stop_reason"] else 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "STOPPED_SAFE", "reason": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
