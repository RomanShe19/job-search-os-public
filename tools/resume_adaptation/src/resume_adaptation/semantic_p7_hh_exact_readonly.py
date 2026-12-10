"""Bounded GET-only HH exact-JD evidence for P7; never dispatch or write Sheets.

Uses the existing hh_retrieval BrowserNativeExactFetcher. Captures only three
unverified candidate vacancy IDs. The operator must review employer identity,
current JD, candidate fit, HH response history, and consent separately.
"""
from __future__ import annotations

from resume_adaptation.runtime_paths import default_state_root

import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


class P7ExactReadOnlyStop(RuntimeError):
    """A fail-closed no-send preflight stop."""


@dataclass(frozen=True, slots=True)
class ExactCandidate:
    vacancy_id: str
    preliminary_label: str

    @property
    def exact_url(self) -> str:
        return f"https://hh.ru/vacancy/{self.vacancy_id}"


# Discovery leads only, NOT authenticated/open/qualified vacancies.
CANDIDATES = (
    ExactCandidate("138072991", "Инсап — Delivery менеджер"),
    ExactCandidate("137485303", "Movavi — IT Project Manager"),
    ExactCandidate("138070548", "Fix Price. IT — IT Project Manager"),
)

def _enum_name(value: object) -> str:
    name = getattr(value, "name", None)
    return name if isinstance(name, str) else str(value)


def _iso_aware(value: object) -> str:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise P7ExactReadOnlyStop("P7_HH_EXACT_TIMESTAMP_UNPROVEN")
    return value.astimezone(timezone.utc).isoformat()


def _live_evidence(evidence: object, candidate: ExactCandidate) -> dict[str, object]:
    if (getattr(evidence, "vacancy_id", None) != candidate.vacancy_id
        or getattr(evidence, "exact_url", None) != candidate.exact_url):
        raise P7ExactReadOnlyStop("P7_HH_EXACT_IDENTITY_DRIFT")
    status = _enum_name(getattr(evidence, "vacancy_status", None))
    if status not in {"LIVE", "ARCHIVED", "CLOSED"}:
        raise P7ExactReadOnlyStop("P7_HH_EXACT_STATUS_UNPROVEN")
    title = getattr(evidence, "title", None)
    company = getattr(evidence, "company_name", None)
    description = getattr(evidence, "description", None)
    digest = getattr(evidence, "evidence_digest", None)
    if (not all(isinstance(x, str) and x.strip() for x in (title, company, description))
        or not isinstance(digest, str)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None):
        raise P7ExactReadOnlyStop("P7_HH_EXACT_JD_EVIDENCE_INVALID")
    record: dict[str, object] = {
        "vacancy_id": candidate.vacancy_id,
        "exact_url": candidate.exact_url,
        "preliminary_label": candidate.preliminary_label,
        "status": status,
        "title": title,
        "company_name": company,
        "description": description,
        "evidence_sha256": digest,
        "retrieved_at_utc": _iso_aware(getattr(evidence, "retrieved_at", None)),
        "published_at_utc": (
            _iso_aware(evidence.published_at)
            if getattr(evidence, "published_at", None) is not None else None
        ),
        "work_format": getattr(evidence, "work_format", None),
        "area": getattr(evidence, "area", None),
        "source_kind": _enum_name(getattr(evidence, "source_kind", None)),
        "review_state": "UNREVIEWED_FULL_JD" if status == "LIVE" else "NOT_LIVE_HOLD",
    }
    return record


def audit_candidates(
    fetch_exact: Callable[[ExactCandidate], object],
    *, candidates: tuple[ExactCandidate, ...] = CANDIDATES,
) -> dict[str, object]:
    """Read at most 3 exact URLs; a systemic failure stops remaining requests."""
    if (not candidates or len(candidates) > 3
        or len({c.vacancy_id for c in candidates}) != len(candidates)
        or any(c not in CANDIDATES for c in candidates)):
        raise P7ExactReadOnlyStop("P7_HH_EXACT_ALLOWLIST_INVALID")
    records: list[dict[str, object]] = []
    systemic_stop: str | None = None
    for candidate in candidates:
        try:
            outcome = fetch_exact(candidate)
            evidence = getattr(outcome, "evidence", None)
            failure = getattr(outcome, "failure", None)
            terminal = getattr(outcome, "terminal_observation", None)
            attempts = getattr(outcome, "attempts", None)
            if type(attempts) is not int or attempts != 1:
                raise P7ExactReadOnlyStop("P7_HH_EXACT_MULTIPLE_ATTEMPTS_UNPROVEN")
            if evidence is not None and (failure is not None or terminal is not None):
                raise P7ExactReadOnlyStop("P7_HH_EXACT_RESULT_AMBIGUOUS")
            if evidence is not None:
                records.append(_live_evidence(evidence, candidate))
                continue
            if terminal is not None and failure is None:
                if (getattr(terminal, "vacancy_id", None) != candidate.vacancy_id
                    or getattr(terminal, "exact_url", None) != candidate.exact_url
                    or _enum_name(getattr(terminal, "vacancy_status", None)) != "ARCHIVED"):
                    raise P7ExactReadOnlyStop("P7_HH_EXACT_TERMINAL_IDENTITY_DRIFT")
                records.append({"vacancy_id": candidate.vacancy_id,
                                "exact_url": candidate.exact_url,
                                "status": "ARCHIVED", "review_state": "TERMINAL_HOLD"})
                continue
            if failure is None:
                raise P7ExactReadOnlyStop("P7_HH_EXACT_RESULT_EMPTY")
            code = _enum_name(failure)
            records.append({"vacancy_id": candidate.vacancy_id,
                            "exact_url": candidate.exact_url,
                            "status": "UNRESOLVED", "failure_code": code,
                            "review_state": "FAIL_CLOSED"})
            # Never continue after auth/challenge/rate-limit or any unknown error.
            systemic_stop = code
            break
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            systemic_stop = (str(exc) if isinstance(exc, P7ExactReadOnlyStop)
                             else "P7_HH_EXACT_LOCAL_FAILURE")
            records.append({"vacancy_id": candidate.vacancy_id,
                            "exact_url": candidate.exact_url,
                            "status": "UNRESOLVED", "failure_code": systemic_stop,
                            "review_state": "FAIL_CLOSED"})
            break
    return {
        "schema": "p7-hh-exact-readonly-v1",
        "intent": "JD_RESEARCH_ONLY",
        "candidates_requested": [c.vacancy_id for c in candidates],
        "candidates_observed": len(records),
        "records": records,
        "systemic_stop": systemic_stop,
        "hh_response_history": "NOT_CHECKED",
        "user_consent_to_send": "NOT_REQUESTED",
        "opp_assigned": False,
        "google_sheets_writes": 0,
        "hh_submit_attempts": 0,
        "release_ready": False,
    }


