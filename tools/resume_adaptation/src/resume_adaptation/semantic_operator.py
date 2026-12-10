"""#137 fail-closed semantic pool batch coordinator.

One logical call per run. In production a genuine authorized HH+Sheets provider
is REQUIRED; local receipts cannot impersonate a connected Sheets writer.
No submissions are implemented. PLAN_ONLY never performs external writes.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Protocol

from .batch_execution import (
    BatchContractError, BatchItemBlock, BatchSystemicStop,
    StagedReadback, _fresh_date, _local_eligible, exact_vacancy_id, verify_staging,
)
from .semantic_pool import (
    FamilyAssignment, PoolBlock, PoolStop, QualifiedJD, ResumeFamily, guard_exact_immutable_readback, require_per_opp_cover, route_family,
)


@dataclass(frozen=True, slots=True)
class OperatorOptions:
    opps: tuple[str, ...]
    run_id: str
    mode: str = "PLAN_ONLY"
    max_ready: int = 8
    max_fresh_checks: int = 13

    def validate(self) -> None:
        if self.mode not in {"PLAN_ONLY", "PREPARE_ONLY"}:
            raise BatchContractError("SUBMIT_REQUIRES_NEW_EXPLICIT_AUTHORIZATION_AND_IMPLEMENTATION")
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,100}", self.run_id):
            raise BatchContractError("RUN_ID_INVALID")
        if (not self.opps or len(self.opps) > 13 or len(set(self.opps)) != len(self.opps)
            or any(not re.fullmatch(r"OPP-[0-9]{4,}", opp) for opp in self.opps)):
            raise BatchContractError("OPP_SCOPE_INVALID")
        if not 1 <= self.max_ready <= 8 or not 1 <= self.max_fresh_checks <= 13:
            raise BatchContractError("BOUNDED_BATCH_LIMIT_INVALID")


class SemanticOperatorProvider(Protocol):
    """Adapters MUST be current/live and owned by authorized transports."""

    def pipeline_rows(self, opp: str) -> list[dict[str, object]]: ...
    def applicationlog_contains(self, opp: str) -> bool: ...
    def fresh_qualified_jd(self, opp: str) -> QualifiedJD: ...
    def hh_form(self, opp: str, vacancy_id: str) -> Mapping[str, object]: ...
    def observed_frozen_resume(self, hh_resume_id: str) -> Mapping[str, object]: ...
    def reviewed_cover(self, opp: str, vacancy_id: str) -> tuple[str, Mapping[str, object]]: ...
    def bind_cover(self, opp: str, vacancy_id: str, assignment: FamilyAssignment,
                   cover: str) -> str: ...
    def stage_hst(self, row: dict[str, object], date: str, version: str,
                  cover: str) -> StagedReadback: ...


def execute(
    options: OperatorOptions, provider: SemanticOperatorProvider,
    *, families: tuple[ResumeFamily, ...],
    master_facts: frozenset[str], master_sha256: str,
) -> dict[str, object]:
    options.validate()
    started = time.monotonic()
    output: list[dict[str, object]] = []
    seen_vacancies: set[str] = set()
    fresh_checks = ready = hstq = bindings = 0
    systemic: str | None = None
    for opp in options.opps:
        if ready >= options.max_ready:
            break
        ts = time.monotonic()
        item: dict[str, object] = {"opportunity_id": opp, "status": "BLOCKED_ITEM_LOCAL"}
        try:
            current = provider.pipeline_rows(opp)
            if len(current) != 1 or current[0].get("opportunity_id") != opp:
                raise PoolStop("PIPELINE_EXACT_ROW_NOT_UNIQUE")
            row = current[0]
            if provider.applicationlog_contains(opp) or row.get("sent_date") or row.get("stage") not in {"", "К отклику"}:
                item.update(status="SKIPPED", reason="HISTORICAL_SUBMISSION_OR_STAGE")
            elif reason := _local_eligible(row):
                item.update(status="SKIPPED", reason=reason)
            else:
                vacancy_id = exact_vacancy_id(row)
                if vacancy_id in seen_vacancies:
                    raise PoolStop("CROSS_OPP_DUPLICATE_VACANCY")
                seen_vacancies.add(vacancy_id)
                item["vacancy_id"] = vacancy_id
                if options.mode == "PLAN_ONLY":
                    item.update(status="PLANNED", reason="LIVE_JD_AND_HH_READBACK_REQUIRED_NO_WRITES")
                elif fresh_checks >= options.max_fresh_checks:
                    raise PoolBlock("FRESH_CHECK_LIMIT")
                else:
                    jd = provider.fresh_qualified_jd(opp)
                    fresh_checks += 1
                    if jd.opportunity_id != opp or jd.vacancy_id != vacancy_id:
                        raise PoolStop("FRESH_JD_CROSS_OPP_DRIFT")
                    date = _fresh_date({"observed_at": jd.observed_at})
                    assign = route_family(jd, families, master_facts=master_facts,
                                          master_sha256=master_sha256)
                    form = provider.hh_form(opp, vacancy_id)
                    if (form.get("vacancy_id") != vacancy_id
                        or form.get("vacancy_title") != jd.current_title):
                        raise PoolStop("HH_FORM_WRONG_TARGET")
                    if form.get("already_applied") is True:
                        item.update(status="SKIPPED", reason="HH_ALREADY_APPLIED")
                    elif form.get("already_applied") is not False:
                        raise PoolStop("HH_ALREADY_APPLIED_UNKNOWN")
                    elif form.get("chooser_observation_state") not in {
                        "EXPANDED_READ_ONLY", "ALREADY_RENDERED"
                    }:
                        # Initial responseAllowed/responseImpossible are not
                        # real HH popup eligibility evidence (user UI proof).
                        raise PoolBlock("HH_ACTUAL_CHOOSER_UNVERIFIED")
                    elif (not isinstance(form.get("candidate_resume_ids"), (list, tuple))
                          or assign.hh_resume_id not in form["candidate_resume_ids"]):
                        raise PoolBlock("HH_EXACT_RESUME_NOT_PRESENT_IN_CHOOSER")
                    elif form.get("selected_resume_id") != assign.hh_resume_id:
                        raise PoolBlock("HH_EXACT_RESUME_NOT_SELECTED_IN_UI")
                    else:
                        family = next(x for x in families if x.family_id == assign.family_id)
                        if family.slot.state.value not in {"FROZEN_ACTIVE", "RESERVED_PRE_SEND"}:
                            raise PoolBlock("FAMILY_NOT_VERIFIED_FOR_PRE_SEND_REUSE")
                        obs = provider.observed_frozen_resume(assign.hh_resume_id)
                        guard_exact_immutable_readback(
                            assignment=assign, slot=family.slot,
                            actual_hh_resume_id=str(obs.get("hh_resume_id", "")),
                            actual_title=str(obs.get("title", "")),
                            actual_full_visible_sha256=str(obs.get("full_visible_sha256", "")),
                            master_sha256=master_sha256,
                            observed_full_visible_verified=obs.get("full_visible_verified") is True,
                        )
                        cover, review = provider.reviewed_cover(opp, vacancy_id)
                        # Editorial and formatting precede HH binding and Sheets stage.
                        require_per_opp_cover(
                            opp=opp, vacancy_id=vacancy_id, cover=cover,
                            editorial_review=review, observed_bound_cover=cover,
                        )
                        bound = provider.bind_cover(opp, vacancy_id, assign, cover)
                        require_per_opp_cover(
                            opp=opp, vacancy_id=vacancy_id, cover=cover,
                            editorial_review=review, observed_bound_cover=bound,
                        )
                        bindings += 1
                        # Re-resolve authoritatively directly before write; no stale row-number use.
                        again = provider.pipeline_rows(opp)
                        if len(again) != 1 or again[0] != row or provider.applicationlog_contains(opp):
                            raise PoolStop("PIPELINE_PRE_WRITE_IDENTITY_OR_HISTORY_DRIFT")
                        version = (f"HH_POOL | {assign.family_id}:v{assign.family_version}"
                                   f" | hh_id={assign.hh_resume_id}"
                                   f" | full={assign.full_visible_sha256}"
                                   f" | master={master_sha256}")
                        previous = row.get("resume_version", "")
                        if not isinstance(previous, str):
                            raise PoolStop("PIPELINE_RESUME_VERSION_INVALID")
                        if previous.startswith("HH_POOL | "):
                            if previous != version and not previous.startswith(version + " | prior="):
                                raise PoolStop("PIPELINE_PREPARED_FAMILY_DRIFT")
                            version = previous
                        elif previous:
                            # Retain the accepted document/version reference verbatim.
                            version += " | prior=" + previous
                        readback = provider.stage_hst(row, date, version, cover)
                        verify_staging(readback, opp, date, version, cover)
                        hstq += 1
                        ready += 1
                        item.update(status="READY", reason="HH_AND_HSTQ_CONFIRMED",
                                    family_id=assign.family_id, hh_resume_id=assign.hh_resume_id)
        except (PoolBlock, BatchItemBlock) as exc:
            item.update(status="BLOCKED_ITEM_LOCAL", reason=str(exc))
        except (PoolStop, BatchSystemicStop) as exc:
            systemic = str(exc)
            item.update(status="STOPPED_SYSTEMIC", reason=systemic)
        except Exception as exc:
            systemic = "UNEXPECTED_PROVIDER_FAILURE:" + type(exc).__name__
            item.update(status="STOPPED_SYSTEMIC", reason=systemic)
        item["seconds"] = round(time.monotonic() - ts, 3)
        output.append(item)
        if systemic:
            break
    return {
        "schema_version": 1, "issue": 137, "run_id": options.run_id,
        "mode": options.mode,
        # This generic coordinator cannot attest provider authenticity. Even a
        # mock attaining max_ready must never be reported as production PASS.
        # Native-host IO and independent connected readbacks are separate evidence.
        "status": "STOPPED_SAFE" if systemic else
            ("PLAN_ONLY_COMPLETE" if options.mode == "PLAN_ONLY" else
             "SIMULATED_ONLY" if ready >= options.max_ready else "PARTIAL"),
        "items": output, "ready": ready, "fresh_checks": fresh_checks,
        "hh_cover_binds": bindings, "hstq_live_readbacks": hstq,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "systemic_stop": systemic,
        "application_submits": 0, "applicationlog_appends": 0,
        "sent_field_writes": 0, "q_direct_writes": 0,
        "hh_resume_mutations": 0, "master_mutations": 0,
    }


class LocalPlanProvider:
    """Offline snapshot for safe CLI preview, explicitly NOT Sheets write authority."""

    def __init__(self, packet: dict[str, object]) -> None:
        if (packet.get("source") != "GOOGLE_SHEETS_CONNECTOR_LIVE_READ"
            or packet.get("sheet") != "Pipeline"
            or packet.get("sheet_id") != 860219):
            raise BatchContractError("PIPELINE_RECEIPT_UNTRUSTED")
        self.rows = packet["records"]
        self.logged = set(packet.get("applicationlog_opp_ids", []))

    def pipeline_rows(self, opp: str) -> list[dict[str, object]]:
        return [x for x in self.rows if x.get("opportunity_id") == opp]

    def applicationlog_contains(self, opp: str) -> bool:
        return opp in self.logged

    def __getattr__(self, name: str) -> object:
        raise BatchSystemicStop("AUTHORIZED_HH_SHEETS_PROVIDER_NOT_CONNECTED:" + name)


def main() -> int:
    p = argparse.ArgumentParser(description="#137 semantic HH pool operator; PLAN_ONLY default; zero sends")
    p.add_argument("--mode", choices=["PLAN_ONLY", "PREPARE_ONLY", "SUBMIT_AUTHORIZED"],
                   default="PLAN_ONLY")
    p.add_argument("--opps", required=True, help="Exact distinct comma-separated OPP IDs, max 13")
    p.add_argument("--run-id", default="issue137-plan")
    p.add_argument("--max-ready", type=int, default=8)
    p.add_argument("--input", type=Path, required=True, help="Current Google Sheets connector Pipeline snapshot")
    p.add_argument("--freshness", type=Path, help="Current authenticated HH GET-only receipt")
    p.add_argument("--forms", type=Path, help="Current authenticated HH form-inspection receipt")
    p.add_argument("--output", type=Path, required=True, help="Private, append-only result path")
    args = p.parse_args()
    try:
        options = OperatorOptions(tuple(args.opps.split(",")), args.run_id, args.mode, args.max_ready)
        options.validate()
        if args.output.exists():
            raise BatchSystemicStop("RECEIPT_ALREADY_EXISTS_NO_OVERWRITE")
        packet = json.loads(args.input.read_text(encoding="utf8"))
        if args.mode == "PREPARE_ONLY":
            if not args.freshness or not args.forms:
                raise BatchSystemicStop("CURRENT_HH_FRESHNESS_AND_FORMS_REQUIRED")
            from .semantic_preflight import bounded_real_preflight
            freshness = json.loads(args.freshness.read_text(encoding="utf8"))
            forms = json.loads(args.forms.read_text(encoding="utf8"))
            result = bounded_real_preflight(
                pipeline=packet, freshness=freshness, forms=forms,
                opps=options.opps, run_id=options.run_id,
            )
        else:
            result = execute(options, LocalPlanProvider(packet), families=(),
                             master_facts=frozenset(), master_sha256="unverified")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        print(json.dumps({k:v for k,v in result.items() if k!="items"}, ensure_ascii=False))
        return 0 if not result["systemic_stop"] else 2
    except (BatchContractError, BatchSystemicStop, ValueError, OSError) as exc:
        print(json.dumps({"status":"STOPPED_SAFE","reason":str(exc),
                          "application_submits":0,"hstq_live_readbacks":0}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
