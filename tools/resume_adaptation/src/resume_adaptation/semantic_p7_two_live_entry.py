"""Two exact HH opportunities: live pre-send, H/S/T/Q and consent-gated one-shot E2E.

Only reuses reviewed full-JD facts and frozen HH resume families. The native
Windows dialog is the sole authority for an irreversible HH send. No flags,
packet fields or environment variables can grant send consent.
"""
from __future__ import annotations

from resume_adaptation.runtime_paths import default_state_root

import argparse
import hashlib
import inspect
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from hh_retrieval.browser_extension_get_only import (
    BrowserNativeExtensionGetOnlyFetcher,
    _DEFAULT_PROFILE_PARTS,
    launch_dedicated_chrome_get_only,
)

from .batch_execution import BatchSystemicStop
from .cover_editorial_gate import (
    CANONICAL_SKILLS, PROJECT_POLICY, REDAKTURA_CHECKS, REDPOLITIKA_CHECKS,
    verify_editorial_review,
)
from .cover_format_gate import validate_cover_format
from .extension_runtime_sync import _backup_root, temporary_exact_extension
from .issue130_master_projection import MASTER_V2_HASH, load_issue130_master_projection
from .issue130_opp0119_live import _read_full_visible
from .hh_strict_resume import verify_vacancy_fork
from .semantic_authorized_submit import ApprovedTarget, P7Stop
from .semantic_connected_provider import ConnectedSemanticProvider
from .semantic_inventory import census
from .semantic_native_host import NativeSource
from .semantic_operator import OperatorOptions, execute
from .semantic_p7_batch_two_preflight import _identity, _read_jd, _guard, SOURCE
from .semantic_p7_google_desktop import _private_state_dir, verified_session
from .semantic_p7_google_write_transport import P7GoogleWriteTransport
from .semantic_p7_local_receipt_bound_port import P7LocalReceiptBoundPort
from .semantic_p7_windows_consent import run_windows_interactive_p7
from .semantic_pool import ResumeFamily, SlotProof, SlotState
from .semantic_sheets_host import ConnectedHSTStage, SPREADSHEET_ID


# Immutable accepted names, master-parity digests, and identifiers (hashed only).
# Raw HH resume IDs are resolved exclusively in the authenticated local account.
SCOPE: tuple[tuple[str, str, str, str, str, str, str], ...] = (
    ("OPP-0244", "138072991", "Инсап", "Delivery менеджер",
     "Менеджер B2B-внедрений и интеграций", "b2b_delivery_integrations",
     "a3051921f0bfd66a2f801301b3361b43e8e6a228c67ea9d17cf902bf06182fc3"),
    ("OPP-0245", "138070548", "Fix Price. IT",
     "Менеджер проекта (IT-проект в сфере Ecommerce)",
     "Менеджер IT-проектов", "it_project_delivery",
     "e3ca4b78d44f1fad15892e54c4fde899a39a6e2ee8f716183f8976753d9f6bbb"),
)
EXPECTED_FULL = {
    "OPP-0244": "sha256:b1a68bef692c3ae6f94d5aeb79342a0d1a20c93a9cc94ffeb9ad4ab4abef4cbd",
    "OPP-0245": "sha256:342488429956e5b6412831022ef5a66e591ace3ab18673eed2c4fe46faa47049",
}
EXPECTED_JD = {
    "OPP-0244": ("sha256:5e56de4ef8440808ed0aa03419dc75ab2aa4e11c9ef785ee802013235fcfd08c",
                  "2ac7342c0b3782ee281400d2670599ab6e77ed3935bb2237811b25dbf2bb2d1f"),
    "OPP-0245": ("sha256:d118060808c9698e8f3ecbe4f41c97e378f24b8323f3ae1d236bac56bd05d7ae",
                  "8209dd8169eb9642e69162acf1de34803e17d5abe29312bf14b3690524c2ffdf"),
}
# Keys are requirements actually stated under "Что мы ждём" / "Мы ожидаем".
# Fix Price e-commerce software releases are a stretch in duties, NOT falsely
# attributed as proven prior employment. Insurtech is only a desirable in JD.
REQUIREMENTS = {
    "OPP-0244": {
        "delivery_pm_3y": ("MASTER-153-636c263e9a",),
        "api_integrations": ("MASTER-1319-21c61ae761",),
        "stakeholder_projects": ("MASTER-1710-60e9f6ed03",),
        "business_metrics": ("MASTER-3291-c065d520ce", "MASTER-2272-9f4ab4fec6"),
        "proactive_ownership": ("MASTER-568-edad0b5c84", "MASTER-2118-ac4a0ffc1a"),
    },
    "OPP-0245": {
        "pm_3y": ("MASTER-153-636c263e9a",),
        "project_methodologies": ("MASTER-1258-ea622e0e41",),
        "cross_team_communication": ("MASTER-1710-60e9f6ed03",),
        "project_coordination": ("MASTER-990-7f34f5e7a8", "MASTER-3015-3505424f92"),
        "project_tools": ("MASTER-1258-ea622e0e41",),
        "cross_project_product_interaction": ("MASTER-1991-a7dd68cadb", "MASTER-2635-af17d7aea6"),
    },
}
# Exact approved letters remain private in Google Sheets T335/T336.
EXPECTED_COVER_SHA = {
    "OPP-0244": "sha256:a48b2c9729287b66678a83ee100fa46867620ae25ea5ad73d12c2e3c2774d81b",
    "OPP-0245": "sha256:3c396bd89b1fd3757cade326645130ccd727aee93d190f8465df067d900a6cc2",
}