def _launch_isolated_hh_chromium() -> None:
    """Use the existing isolated Chromium profile, not ordinary Chrome."""
    from hh_retrieval.browser_extension_get_only import (
        _discover_m23_extension,
        _restart_dedicated_chrome_headless,
    )
    from hh_retrieval.browser_search_transport import (
        _DEFAULT_PROFILE_PARTS,
        _find_chrome_executable,
        BrowserSearchTransportError,
    )
    from hh_retrieval.phase15_browser_spike import BrowserSpikeTransportError

    local = str(default_state_root().parent)

    profile = default_state_root().joinpath(*_DEFAULT_PROFILE_PARTS[1:])
    if not profile.is_dir() or profile.is_symlink():
        raise P7ExactReadOnlyStop("P7_HH_ISOLATED_PROFILE_UNAVAILABLE")

    try:
        _discover_m23_extension(profile)
    except (BrowserSpikeTransportError, OSError) as exc:
        raise P7ExactReadOnlyStop("P7_HH_ISOLATED_EXTENSION_UNVERIFIED") from exc

    try:
        chrome = _find_chrome_executable(local)
        _restart_dedicated_chrome_headless(
            chrome,
            profile.resolve(strict=True),
            "https://hh.ru/applicant/profile/me",
        )
    except (BrowserSearchTransportError, BrowserSpikeTransportError, OSError) as exc:
        raise P7ExactReadOnlyStop("P7_HH_ISOLATED_CHROMIUM_START_FAILED") from exc


def _fetch_browser(candidate: ExactCandidate) -> object:
    # Import only for the explicit GET-only command, never from verify/recovery.
    from hh_retrieval.browser_exact_transport import BrowserNativeExactFetcher
    from hh_retrieval.phase10 import ExactVacancyRequest

    return BrowserNativeExactFetcher(
        chrome_launcher=_launch_isolated_hh_chromium,
    ).fetch(ExactVacancyRequest(candidate.vacancy_id, candidate.exact_url))


def _is_windows() -> bool:
    return os.name == "nt"


def _write_local_report(payload: dict[str, object], *, at: datetime) -> Path:
    parent = default_state_root()
    directory = parent / "P7HHExactReadOnly"
    for folder in (parent, directory):
        if folder.is_symlink():
            raise P7ExactReadOnlyStop("P7_HH_EXACT_REPORT_SYMLINK_REFUSED")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not folder.is_dir() or folder.is_symlink():
            raise P7ExactReadOnlyStop("P7_HH_EXACT_REPORT_DIR_UNSAFE")
    filename = "exact-jd-" + at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json"
    target = directory / filename
    data = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return target


def main(argv: tuple[str, ...] | None = None) -> int:
    if argv is None:
        argv = tuple(sys.argv[1:])
    if argv:
        print("P7_HH_EXACT_READONLY_BLOCKED: UNSUPPORTED_ARGUMENT", file=sys.stderr)
        return 2
    try:
        report = audit_candidates(_fetch_browser)
        report["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
        path = _write_local_report(report, at=datetime.now(timezone.utc))
    except (P7ExactReadOnlyStop, OSError) as exc:
        # Do not print raw network/page details, cookies, auth headers, or JD text.
        code = str(exc) if isinstance(exc, P7ExactReadOnlyStop) else "LOCAL_IO_FAILURE"
        print("P7_HH_EXACT_READONLY_BLOCKED: " + code, file=sys.stderr)
        return 2
    print("P7_HH_EXACT_READONLY_REPORT=" + str(path))
    print("P7_HH_EXACT_UNREVIEWED=" + str(sum(
        r.get("review_state") == "UNREVIEWED_FULL_JD" for r in report["records"]
    )))
    print("P7_HH_EXACT_NO_OPP_ASSIGNED")
    print("P7_GOOGLE_PRODUCTION_WRITES_DISABLED")
    print("P7_NO_HH_SUBMIT")
    if report["systemic_stop"]:
        print("P7_HH_EXACT_READONLY_STOP=" + str(report["systemic_stop"]))
        return 2
    print("P7_HH_EXACT_READONLY_COMPLETED_UNREVIEWED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
