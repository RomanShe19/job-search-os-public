"""Strict HH multi-opportunity batch coordinator.

Pipeline/ApplicationLog remain authoritative. Receipts are bounded evidence,
never a competing application database. Actual HH and Sheets mutations are
backend-owned, serial, and unavailable unless an explicitly verified adapter
is supplied. This module has NO submit dispatcher.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from .hh_strict_resume import normalize_target_title
from .cover_format_gate import CoverFormatError, validate_cover_format
from .cover_editorial_gate import CoverEditorialError, verify_editorial_review

OPP_PATTERN = re.compile(r"^OPP-[0-9]{4,}$")
HASH_PATTERN = re.compile(r"^sha256:[a-f0-9]{64}$")
VAC_PATTERN = re.compile(r"^[1-9][0-9]{5,15}$")
RUN_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{4,100}$")
ALLOWED_MODES = frozenset({"PLAN_ONLY", "PREPARE_ONLY"})
SYSTEMIC_MARKERS = ("AUTH", "CHALLENGE", "CAPTCHA", "RATE_LIMIT", "SESSION",
                    "WRONG_TARGET", "AMBIGUOUS", "READBACK_MISMATCH", "INTEGRITY")
FORMULA_READY = "Готова"
MASTER_HASH = "sha256:642547badc468d724b436c17828ee59f5f0802809c4cb9c77796ae8fa434b05d"
CANONICAL_FINGERPRINT = "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b"
LEGACY_FINGERPRINT = "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62"


class BatchContractError(ValueError):
    pass


class BatchSystemicStop(RuntimeError):
    pass


class BatchItemBlock(RuntimeError):
    pass


@dataclass(frozen=True)
class BatchOptions:
    opps: tuple[str, ...]
    mode: str = "PLAN_ONLY"
    max_candidates: int = 13
    max_fresh_checks: int = 13
    max_ready: int = 8
    stop_on_item_blocker: bool = False
    run_id: str = "issue135-batch"

    def validate(self) -> None:
        if self.mode not in ALLOWED_MODES:
            raise BatchContractError("MODE_NOT_AUTHORIZED")
        if not self.opps or any(OPP_PATTERN.fullmatch(v) is None for v in self.opps):
            raise BatchContractError("OPP_SCOPE_INVALID")
        if len(set(self.opps)) != len(self.opps):
            raise BatchContractError("DUPLICATE_OPP_SCOPE")
        if not 1 <= self.max_candidates <= 13 or len(self.opps) > self.max_candidates:
            raise BatchContractError("CANDIDATE_LIMIT_EXCEEDED")
        if not 1 <= self.max_fresh_checks <= 13:
            raise BatchContractError("FRESH_CHECK_LIMIT_INVALID")
        if not 1 <= self.max_ready <= 8:
            raise BatchContractError("READY_LIMIT_INVALID")
        if RUN_PATTERN.fullmatch(self.run_id) is None:
            raise BatchContractError("RUN_ID_INVALID")


@dataclass(frozen=True)
class PreparedFork:
    opportunity_id: str
    vacancy_id: str
    target_title: str
    fingerprint: str
    full_visible_hash: str
    master_hash: str
    canonical_fingerprint: str
    full_visible_verified: bool
    protected_field_mutations: int
    full_experience_with_prose: int
    skill_count: int
    course_count: int
    education_count: int
    language_count: int
    cover_text: str | None
    cover_bindable: bool
    created: bool
    pre_send_semantic_pass: bool
    fact_refs: tuple[str, ...] = ()
    unsupported_claims: tuple[str, ...] = ()


@dataclass(frozen=True)
class StagedReadback:
    opportunity_id: str
    h: str
    s: str
    t: str
    q: str
    q_formula: str
    unchanged_sent_stage: bool


class BatchBackend(Protocol):
    def pipeline_rows(self, opp: str) -> list[dict[str, object]]: ...
    def applicationlog_contains(self, opp: str) -> bool: ...
    def fresh(self, opp: str) -> dict[str, object] | None: ...
    def form(self, opp: str) -> dict[str, object] | None: ...
    def prepare(self, row: dict[str, object], vacancy: dict[str, object],
                form: dict[str, object]) -> PreparedFork: ...
    def stage(self, row: dict[str, object], h: str, s: str, t: str) -> StagedReadback: ...


def exact_vacancy_id(row: dict[str, object]) -> str:
    url = str(row.get("url", ""))
    match = re.fullmatch(r"https://hh\.ru/vacancy/([1-9][0-9]{5,15})", url)
    if match is None:
        raise BatchItemBlock("HH_URL_IDENTITY_INVALID")
    return match.group(1)


def _local_eligible(row: dict[str, object]) -> str | None:
    if str(row.get("source_class")) != "hh.ru":
        return "NON_HH_SOURCE"
    if row.get("priority") not in {"P1", "P2"}:
        return "PRIORITY_NOT_ACCEPTED"
    for field, allowed in (
        ("geography_fit", {"Подходит"}),
        ("russia_fit", {"Не требуется", "Подтверждено"}),
        ("vacancy_status", {"Активна"}),
        ("search_scope", {"Входит"}),
        ("allowed", {"Допущена"}),
        ("fit_decision", {"Откликаться", "С натяжкой"}),
        ("duplicate_status", {"Не дубль"}),
    ):
        if row.get(field) not in allowed:
            return "PIPELINE_" + field.upper() + "_NOT_ELIGIBLE"
    if row.get("stage") not in ("К отклику", ""):
        return "HISTORICAL_SENT_STAGE"
    return None


def validate_prepared(
    prepared: PreparedFork, *, opp: str, vacancy: str,
    title: str, cover_required: bool,
) -> tuple[str, str]:
    if prepared.opportunity_id != opp or prepared.vacancy_id != vacancy:
        raise BatchSystemicStop("FORK_CROSS_OPP_BINDING")
    if normalize_target_title(prepared.target_title) != normalize_target_title(title):
        raise BatchItemBlock("BLOCKED_TITLE_NOT_EXACT")
    if prepared.fingerprint in {CANONICAL_FINGERPRINT, LEGACY_FINGERPRINT}:
        raise BatchSystemicStop("FORBIDDEN_CANONICAL_OR_LEGACY_FORK")
    if not HASH_PATTERN.fullmatch(prepared.fingerprint):
        raise BatchSystemicStop("FORK_FINGERPRINT_INVALID")
    if not HASH_PATTERN.fullmatch(prepared.full_visible_hash):
        raise BatchSystemicStop("FULL_VISIBLE_HASH_INVALID")
    if prepared.master_hash != MASTER_HASH or prepared.canonical_fingerprint != CANONICAL_FINGERPRINT:
        raise BatchSystemicStop("MASTER_OR_CANONICAL_DRIFT")
    if not prepared.full_visible_verified or prepared.protected_field_mutations:
        raise BatchSystemicStop("FULL_VISIBLE_INTEGRITY_FAILURE")
    if (prepared.full_experience_with_prose != 5 or prepared.skill_count != 28
        or prepared.course_count != 4 or prepared.education_count != 1
        or prepared.language_count != 2):
        raise BatchSystemicStop("FULL_VISIBLE_COMPLETENESS_FAILURE")
    if not prepared.fact_refs:
        raise BatchSystemicStop("MASTER_FACTREF_TRACE_MISSING")
    if prepared.unsupported_claims:
        raise BatchItemBlock("UNSUPPORTED_VACANCY_CLAIMS")
    if not prepared.pre_send_semantic_pass:
        raise BatchItemBlock("PRE_SEND_SEMANTIC_BLOCKED")
    if cover_required and (not prepared.cover_text or not prepared.cover_text.strip()
                           or not prepared.cover_bindable):
        raise BatchItemBlock("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE")
    cover = prepared.cover_text if cover_required else "N/A"
    version = (f"HH_FORK | {opp} | vacancy={vacancy} | title={title}"
               f" | fork={prepared.fingerprint} | full={prepared.full_visible_hash}"
               f" | master={prepared.master_hash}")
    return version, cover


def verify_staging(readback: StagedReadback, opp: str, h: str, s: str, t: str) -> None:
    if readback.opportunity_id != opp:
        raise BatchSystemicStop("PIPELINE_CROSS_OPP_READBACK")
    if (readback.h, readback.s, readback.t) != (h, s, t):
        raise BatchSystemicStop("PIPELINE_HST_READBACK_MISMATCH")
    if not readback.unchanged_sent_stage:
        raise BatchSystemicStop("PIPELINE_SENT_FIELD_CHANGED")
    if not readback.q_formula.startswith("=") or readback.q != FORMULA_READY:
        raise BatchItemBlock("PRE_SEND_FORMULA_Q_NOT_READY")


def _fresh_date(vacancy: dict[str, object]) -> str:
    raw = vacancy.get("observed_at")
    if not isinstance(raw, str):
        raise BatchItemBlock("CURRENT_HH_DATE_UNPROVEN")
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BatchItemBlock("CURRENT_HH_DATE_INVALID") from exc
    if stamp.tzinfo is None:
        raise BatchItemBlock("CURRENT_HH_DATE_TZ_MISSING")
    age = (datetime.now(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    if age < -300 or age > 86400:
        raise BatchItemBlock("CURRENT_HH_EVIDENCE_STALE")
    return stamp.strftime("%Y-%m-%d")


def _form_reason(form: dict[str, object]) -> str | None:
    status = form.get("status")
    if status == "STOPPED_SYSTEMIC":
        raise BatchSystemicStop(str(form.get("reason", "HH_SYSTEMIC_UNKNOWN")))
    if status == "SKIPPED_ALREADY_SUBMITTED":
        return "SKIPPED_ALREADY_SUBMITTED"
    if status == "SKIPPED_NOT_ELIGIBLE":
        return "SKIPPED_NOT_ELIGIBLE"
    if status == "BLOCKED_ITEM_LOCAL":
        return "BLOCKED_ITEM_LOCAL"
    if status != "ELIGIBLE":
        raise BatchItemBlock("CURRENT_HH_FORM_UNPROVEN")
    return None


def run_batch(options: BatchOptions, backend: BatchBackend) -> dict[str, object]:
    options.validate()
    start = time.monotonic()
    items: list[dict[str, object]] = []
    counters = {"fresh_checks": 0, "ready": 0, "blocked": 0, "skipped": 0, "planned": 0,
                "stopped": 0, "fork_created": 0, "fork_reused": 0,
                "exact_title_pass": 0, "full_visible_pass": 0, "pre_send_pass": 0,
                "covers_required": 0, "covers_bound": 0, "covers_na": 0,
                "pipeline_hst_readback": 0, "pipeline_q_readback": 0}
    systemic: str | None = None
    seen_vacancies: set[str] = set()
    for opp in options.opps:
        if counters["ready"] >= options.max_ready:
            break
        began = time.monotonic()
        status, reason = "BLOCKED_ITEM_LOCAL", "UNCLASSIFIED"
        vacancy_id: str | None = None
        created: bool | None = None
        try:
            matches = backend.pipeline_rows(opp)
            if len(matches) != 1:
                raise BatchSystemicStop("PIPELINE_EXACT_ID_NOT_UNIQUE")
            row = matches[0]
            if row.get("opportunity_id") != opp:
                raise BatchSystemicStop("PIPELINE_ROW_IDENTITY_DRIFT")
            if backend.applicationlog_contains(opp) or row.get("sent_date") or (
                row.get("stage") not in ("К отклику", "")
            ):
                status, reason = "SKIPPED_ALREADY_SUBMITTED", "HISTORICAL_SUBMISSION"
            elif blocker := _local_eligible(row):
                status, reason = "SKIPPED_NOT_ELIGIBLE", blocker
            else:
                vacancy_id = exact_vacancy_id(row)
                if vacancy_id in seen_vacancies:
                    raise BatchSystemicStop("CROSS_OPP_DUPLICATE_HH_VACANCY")
                seen_vacancies.add(vacancy_id)
                if options.mode == "PLAN_ONLY":
                    status, reason = "PLANNED", "PLAN_ONLY_NO_MUTATION"
                elif counters["fresh_checks"] >= options.max_fresh_checks:
                    status, reason = "BLOCKED_ITEM_LOCAL", "FRESH_CHECK_LIMIT_REACHED"
                else:
                    fresh = backend.fresh(opp)
                    counters["fresh_checks"] += 1
                    if fresh is None:
                        raise BatchSystemicStop("FRESHNESS_RECEIPT_MISSING")
                    if (fresh.get("opportunity_id") != opp
                        or fresh.get("vacancy_id") != vacancy_id
                        or fresh.get("url") != row.get("url")):
                        raise BatchSystemicStop("FRESHNESS_IDENTITY_MISMATCH")
                    if fresh.get("failure"):
                        failure = str(fresh["failure"]).upper()
                        if any(x in failure for x in SYSTEMIC_MARKERS):
                            raise BatchSystemicStop("HH_SESSION_OR_RATE_LIMIT:" + failure)
                        status, reason = "BLOCKED_ITEM_LOCAL", "HH_LIVE_FETCH_FAILED:" + failure
                    elif fresh.get("evidence_status") != "LIVE":
                        status, reason = "SKIPPED_NOT_ELIGIBLE", "VACANCY_NOT_LIVE"
                    else:
                        check_date = _fresh_date(fresh)
                        form = backend.form(opp)
                        if form is None:
                            raise BatchSystemicStop("FORM_RECEIPT_MISSING")
                        if (form.get("opportunity_id") != opp
                            or form.get("vacancy_id") != vacancy_id):
                            raise BatchSystemicStop("FORM_IDENTITY_DRIFT")
                        form_issue = _form_reason(form)
                        if form_issue:
                            status, reason = form_issue, str(form.get("reason", form_issue))
                        else:
                            observed_title = fresh.get("title")
                            form_title = (form.get("form") or {}).get("vacancy_title")
                            if (not isinstance(observed_title, str)
                                or normalize_target_title(observed_title)
                                != normalize_target_title(str(form_title))):
                                raise BatchSystemicStop("HH_VACANCY_TITLE_DRIFT")
                            # User override: each HH application requires an exact cover,
                            # including response forms that mark it optional.
                            required = True
                            # Pure coordinator: implementation-provided backend is the only mutator.
                            prepared = backend.prepare(row, fresh, form)
                            created = prepared.created
                            accepted_cover = str(row.get("cover", "")).strip()
                            if accepted_cover and prepared.cover_text != accepted_cover:
                                raise BatchItemBlock("ACCEPTED_COVER_CHANGED_OR_DOWNGRADED")
                            s, t = validate_prepared(
                                prepared, opp=opp, vacancy=vacancy_id, title=observed_title,
                                cover_required=required)
                            counters["exact_title_pass"] += 1
                            counters["full_visible_pass"] += 1
                            counters["covers_required"] += int(required)
                            counters["covers_bound"] += int(required)
                            counters["covers_na"] += int(not required)
                            # Backend must re-resolve exact current OPP and anti-submit before any HST edit.
                            readback = backend.stage(row, check_date, s, t)
                            verify_staging(readback, opp, check_date, s, t)
                            counters["pipeline_hst_readback"] += 1
                            counters["pipeline_q_readback"] += 1
                            counters["pre_send_pass"] += 1
                            counters["fork_created" if created else "fork_reused"] += 1
                            status, reason = "READY", "PRE_SEND_AND_FORMULA_Q_PASS"
        except BatchItemBlock as exc:
            status, reason = "BLOCKED_ITEM_LOCAL", str(exc)
        except BatchSystemicStop as exc:
            status, reason = "STOPPED_SYSTEMIC", str(exc)
            systemic = reason
        except Exception as exc:
            status, reason = "STOPPED_SYSTEMIC", "UNEXPECTED_INTEGRITY:" + type(exc).__name__
            systemic = reason
        counters[{"READY": "ready", "BLOCKED_ITEM_LOCAL": "blocked",
                  "STOPPED_SYSTEMIC": "stopped", "PLANNED": "planned"}.get(status, "skipped")] += 1
        items.append({"opportunity_id": opp, "vacancy_id": vacancy_id, "status": status,
                      "reason": reason, "fork_created": created,
                      "seconds": round(time.monotonic()-began, 3)})
        if systemic or (options.stop_on_item_blocker and status == "BLOCKED_ITEM_LOCAL"):
            break
    result_status = ("STOPPED_SAFE" if systemic else
                     "PLAN_ONLY_COMPLETE" if options.mode == "PLAN_ONLY" else
                     "PASS" if counters["ready"] == options.max_ready else "PARTIAL")
    return {
        "schema_version": 1, "issue": 135, "run_id": options.run_id,
        "mode": options.mode, "status": result_status, "scope": list(options.opps),
        "elapsed_seconds": round(time.monotonic()-start, 3),
        "items": items, "counts": counters, "systemic_stop": systemic,
        "ready_opps": [x["opportunity_id"] for x in items if x["status"] == "READY"],
        "application_submits": 0, "applicationlog_appends": 0,
        "pipeline_sent_writes": 0, "q_direct_writes": 0,
        "master_mutations": 0, "canonical_mutations": 0,
        "legacy_mutations": 0, "submission_snapshots": 0,
    }


class ReceiptBackend:
    """Read-only connector receipts; never silently degrades to a write adapter."""

    def __init__(self, snapshot: dict, freshness: dict, forms: dict) -> None:
        self.records = snapshot["records"]
        self.logged = set(snapshot["applicationlog_opportunity_ids"])
        self.freshness = freshness["rows"]
        self.forms = forms["rows"]
        if snapshot.get("source") != "GOOGLE_SHEETS_CONNECTOR_LIVE_READ":
            raise BatchContractError("UNTRUSTED_SHEET_SNAPSHOT")
        if snapshot.get("sheet") != "Pipeline" or snapshot.get("sheet_id") != 860219:
            raise BatchContractError("PIPELINE_SOURCE_IDENTITY_MISMATCH")
        if freshness.get("checks") != len(self.freshness):
            raise BatchContractError("FRESHNESS_RECEIPT_INVALID")
        if forms.get("checks") != len(self.forms):
            raise BatchContractError("FORM_RECEIPT_INVALID")

    def pipeline_rows(self, opp: str) -> list[dict[str, object]]:
        return [r for r in self.records if r.get("opportunity_id") == opp]

    def applicationlog_contains(self, opp: str) -> bool:
        return opp in self.logged

    def fresh(self, opp: str) -> dict[str, object] | None:
        matches = [x for x in self.freshness if x.get("opportunity_id") == opp]
        if len(matches) != 1:
            raise BatchSystemicStop("FRESHNESS_OPP_NOT_UNIQUE")
        return matches[0]

    def form(self, opp: str) -> dict[str, object] | None:
        matches = [x for x in self.forms if x.get("opportunity_id") == opp]
        if len(matches) != 1:
            raise BatchSystemicStop("FORM_OPP_NOT_UNIQUE")
        return matches[0]

    def prepare(self, row: dict, vacancy: dict, form: dict) -> PreparedFork:
        raise BatchSystemicStop("PRODUCTION_HH_FORK_ADAPTER_NOT_CONNECTED")

    def stage(self, row: dict, h: str, s: str, t: str) -> StagedReadback:
        raise BatchSystemicStop("PRODUCTION_SHEETS_WRITER_NOT_CONNECTED")


def future_submit_guard(*, opp: str, approved_allowlist: frozenset[str] | None,
                        snapshot_reference: str, exact_fork_verified: bool,
                        exact_cover_bound: bool = False,
                        cover_text: str | None = None,
                        vacancy_id: str | None = None,
                        editorial_review: dict | None = None) -> None:
    """Pure fail-closed gate. #135 has no live submit entrypoint."""
    if not approved_allowlist or opp not in approved_allowlist:
        raise BatchSystemicStop("EXACT_NEW_SEND_AUTHORIZATION_REQUIRED")
    if not snapshot_reference.startswith("resume-snapshot:v2:" + opp + ":"):
        raise BatchSystemicStop("V2_SNAPSHOT_REQUIRED")
    if not exact_fork_verified:
        raise BatchSystemicStop("FINAL_EXACT_FORK_VERIFICATION_REQUIRED")
    if not exact_cover_bound:
        raise BatchSystemicStop("EXACT_MANDATORY_COVER_BINDING_REQUIRED")
    try:
        validate_cover_format(cover_text)
    except CoverFormatError as exc:
        raise BatchSystemicStop("EXACT_MANDATORY_COVER_FORMAT_REQUIRED:"+str(exc)) from exc
    try:
        verify_editorial_review(opportunity_id=opp, vacancy_id=vacancy_id or "",
                                cover_text=cover_text, review=editorial_review)
    except CoverEditorialError as exc:
        raise BatchSystemicStop("EXACT_MANDATORY_EDITORIAL_REVIEW_REQUIRED:"+str(exc)) from exc