def _digest(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _review(opp: str, vacancy: str, cover: str) -> dict[str, object]:
    """Editorial review of these exact user-accepted covers, never arbitrary text."""
    note = (
        "Accepted exact Russian cover reviewed against master facts and full "
        "vacancy description on 2026-10-14. Evidence: 4+ years B2B IT, "
        "Tapper 600+ restaurants, onboarding -35%, OSMI 20+ implementations; "
        "Fix Price salary 250-300 thousand RUB net, not gross. "
        "No insurtech/e-commerce-release ownership falsely asserted."
    )
    review: dict[str, object] = {
        "schema_version": 1, "status": "PASS", "opportunity_id": opp,
        "vacancy_id": vacancy, "cover_sha256": _digest(cover),
        "canonical_skills": CANONICAL_SKILLS, "project_policy": PROJECT_POLICY,
        "reviewer": "assistant_editorial_manual",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "checks": {
            "redaktura": {x: "PASS" for x in REDAKTURA_CHECKS},
            "redpolitika": {x: "PASS" for x in REDPOLITIKA_CHECKS},
        },
        "evidence_note": note,
    }
    validate_cover_format(cover)
    verify_editorial_review(opportunity_id=opp, vacancy_id=vacancy,
                            cover_text=cover, review=review)
    return review


def _load_session() -> Any:
    state = _private_state_dir()
    session, _credentials, _store = verified_session(
        state=state, client_config=state / "client_oauth_desktop.json",
    )
    return session


def _private_output() -> tuple[Path, Path]:
    root = default_state_root()
    _guard(root.is_dir() and not root.is_symlink(), "P7_PRIVATE_ROOT_INVALID")
    _guard(not (_backup_root() / "backup-manifest.json").exists(),
           "P7_EXTENSION_RESTORE_PENDING")
    evidence = root / "P7HHBatchPrep"
    _guard(evidence.is_dir() and not evidence.is_symlink(), "P7_CHOOSER_DIR_MISSING")
    receipt = evidence / "pre-send-20261014T100300801627Z.json"
    _guard(receipt.is_file() and not receipt.is_symlink(), "P7_TWO_CHOOSER_PROOF_MISSING")
    recorded = json.loads(receipt.read_text(encoding="utf-8"))
    _guard(recorded.get("schema") == "p7-two-readonly-prep-v1"
           and recorded.get("systemic_stop") is None
           and recorded.get("extension_originals_restored") is True
           and recorded.get("hh_submit_attempts") == 0
           and recorded.get("google_sheets_writes") == 0
           and {r.get("vacancy_id") for r in recorded.get("items", [])}
           == {row[1] for row in SCOPE}
           and all(r.get("decision") == "HH_CHOOSER_FAMILY_TITLE_OBSERVED_NOT_BOUND"
                   for r in recorded["items"]),
           "P7_TWO_CHOOSER_RECEIPT_INVALID")
    report_dir = root / "P7TwoProduction"
    _guard(not report_dir.is_symlink(), "P7_E2E_REPORT_SYMLINK")
    report_dir.mkdir(exist_ok=True)
    return root, report_dir


def _inventory(installed: Path) -> dict[str, str]:
    with temporary_exact_extension(installed):
        with BrowserNativeExtensionGetOnlyFetcher(timeout_seconds=45) as fetcher:
            ext = launch_dedicated_chrome_get_only()
            fetcher.wait_extension_ready(extension_id=ext, timeout_seconds=15)
            fetcher.wait_extension_worker_ready(extension_id=ext, timeout_seconds=15)
            result = census(fetcher, limit=20, include_details=False)
    _guard(result.get("complete_account_census") is True
           and result.get("hh_mutations") == 0
           and result.get("application_submits") == 0,
           "P7_HH_ACCOUNT_CENSUS_UNVERIFIED")
    output: dict[str, str] = {}
    for opp, _vac, _company, _title, family_title, _fid, expected_fp in SCOPE:
        matches = [r for r in result["rows"]
                   if r.get("title") == family_title
                   and r.get("unfinished") is False
                   and isinstance(r.get("hh_resume_id"), str)
                   and hashlib.sha256(r["hh_resume_id"].encode()).hexdigest() == expected_fp]
        _guard(len(matches) == 1, "P7_RESUME_ID_NOT_EXACT_" + opp)
        output[opp] = matches[0]["hh_resume_id"]
    _guard(len(set(output.values())) == 2, "P7_FAMILY_IDS_NOT_DISTINCT")
    return output


def _master_parity(installed: Path, resume_ids: Mapping[str, str]) -> None:
    master = load_issue130_master_projection()
    with temporary_exact_extension(installed):
        for opp, raw_id in resume_ids.items():
            fp = _digest(raw_id)
            observed, _private = _read_full_visible(fp)
            title = next(x[4] for x in SCOPE if x[0] == opp)
            verification = verify_vacancy_fork(
                master=master.resume, fork=observed.resume,
                current_vacancy_title=title,
                platform_representation_gaps=observed.platform_representation_gaps,
                platform_derived_fields=observed.platform_derived_fields,
            )
            _guard(verification.passed and
                   verification.full_visible_resume_hash == EXPECTED_FULL[opp],
                   "P7_MASTER_FULL_VISIBLE_DRIFT_" + opp)


def _covers_from_connected_sheets(session: Any) -> dict[str, str]:
    # Read-only: signed master-approved per-OPP T values, not caller-provided
    # cover text. The SHA manifest prevents silent mutation of accepted prose.
    port = P7GoogleWriteTransport(session=session, approve=lambda _kind: False)
    rows = port.read(spreadsheet_id=SPREADSHEET_ID,
                     range_a1="Pipeline!T335:T336", value_render_option="FORMATTED_VALUE")
    _guard(len(rows) == 2 and all(len(row) == 1 for row in rows),
           "P7_ACCEPTED_COVERS_NOT_FOUND")
    covers: dict[str, str] = {}
    for (opp, *_), row in zip(SCOPE, rows, strict=True):
        cover = str(row[0])
        _guard(_digest(cover) == EXPECTED_COVER_SHA[opp],
               "P7_ACCEPTED_COVER_CHANGED_" + opp)
        validate_cover_format(cover)
        covers[opp] = cover
    return covers


def _build_packets(root: Path, resume_ids: Mapping[str, str],
                   covers: Mapping[str, str]) -> dict[str, dict]:
    jd_records = {r["vacancy_id"]: r for r in _read_jd(
        root / "P7HHExactReadOnly" / SOURCE)}
    master_facts = set(load_issue130_master_projection().snapshot.facts)
    packets: dict[str, dict] = {}
    for opp, vac, company, title, family_title, fid, fp in SCOPE:
        source = jd_records[vac]
        sha, body_sha = EXPECTED_JD[opp]
        _guard(source["company_name"] == company and source["title"] == title
               and source["evidence_sha256"] == sha
               and hashlib.sha256(source["description"].encode()).hexdigest() == body_sha,
               "P7_REVIEWED_FULL_JD_DRIFT_" + opp)
        evidence = REQUIREMENTS[opp]
        refs = frozenset(r for values in evidence.values() for r in values)
        _guard(refs <= master_facts, "P7_REVIEWED_MASTER_FACTREF_MISSING_" + opp)
        cover = covers[opp]
        _guard(_digest(resume_ids[opp]).removeprefix("sha256:") == fp,
               "P7_HH_FAMILY_FINGERPRINT_DRIFT_" + opp)
        slot = {
            "hh_resume_id": resume_ids[opp], "title": family_title,
            "state": "FROZEN_ACTIVE" if opp == "OPP-0245" else "RESERVED_PRE_SEND",
            "full_visible_sha256": EXPECTED_FULL[opp],
            "master_sha256": MASTER_V2_HASH,
            "history_scope": ("HH_AND_SHEETS_VERIFIED" if opp == "OPP-0245"
                              else "USER_ALL_TIME_ATTESTED_CURRENT_12_DRAFT_IDS"),
            "first_used_opp": "OPP-0064" if opp == "OPP-0245" else None,
            "full_visible_verified": True,
        }
        family = {
            "family_id": fid, "version": 1, "professional_title": family_title,
            "slot": slot,
            "core_requirements": list(evidence), "fact_refs": sorted(refs),
            "excluded_requirements": [],
        }
        item = {
            "vacancy_id": vac, "company": company, "title": title,
            "jd_sha256": "sha256:" + body_sha,
            "evidence_refs": {k: list(v) for k, v in evidence.items()},
            "unsupported_central": [], "desirable_requirements": [],
            "qualification_reviewed": True,
            "review": _review(opp, vac, cover), "cover": cover,
            "source_exact_jd_sha256": sha,
            "review_status": "APPLY" if opp == "OPP-0244" else "STRETCH",
        }
        packets[opp] = {"family": family, "items": {opp: item}}
    return packets


class StagingPort:
    """Permit H/S/T only while semantic operator calls its proven stage_hst."""
    def __init__(self, session: Any):
        self._armed = False
        self.confirmed_batch_updates = 0
        self.writer = P7GoogleWriteTransport(session=session, approve=self._approve)

    def _approve(self, operation: str) -> bool:
        return self._armed and operation == "PREPARE_HST"

    def read(self, *, spreadsheet_id: str, range_a1: str,
             value_render_option: str) -> Sequence[Sequence[object]]:
        return self.writer.read(spreadsheet_id=spreadsheet_id,
                                range_a1=range_a1, value_render_option=value_render_option)

    def batch_update(self, *, spreadsheet_id: str,
                     requests: Sequence[Mapping[str, object]]) -> Mapping[str, object]:
        response = self.writer.batch_update(spreadsheet_id=spreadsheet_id,
                                             requests=requests)
        self.confirmed_batch_updates += 1
        return response


class VerifiedStageProvider(ConnectedSemanticProvider):
    """Only the actual verified semantic call stack may arm HST writes."""
    def stage_hst(self, row: dict[str, object], date: str, version: str,
                  cover: str):
        port = self.sheets.port
        if port._armed:
            raise P7Stop("P7_STAGE_NESTED_NOT_ALLOWED")
        port._armed = True
        try:
            return super().stage_hst(row, date, version, cover)
        finally:
            port._armed = False


def _stage_packet(opp: str, packet: dict, session: Any, installed: Path) -> dict:
    source_port = StagingPort(session)
    source = NativeSource(packet, source_port)
    raw = packet["family"]
    slot = SlotProof(**{**raw["slot"], "state": SlotState(raw["slot"]["state"])})
    family = ResumeFamily(
        family_id=raw["family_id"], version=raw["version"],
        professional_title=raw["professional_title"], slot=slot,
        core_requirements=frozenset(raw["core_requirements"]),
        fact_refs=frozenset(raw["fact_refs"]),
    )
    family.validate(frozenset(source.master.snapshot.facts), MASTER_V2_HASH)
    provider = VerifiedStageProvider(source, ConnectedHSTStage(source_port, max_sheet_row=996))
    with temporary_exact_extension(installed):
        result = execute(
            OperatorOptions(opps=(opp,), run_id="P7_TWO_REAL_PREP_20261014",
                            mode="PREPARE_ONLY", max_ready=1),
            provider, families=(family,),
            master_facts=frozenset(source.master.snapshot.facts),
            master_sha256=MASTER_V2_HASH,
        )
    _guard(result["systemic_stop"] is None and result["ready"] == 1
           and result["hstq_live_readbacks"] == 1
           and result["application_submits"] == 0,
           "P7_HSTQ_NOT_VERIFIED_" + opp + ":" + str(result["items"][0].get("reason", "")))
    _guard(source_port.confirmed_batch_updates <= 1,
           "P7_PREPARE_WRITE_COUNT_INVALID")
    return {"opportunity_id": opp, "ready": True,
            "confirmed_prepare_writes": source_port.confirmed_batch_updates,
            "hh_submits": 0}


def _verify_release_bridge() -> None:
    # Release must not send unless local source contains the accepted
    # positive-native-receipt -> canonical Sheets writer attestation.
    from .semantic_p7_connected_backend import ConnectedP7Backend
    from .semantic_p7_native_hh import NativeP7HH
    # Check both exact production bug fixes BEFORE requesting approval.
    if ("inspect_form(" in inspect.getsource(ConnectedP7Backend.pre_send)
        or "P7_NATIVE_POPUP_PRE_SEND_NOT_EXACT" not in inspect.getsource(
            ConnectedP7Backend.pre_send)
        or "len(matches[0]) in (8, 9)" not in inspect.getsource(
            P7GoogleWriteTransport.read)):
        raise P7Stop("P7_APPROVED_E2E_SOURCE_FIX_NOT_APPLIED")
    if (not callable(getattr(ConnectedP7Backend, "_require_confirmed_native", None))
        or not callable(getattr(ConnectedP7Backend, "submit_once", None))
        or not callable(getattr(P7LocalReceiptBoundPort, "bind_native_owner", None))
        or not callable(getattr(NativeP7HH, "persist_intent_once", None))):
        raise P7Stop("P7_TRUSTED_NATIVE_RECEIPT_GATE_NOT_INSTALLED")


def _submit_packet(opp: str, packet: dict, session: Any,
                   installed: Path, state_root: Path) -> dict:
    _verify_release_bridge()
    from .semantic_p7_connected_backend import ConnectedP7Backend
    from .semantic_p7_native_hh import NativeP7HH
    # Construct a throwaway native-owner+port composition before the consent
    # dialog; a missing bridge is a pre-dispatch error, not a post-send surprise.
    probe_port = P7LocalReceiptBoundPort(session)
    probe_backend = ConnectedP7Backend(
        packet, probe_port, NativeP7HH(installed, state_root), state_root,
    )
    if probe_port._owner is not probe_backend:
        raise P7Stop("P7_NATIVE_SHEETS_HOST_OWNER_NOT_BOUND")
    record = next(x for x in SCOPE if x[0] == opp)
    target = ApprovedTarget(opp, record[1], record[2], record[3])
    # A real, active-session Windows GUI approval is mandatory; closing the
    # dialog means zero sends. The host confirms exactly one vacancy per click.
    port = P7LocalReceiptBoundPort(session)
    result = run_windows_interactive_p7(
        packet=packet, port=port, installed_root=installed,
        state_root=state_root, targets=(target,), max_sends=1,
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-only", action="store_true",
                        help="Verify and stage H/S/T/Q but do not request HH send consent")
    args = parser.parse_args()
    state: dict[str, object] = {
        "schema": "p7-two-live-e2e-v1", "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "targets": [r[0] for r in SCOPE], "prepared": [], "sends": [],
        "systemic_stop": None,
    }
    root, report_dir = _private_output()
    session = _load_session()
    installed = _identity(default_state_root().joinpath(*_DEFAULT_PROFILE_PARTS[1:]))
    try:
        resume_ids = _inventory(installed)
        _master_parity(installed, resume_ids)
        covers = _covers_from_connected_sheets(session)
        packets = _build_packets(root, resume_ids, covers)
        for opp, *_ in SCOPE:
            prepared = _stage_packet(opp, packets[opp], session, installed)
            state["prepared"].append(prepared)
            print("P7_PRE_SEND=" + opp + ":READY_HSTQ_VERIFIED")
        if args.prepare_only:
            print("P7_APPROVAL_REQUIRED_FOR_HH_SEND")
        else:
            # No native HH sends happen until BOTH rows are independently ready.
            state_root = root / "P7NativeTwoSend"
            _guard(not state_root.is_symlink(), "P7_SEND_STATE_DIR_SYMLINK")
            state_root.mkdir(exist_ok=True)
            for idx, (opp, *_rest) in enumerate(SCOPE):
                if idx:
                    time.sleep(5)
                result = _submit_packet(opp, packets[opp], session, installed, state_root)
                state["sends"].append({"opportunity_id": opp, **result})
                print("P7_E2E_ITEM=" + opp + ":" + str(result["status"]))
                if result["status"] != "PASS" or result["submitted_confirmed"] != 1:
                    raise P7Stop("P7_SEND_UNCONFIRMED_NO_NEXT_OPP")
    except Exception as exc:
        state["systemic_stop"] = (
            str(exc)[:160] if isinstance(exc, (P7Stop, BatchSystemicStop, RuntimeError))
            else "UNEXPECTED:" + type(exc).__name__
        )
        print("P7_E2E_STOP=" + state["systemic_stop"])
    finally:
        path = report_dir / ("e2e-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json")
        with path.open("x", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, ensure_ascii=False)
        print("P7_E2E_REPORT=" + str(path))
    return 2 if state["systemic_stop"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
