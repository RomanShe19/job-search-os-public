"""Bounded semantic operator using native HH and connected host Sheets.

The CLI remains PLAN_ONLY/PREPARE_ONLY. A separately trusted user-authorized
host may invoke run_host_authorized (never a packet/CLI/env send switch).
A reviewed private packet is input evidence, not live send authority.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from dataclasses import dataclass
from typing import Callable

from .batch_execution import BatchSystemicStop
from .batch_live_scan import scan
from .connected_sheets_stdio import StdioSheetsPort
from .cover_editorial_gate import verify_editorial_review
from .cover_format_gate import validate_cover_format
from .extension_runtime_sync import temporary_exact_extension
from .hh_application_surface import BrowserNativeApplicationSurface
from .hh_strict_resume import verify_vacancy_fork
from .issue130_master_projection import MASTER_V2_HASH, load_issue130_master_projection
from .issue130_opp0119_live import _read_full_visible
from .semantic_connected_provider import ConnectedSemanticProvider
from .semantic_operator import OperatorOptions, execute
from .semantic_pool import QualifiedJD, ResumeFamily, SlotProof, SlotState
from .semantic_sheets_host import ConnectedHSTStage, SPREADSHEET_ID


@dataclass(frozen=True)
class RuntimeDependencies:
    """Explicit trusted host bindings; never inferred from packet or environment."""
    scan_exact: Callable[[list[tuple[str, str]], int], dict]
    surface_factory: Callable[..., object]
    read_full_visible: Callable[[str], tuple]
    verified_extension_context: Callable[[], object]


class NativeSource:
    def __init__(self, packet: dict, port: StdioSheetsPort,
                 runtime: RuntimeDependencies | None = None) -> None:
        self.packet, self.port = packet, port
        self.runtime = runtime
        self.master = load_issue130_master_projection()
        self.prepared = {}
        self.fresh = {}
        self.observed = {}

    def _read(self, reference: str) -> list:
        return list(self.port.read(spreadsheet_id=SPREADSHEET_ID,
                                  range_a1=reference, value_render_option="FORMATTED_VALUE"))

    def pipeline_rows(self, opp: str) -> list[dict[str, object]]:
        matches = [i + 2 for i, r in enumerate(self._read("Pipeline!Y2:Y996"))
                   if r == [opp]]
        output = []
        fields = {1: "company", 2: "title", 5: "source_class", 6: "url",
                  9: "geography_fit", 10: "russia_fit", 11: "vacancy_status",
                  12: "search_scope", 13: "allowed", 14: "fit_decision",
                  15: "duplicate_status", 18: "resume_version", 20: "stage",
                  21: "sent_date", 24: "opportunity_id", 25: "priority"}
        for number in matches:
            rows = self._read(f"Pipeline!A{number}:AM{number}")
            if len(rows) != 1 or len(rows[0]) < 39:
                raise BatchSystemicStop("NATIVE_HOST_PIPELINE_ROW_INCOMPLETE")
            if rows[0][38] not in (False, "FALSE"):
                raise BatchSystemicStop("NATIVE_HOST_CRITICAL_UNKNOWN")
            output.append({name: rows[0][index] for index, name in fields.items()})
        return output

    def applicationlog_contains(self, opp: str) -> bool:
        return any(opp in row for row in self._read("ApplicationLog!A2:B1000"))

    def fresh_qualified_jd(self, opp: str) -> QualifiedJD:
        reviewed = self.packet["items"][opp]
        receipt = (self.runtime.scan_exact([(opp, reviewed["vacancy_id"])], 1)
                   if self.runtime else scan([(opp, reviewed["vacancy_id"])], 1))
        if receipt["stop_reason"] or len(receipt["rows"]) != 1:
            raise BatchSystemicStop("NATIVE_HOST_FRESHNESS_FAILED")
        actual = receipt["rows"][0]
        digest = "sha256:" + hashlib.sha256(str(actual.get("description", "")).encode()).hexdigest()
        if (actual.get("evidence_status") != "LIVE" or actual.get("title") != reviewed["title"]
            or actual.get("company") != reviewed["company"] or digest != reviewed["jd_sha256"]):
            raise BatchSystemicStop("NATIVE_HOST_REVIEWED_JD_DRIFT")
        item = self.packet["items"][opp]
        if (item.get("editorial_evidence_schema") == 2
                or (isinstance(item.get("review"), dict)
                    and item["review"].get("schema_version") == 2)):
            from .cover_editorial_evidence import verify_packet_review
            verify_packet_review(item, opp, actual.get("description"))
        self.fresh[opp] = actual
        return QualifiedJD(opportunity_id=opp, vacancy_id=reviewed["vacancy_id"],
            current_title=reviewed["title"], core_requirements=frozenset(reviewed["evidence_refs"]),
            evidence_refs={k: tuple(v) for k, v in reviewed["evidence_refs"].items()},
            unsupported_central=frozenset(reviewed["unsupported_central"]),
            user_owned_requirements=frozenset(reviewed.get("user_owned_requirements", [])),
            user_owned_confirmed=frozenset(reviewed.get("user_owned_confirmed", [])),
            desirable_requirements=frozenset(reviewed.get("desirable_requirements", [])),
            qualification_reviewed=reviewed["qualification_reviewed"] is True,
            source_status="LIVE", observed_at=actual["observed_at"])

    def reviewed_cover(self, opp: str, vacancy_id: str) -> tuple[str, dict]:
        item = self.packet["items"][opp]
        cover = validate_cover_format(item["cover"])
        jd_text = self.fresh.get(opp, {}).get("description")
        verify_editorial_review(opportunity_id=opp, vacancy_id=vacancy_id,
                                cover_text=cover, review=item["review"], jd_text=jd_text)
        if jd_text is not None:
            from .cover_editorial_evidence import verify_packet_review
            verify_packet_review(item, opp, jd_text)
        return cover, item["review"]

    def _family(self, opp: str) -> dict:
        families = self.packet.get("families")
        if families is None:
            return self.packet["family"]
        if not isinstance(families, dict) or opp not in families:
            raise BatchSystemicStop("NATIVE_HOST_PER_OPP_FAMILY_MISSING")
        return families[opp]

    def hh_form(self, opp: str, vacancy_id: str) -> dict:
        item = self.packet["items"][opp]
        slot = self._family(opp)["slot"]
        cover, _ = self.reviewed_cover(opp, vacancy_id)
        fingerprint = "sha256:" + hashlib.sha256(slot["hh_resume_id"].encode()).hexdigest()
        surface_factory = self.runtime.surface_factory if self.runtime else BrowserNativeApplicationSurface
        with surface_factory(timeout_seconds=45,
                accepted_target_fingerprint=fingerprint) as surface:
            prepared = surface.prepare_vacancy_popup(vacancy_id=vacancy_id,
                target_fingerprint=fingerprint, expected_title=slot["title"], cover_text=cover)
        self.prepared[opp] = prepared
        # Native preparation proves not previously applied, exact ID and cover.
        return {"vacancy_id": vacancy_id, "vacancy_title": item["title"],
                "already_applied": False, "chooser_observation_state": "EXPANDED_READ_ONLY",
                "candidate_resume_ids": [prepared.selected_resume_id],
                "selected_resume_id": prepared.selected_resume_id}

    def observed_frozen_resume(self, hh_resume_id: str) -> dict:
        families = self.packet.get("families")
        choices = ([x for x in families.values()] if isinstance(families, dict)
                   else [self.packet["family"]])
        matches = [x["slot"] for x in choices
                   if x["slot"]["hh_resume_id"] == hh_resume_id]
        if not matches:
            raise BatchSystemicStop("NATIVE_HOST_RESUME_NOT_IN_APPROVED_FAMILIES")
        slot = matches[0]
        fingerprint = "sha256:" + hashlib.sha256(hh_resume_id.encode()).hexdigest()
        observed, _ = (self.runtime.read_full_visible(fingerprint)
                       if self.runtime else _read_full_visible(fingerprint))
        result = verify_vacancy_fork(master=self.master.resume, fork=observed.resume,
            current_vacancy_title=slot["title"],
            platform_representation_gaps=observed.platform_representation_gaps,
            platform_derived_fields=observed.platform_derived_fields)
        if not result.passed or result.full_visible_resume_hash != slot["full_visible_sha256"]:
            raise BatchSystemicStop("NATIVE_HOST_FULL_VISIBLE_DRIFT")
        receipt = {"hh_resume_id": hh_resume_id, "title": observed.resume.target_title,
                "full_visible_sha256": result.full_visible_resume_hash,
                "full_visible_verified": True}
        self.observed[hh_resume_id] = receipt
        return receipt

    def bind_cover(self, opp: str, vacancy_id: str, assignment, cover: str) -> str:
        # Rebind after full-visible observation restarted the extension session.
        form = self.hh_form(opp, vacancy_id)
        result = self.prepared[opp]
        if (form["selected_resume_id"] != assignment.hh_resume_id
            or result.cover_sha256 != "sha256:" + hashlib.sha256(cover.encode()).hexdigest()):
            raise BatchSystemicStop("NATIVE_HOST_FINAL_BIND_DRIFT")
        return cover


def run(packet: dict, port: StdioSheetsPort, *, installed_root: Path,
        options: OperatorOptions, runtime: RuntimeDependencies | None = None) -> dict:
    source = NativeSource(packet, port, runtime)
    raw_families = packet.get("families")
    if raw_families is not None:
        if (not isinstance(raw_families, dict)
                or set(raw_families) != set(options.opps)):
            raise BatchSystemicStop("NATIVE_HOST_FAMILY_SCOPE_MISMATCH")
        ordered = [raw_families[opp] for opp in options.opps]
    else:
        ordered = [packet["family"]]
    families = []
    for raw in ordered:
        slot = SlotProof(**{**raw["slot"], "state": SlotState(raw["slot"]["state"])})
        family = ResumeFamily(family_id=raw["family_id"], version=raw["version"],
            professional_title=raw["professional_title"], slot=slot,
            core_requirements=frozenset(raw["core_requirements"]),
            fact_refs=frozenset(raw["fact_refs"]),
            excluded_requirements=frozenset(raw.get("excluded_requirements", [])))
        family.validate(frozenset(source.master.snapshot.facts), MASTER_V2_HASH)
        families.append(family)
    families = tuple(families)
    # Keep protocol stdout exclusively for connected-tool callbacks.
    provider = ConnectedSemanticProvider(source, ConnectedHSTStage(port, max_sheet_row=996))
    if options.mode == "PLAN_ONLY":
        return execute(options, provider, families=families,
                       master_facts=frozenset(source.master.snapshot.facts),
                       master_sha256=MASTER_V2_HASH)
    context = (runtime.verified_extension_context() if runtime else temporary_exact_extension(installed_root))
    with context:
        result = execute(options, provider, families=families,
                       master_facts=frozenset(source.master.snapshot.facts),
                       master_sha256=MASTER_V2_HASH)
    result["native_evidence"] = {
        opp: {"fresh_jd": {k: v for k, v in fresh.items() if k != "description"},
              "popup": source.prepared[opp].safe_summary() if opp in source.prepared else None}
        for opp, fresh in source.fresh.items()
    }
    result["full_visible_observations"] = list(source.observed.values())
    result["connected_host_batch_updates"] = port.confirmed_batch_updates
    return result



def run_host_authorized(
    packet: dict, port: StdioSheetsPort, *, installed_root: Path,
    state_root: Path, authority, trusted_user_decision,
) -> dict[str, object]:
    """Host-only P7 bridge; independent callback must attest exact user consent.

    This is intentionally NOT exposed as a local CLI mode, because packets and
    command flags cannot prove the user's later irreversible send approval.
    """
    from .semantic_p7_connected_backend import run_trusted_p7

    return run_trusted_p7(
        packet=packet, port=port, installed_root=installed_root,
        state_root=state_root, authority=authority,
        trusted_user_decision=trusted_user_decision,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--installed-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--rpc-directory", type=Path)
    parser.add_argument("--mode", choices=["PLAN_ONLY", "PREPARE_ONLY"], default="PLAN_ONLY")
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("NATIVE_HOST_RECEIPT_EXISTS")
    packet = json.loads(args.packet.read_text(encoding="utf-8"))
    options = OperatorOptions(tuple(packet["items"]), args.run_id, args.mode,
                              max_ready=len(packet["items"]))
    port = StdioSheetsPort(sys.stdin, sys.stdout, directory=args.rpc_directory)
    with redirect_stdout(sys.stderr):
        result = run(packet, port, installed_root=args.installed_root, options=options)
    report = {"operator": result, "options": asdict(options),
              "observed_at": datetime.now(timezone.utc).isoformat(),
              "host_requests": port.sequence, "extension_restored": True}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"completed": True, "ready": result["ready"],
                      "systemic_stop": result["systemic_stop"], "submits": 0}), flush=True)
    return 2 if result["systemic_stop"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
