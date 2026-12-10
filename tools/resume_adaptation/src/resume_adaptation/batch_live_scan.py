"""Bounded authenticated exact-HH vacancy read stage for issue #135.

This module only reads vacancy pages. It never submits or edits resumes.
"""
from __future__ import annotations

from resume_adaptation.runtime_paths import default_state_root

import argparse
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from hh_retrieval.browser_exact_transport import BrowserNativeExactFetcher
from hh_retrieval.browser_extension_get_only import _restart_dedicated_chrome_headless
from hh_retrieval.browser_search_transport import _DEFAULT_PROFILE_PARTS, _find_chrome_executable
from hh_retrieval.phase10 import ExactVacancyRequest

_OPP = re.compile(r"^OPP-[0-9]{4,}$")
_VAC = re.compile(r"^[1-9][0-9]{5,15}$")


def parse_scope(raw: str) -> list[tuple[str, str]]:
    parts = [x.strip() for x in raw.split(",")]
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in parts:
        pair = item.split(":", 1)
        if len(pair) != 2 or not _OPP.fullmatch(pair[0]) or not _VAC.fullmatch(pair[1]):
            raise ValueError("INVALID_SCOPE_ENTRY")
        if pair[0] in seen or pair[1] in {v for _, v in result}:
            raise ValueError("DUPLICATE_SCOPE_ENTRY")
        seen.add(pair[0])
        result.append((pair[0], pair[1]))
    if not result:
        raise ValueError("EMPTY_SCOPE")
    return result


def scan(scope: list[tuple[str, str]], max_checks: int) -> dict[str, object]:
    if not 1 <= max_checks <= 13 or len(scope) > max_checks:
        raise ValueError("BOUNDED_SCOPE_EXCEEDED")
    local = str(default_state_root().parent)
    chrome = _find_chrome_executable(local)
    profile = default_state_root().joinpath(*_DEFAULT_PROFILE_PARTS[1:])
    profile.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    rows: list[dict[str, object]] = []
    stop: str | None = None
    for opp, vacancy in scope:
        url = f"https://hh.ru/vacancy/{vacancy}"
        began = time.monotonic()
        def launcher() -> None:
            _restart_dedicated_chrome_headless(chrome, profile.resolve(strict=True), url)
        try:
            outcome = BrowserNativeExactFetcher(chrome_launcher=launcher).fetch(
                ExactVacancyRequest(vacancy, url)
            )
            terminal = getattr(outcome, "terminal_observation", None)
            evidence = getattr(outcome, "evidence", None)
            failure = getattr(getattr(outcome, "failure", None), "value", None)
            entry: dict[str, object] = {
                "opportunity_id": opp,
                "vacancy_id": vacancy,
                "url": url,
                "seconds": round(time.monotonic()-began, 3),
                "failure": failure,
                "terminal_status": getattr(getattr(terminal, "vacancy_status", None), "value", None),
                "terminal_reason": getattr(terminal, "reason_code", None),
                "title": getattr(evidence, "title", None),
                "company": getattr(evidence, "company_name", None),
                "description": getattr(evidence, "description", None),
                "area": getattr(evidence, "area", None),
                "work_format": getattr(evidence, "work_format", None),
                "evidence_digest": getattr(evidence, "evidence_digest", None),
                "observed_at": getattr(getattr(evidence, "retrieved_at", None), "isoformat", lambda: None)(),
                "evidence_status": getattr(getattr(evidence, "vacancy_status", None), "value", None),
            }
        except Exception as exc:
            entry = {
                "opportunity_id": opp, "vacancy_id": vacancy, "url": url,
                "seconds": round(time.monotonic()-began, 3),
                "error": type(exc).__name__ + ":" + str(exc)[:240],
            }
            stop = "SYSTEMIC_HH_TRANSPORT_UNPROVEN"
        rows.append(entry)
        if stop is not None:
            break
        if failure is not None and any(
            word in str(failure).upper() for word in ("CHALLENGE", "AUTH", "RATE_LIMIT", "CAPTCHA")
        ):
            stop = "SYSTEMIC_HH_SESSION_OR_CHALLENGE"
            break
    return {
        "schema_version": 1,
        "mode": "READ_ONLY",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "checks": len(rows),
        "max_checks": max_checks,
        "elapsed_seconds": round(time.monotonic()-started, 3),
        "stop_reason": stop,
        "rows": rows,
        "application_submits": 0,
        "applicationlog_appends": 0,
        "pipeline_writes": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Bounded current authenticated HH exact vacancy checks")
    parser.add_argument("--scope", required=True, help="OPP-0001:123456789,OPP-0002:987654321")
    parser.add_argument("--max-live-checks", type=int, default=13)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = scan(parse_scope(args.scope), args.max_live_checks)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}, ensure_ascii=True))
    for r in result["rows"]:
        print(json.dumps({k: v for k, v in r.items() if k != "description"}, ensure_ascii=True))
    return 2 if result["stop_reason"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