def future_submission_pacing_seconds(reconciliation_state: str) -> int:
    if reconciliation_state == "SUBMITTED_CONFIRMED":
        return 5
    if reconciliation_state == "NOT_SUBMITTED_CONFIRMED":
        return 0  # one-shot is consumed; caller MUST NOT retry
    raise BatchSystemicStop("AMBIGUOUS_SEND_STOP_NO_RETRY")


def main() -> int:
    p = argparse.ArgumentParser(description="Strict multi-OPP HH batch; PLAN_ONLY is safe default")
    p.add_argument("--opps", required=True, help="Comma-separated exact OPP IDs")
    p.add_argument("--mode", default="PLAN_ONLY", choices=sorted(ALLOWED_MODES))
    p.add_argument("--pipeline-snapshot", type=Path, required=True)
    p.add_argument("--freshness-receipt", type=Path, help="Authenticated HH read receipt")
    p.add_argument("--form-receipt", type=Path, help="Authenticated HH form receipt")
    p.add_argument("--max-candidates", type=int, default=13)
    p.add_argument("--max-fresh-checks", type=int, default=13)
    p.add_argument("--max-ready", type=int, default=8)
    p.add_argument("--run-id", default="issue135-batch")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--stop-on-item-blocker", action="store_true")
    args = p.parse_args()
    opts = BatchOptions(
        opps=tuple(x.strip() for x in args.opps.split(",")),
        mode="PLAN_ONLY" if args.dry_run else args.mode,
        max_candidates=args.max_candidates, max_fresh_checks=args.max_fresh_checks,
        max_ready=args.max_ready, stop_on_item_blocker=args.stop_on_item_blocker,
        run_id=args.run_id)
    try:
        opts.validate()
        if opts.mode == "PREPARE_ONLY" and (args.freshness_receipt is None or args.form_receipt is None):
            raise BatchContractError("PREPARE_REQUIRES_AUTHENTICATED_RECEIPTS")
        snapshot = json.loads(args.pipeline_snapshot.read_text(encoding="utf-8"))
        freshness = (json.loads(args.freshness_receipt.read_text(encoding="utf-8"))
                     if args.freshness_receipt else {"checks": 0, "rows": []})
        forms = (json.loads(args.form_receipt.read_text(encoding="utf-8"))
                 if args.form_receipt else {"checks": 0, "rows": []})
        backend = ReceiptBackend(snapshot, freshness, forms)
        result = run_batch(opts, backend)
        result["hh_freshness_checks_transport_total"] = freshness["checks"]
        result["hh_form_inspections_transport_total"] = forms["checks"]
        result["hh_freshness_elapsed_seconds"] = freshness.get("elapsed_seconds")
        result["hh_form_elapsed_seconds"] = forms.get("elapsed_seconds")
    except (BatchContractError, OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
        result = {"status": "STOPPED_SAFE", "reason": str(exc),
                  "application_submits": 0, "applicationlog_appends": 0}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=True))
    return 2 if result["status"] == "STOPPED_SAFE" else 0


if __name__ == "__main__":
    raise SystemExit(main())
