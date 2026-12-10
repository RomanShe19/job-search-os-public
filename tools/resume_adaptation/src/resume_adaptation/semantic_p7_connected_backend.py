"""Trusted-host P7 production composition; no CLI or packet-granted send authority.

This composes the existing immutable semantic family readback, authenticated HH
surface, full-visible v2 snapshot and connected Sheets transaction. Only an
independent user-decision callback owned by the connected host can authorize
an irreversible submit. This module supplies no such callback or credentials.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from .batch_execution import CANONICAL_FINGERPRINT
from .connected_sheets_stdio import StdioSheetsPort
from .semantic_p7_local_receipt_bound_port import P7LocalReceiptBoundPort
from .hashing import stable_hash
from .hh_strict_resume import full_visible_payload, full_visible_resume_hash
from .issue130_master_projection import MASTER_REVISION_ID, MASTER_V2_HASH
from .issue130_opp0119_live import _read_full_visible
from .semantic_authorized_submit import (
    ApprovedTarget, BoundProof, P7Stop, PreSendProof, SendAuthority,
    SendResult, submit_authorized,
)
from .semantic_native_host import NativeSource, RuntimeDependencies
from .semantic_p7_native_hh import NativeP7HH
from .semantic_p7_sheets_host import ConnectedP7Sheets
from .semantic_pool import ResumeFamily, SlotProof, SlotState, route_family

_SUB = re.compile(r"SUB-([0-9]{4,})")


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass(slots=True)
class ConnectedP7Backend:
    """Use within a NativeP7HH context after independent user consent."""

    packet: dict[str, object]
    port: StdioSheetsPort | P7LocalReceiptBoundPort
    native: NativeP7HH
    state_root: Path
    runtime: RuntimeDependencies | None = None
    source: NativeSource = field(init=False)
    sheets: ConnectedP7Sheets = field(init=False)
    family: ResumeFamily = field(init=False)
    families_by_opp: dict[str, ResumeFamily] = field(default_factory=dict, init=False)
    _proof: dict[str, PreSendProof] = field(default_factory=dict, init=False)
    # Session-local native facts, never packet- or CLI-supplied. These are
    # required for post-confirmation Sheets writes, and are NOT new HH consent.
    _confirmed_native: dict[str, tuple[ApprovedTarget, str, str, str]] = field(
        default_factory=dict, init=False,
    )

    def __post_init__(self) -> None:
        self.source = (NativeSource(self.packet, self.port, self.runtime) if self.runtime
                       else NativeSource(self.packet, self.port))
        self.sheets = ConnectedP7Sheets(
            self.port, snapshot_resolver=self._snapshot_store(),
        )
        scoped = self.packet.get("families")
        expected_opps = set(self.packet.get("items", {}))
        if scoped is not None and (
                not isinstance(scoped, dict) or set(scoped) != expected_opps):
            raise P7Stop("P7_PER_OPP_FAMILY_SCOPE_INVALID")
        ordered = scoped if scoped is not None else {
            opp: self.packet["family"] for opp in expected_opps
        }
        if not ordered:
            raise P7Stop("P7_NO_APPROVED_FAMILY")
        for opp, raw in ordered.items():
            if not isinstance(raw, dict):
                raise P7Stop("P7_FAMILY_PACKET_INVALID")
            slot_dict = raw["slot"]
            if not isinstance(slot_dict, dict):
                raise P7Stop("P7_SLOT_PACKET_INVALID")
            slot = SlotProof(**{**slot_dict, "state": SlotState(slot_dict["state"])})
            family = ResumeFamily(
                family_id=raw["family_id"], version=raw["version"],
                professional_title=raw["professional_title"], slot=slot,
                core_requirements=frozenset(raw["core_requirements"]),
                fact_refs=frozenset(raw["fact_refs"]),
                excluded_requirements=frozenset(raw.get("excluded_requirements", [])),
            )
            family.validate(frozenset(self.source.master.snapshot.facts), MASTER_V2_HASH)
            self.families_by_opp[opp] = family
        # Compatibility alias for existing single-family production packets.
        self.family = next(iter(self.families_by_opp.values()))
        # Bind the guarded local writer to THIS native backend instance only.
        # No CLI, packet or caller callback can activate write approval.
        if isinstance(self.port, P7LocalReceiptBoundPort):
            self.port.bind_native_owner(self)

    def _family(self, opp: str) -> ResumeFamily:
        try:
            return self.families_by_opp[opp]
        except KeyError as exc:
            raise P7Stop("P7_OPP_FAMILY_MISSING") from exc

    def current_pipeline(self, opportunity_id: str) -> list[Mapping[str, object]]:
        return self.sheets.current_pipeline(opportunity_id)

    def applicationlog_contains(self, opportunity_id: str) -> bool:
        return self.sheets.applicationlog_contains(opportunity_id)

    def _prepared_sheet(self, target: ApprovedTarget, cover: str) -> tuple[str, str]:
        index, row = self.sheets._locate(target.opportunity_id)
        if not self.sheets._exact_target(row, target):
            raise P7Stop("P7_SHEETS_APPROVED_TARGET_CHANGED")
        if row[16] != "Готова" or row[20] not in ("", "К отклику") or row[21]:
            raise P7Stop("P7_SHEETS_NOT_CURRENT_READY")
        if row[19] != cover:
            raise P7Stop("P7_SHEETS_COVER_DRIFT")
        family = self._family(target.opportunity_id)
        slot = family.slot
        required = (
            f"HH_POOL | {family.family_id}:v{family.version}"
            f" | hh_id={slot.hh_resume_id} | full={slot.full_visible_sha256}"
            f" | master={MASTER_V2_HASH}"
        )
        if row[18] != required and not str(row[18]).startswith(required + " | prior="):
            raise P7Stop("P7_SHEETS_STABLE_FAMILY_DRIFT")
        try:
            checked = datetime.strptime(str(row[7]), "%d.%m.%Y").date()
        except (ValueError, TypeError) as exc:
            raise P7Stop("P7_SHEETS_H_DATE_INVALID") from exc
        if (date.today() - checked).days not in (0, 1):
            raise P7Stop("P7_SHEETS_H_DATE_STALE")
        formula = self.sheets._read(f"Pipeline!Q{index}:Q{index}", "FORMULA")
        if (len(formula) != 1 or len(formula[0]) != 1
            or not isinstance(formula[0][0], str)
            or not formula[0][0].startswith("=IF(")
            or f"Y{index}" not in formula[0][0]):
            raise P7Stop("P7_SHEETS_Q_FORMULA_DRIFT")
        return str(row[16]), formula[0][0]

    def pre_send(self, target: ApprovedTarget) -> PreSendProof:
        reviewed = self.packet.get("items")
        if not isinstance(reviewed, dict) or target.opportunity_id not in reviewed:
            raise P7Stop("P7_REVIEWED_PACKET_OPP_MISSING")
        item = reviewed[target.opportunity_id]
        if (not isinstance(item, dict)
            or item.get("vacancy_id") != target.vacancy_id
            or item.get("title") != target.vacancy_title
            or item.get("company") != target.company):
            raise P7Stop("P7_REVIEWED_PACKET_TARGET_MISMATCH")
        cover, review = self.source.reviewed_cover(target.opportunity_id, target.vacancy_id)
        q, q_formula = self._prepared_sheet(target, cover)
        jd = self.source.fresh_qualified_jd(target.opportunity_id)
        family = self._family(target.opportunity_id)
        assignment = route_family(
            jd, (family,),
            master_facts=frozenset(self.source.master.snapshot.facts),
            master_sha256=MASTER_V2_HASH,
        )
        slot = family.slot
        if (assignment.hh_resume_id != slot.hh_resume_id
            or assignment.full_visible_sha256 != slot.full_visible_sha256):
            raise P7Stop("P7_ROUTED_FAMILY_ID_DRIFT")
        fingerprint = _digest(slot.hh_resume_id.encode("utf-8"))
        native_summary = self.source.observed_frozen_resume(slot.hh_resume_id)
        if (native_summary.get("hh_resume_id") != slot.hh_resume_id
            or native_summary.get("full_visible_sha256") != slot.full_visible_sha256
            or native_summary.get("full_visible_verified") is not True):
            raise P7Stop("P7_NATIVE_FAMILY_PARITY_FAILED")
        observed, _ = (self.runtime.read_full_visible(fingerprint) if self.runtime
                       else _read_full_visible(fingerprint))
        if full_visible_resume_hash(observed.resume) != slot.full_visible_sha256:
            raise P7Stop("P7_NATIVE_FULL_VISIBLE_CHANGED_AFTER_VERIFICATION")
        payload = full_visible_payload(observed.resume)
        serialized = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        if _digest(serialized) != slot.full_visible_sha256:
            raise P7Stop("P7_NATIVE_SNAPSHOT_HASH_DRIFT")
        # HH now renders the actionable chooser in the ordinary vacancy popup.
        # The legacy /applicant/vacancy_response route frequently redirects and
        # cannot serve as a production PRE_SEND gate. The native popup prepare
        # checks the real initial-state already-applied flag and proves both the
        # exact HH resume ID/selected React state and the exact cover, NO submit.
        form = self.source.hh_form(target.opportunity_id, target.vacancy_id)
        popup = self.source.prepared.get(target.opportunity_id)
        if (form.get("vacancy_id") != target.vacancy_id
            or form.get("vacancy_title") != target.vacancy_title
            or form.get("already_applied") is not False
            or form.get("selected_resume_id") != slot.hh_resume_id
            or popup is None
            or popup.vacancy_id != target.vacancy_id
            or popup.target_fingerprint != fingerprint
            or popup.selected_resume_id != slot.hh_resume_id
            or popup.cover_sha256 != _digest(cover.encode("utf-8"))
            or not popup.selected_state_ref
            or popup.resume_option_count < 1):
            raise P7Stop("P7_NATIVE_POPUP_PRE_SEND_NOT_EXACT")
        from hh_retrieval.action3_jd_invalidation import compute_normalized_jd_sha256
        fresh = getattr(self.source, "fresh", {}).get(target.opportunity_id, {})
        exact_digest = None
        if all(isinstance(fresh.get(k), str) and fresh[k].strip()
               for k in ("vacancy_id", "title", "company", "description")):
            if (fresh["vacancy_id"] != target.vacancy_id
                    or fresh["title"] != target.vacancy_title
                    or fresh["company"] != target.company):
                raise P7Stop("P7_EXACT_JD_IDENTITY_DRIFT")
            exact_digest = compute_normalized_jd_sha256(
                vacancy_id=fresh["vacancy_id"], title=fresh["title"],
                company_name=fresh["company"], description=fresh["description"],
            )
        proof = PreSendProof(
            opportunity_id=target.opportunity_id, vacancy_id=target.vacancy_id,
            company=target.company, vacancy_title=target.vacancy_title,
            q_value=q, q_formula=q_formula, checked_at=jd.observed_at,
            current_live=True, response_allowed=True, already_applied=False,
            unanswered_required=(), supported_central=True,
            hh_resume_id=slot.hh_resume_id, family_id=family.family_id,
            family_frozen_or_reserved=slot.state in (
                SlotState.FROZEN_ACTIVE, SlotState.RESERVED_PRE_SEND,
            ),
            immutable_id_verified=True, master_protected_parity=True,
            full_visible_hash=slot.full_visible_sha256,
            master_hash=MASTER_V2_HASH, family_fingerprint=fingerprint,
            cover_text=cover, cover_sha256=_digest(cover.encode("utf-8")),
            editorial_review=review, full_visible_payload=payload,
            accepted_exact_jd_sha256=exact_digest,
        )
        self._proof[target.opportunity_id] = proof
        return proof

    def allocate_submission_id(self, target: ApprovedTarget) -> str:
        if target.opportunity_id not in self._proof:
            raise P7Stop("P7_SUBMISSION_ID_REQUIRES_PRE_SEND")
        history = self.sheets._log()
        numbers = []
        for row in history:
            if not row or not row[0]:
                continue
            match = _SUB.fullmatch(str(row[0]))
            if match is None:
                raise P7Stop("P7_HISTORY_SUBMISSION_ID_UNKNOWN")
            numbers.append(int(match.group(1)))
        candidate = max(numbers, default=21) + 1
        if candidate > 9999:
            raise P7Stop("P7_SUBMISSION_ID_LIMIT")
        if self.sheets.applicationlog_contains(target.opportunity_id):
            raise P7Stop("P7_SUBMISSION_ALREADY_EXISTS")
        return f"SUB-{candidate:04d}"

    def _snapshot_store(self):
        # The accepted existing v2 implementation owns snapshot persistence.
        from jobsync_quality.full_visible_submission_snapshot import (
            FullVisibleSubmissionSnapshotStore,
        )
        return FullVisibleSubmissionSnapshotStore(self.state_root / "snapshots-v2")

    def freeze_v2(
        self, target: ApprovedTarget, proof: PreSendProof, submission_id: str,
    ) -> str:
        if self._proof.get(target.opportunity_id) != proof:
            raise P7Stop("P7_SNAPSHOT_PROOF_NOT_CURRENT")
        spec = {
            "opportunity_id": target.opportunity_id, "vacancy_id": target.vacancy_id,
            "family_id": self._family(target.opportunity_id).family_id,
            "family_version": self._family(target.opportunity_id).version,
            "operation": "REUSE_IMMUTABLE_SEMANTIC_FAMILY",
            "hh_resume_id": proof.hh_resume_id,
            "master_hash": proof.master_hash,
        }
        frozen = self._snapshot_store().freeze(
            opportunity_id=target.opportunity_id,
            submission_id=submission_id,
            vacancy_id=target.vacancy_id,
            source_fork_fingerprint=proof.family_fingerprint,
            master_revision=MASTER_REVISION_ID,
            master_hash=proof.master_hash,
            canonical_base_fingerprint=CANONICAL_FINGERPRINT,
            adaptation_spec_id="RAS-P7-FROZEN-SEMANTIC-REUSE",
            adaptation_spec_hash="sha256:" + stable_hash(spec),
            full_visible_payload=proof.full_visible_payload,
            full_visible_hash=proof.full_visible_hash,
        )
        return frozen.resume_version

    def resolve_v2(
        self, reference: str, opportunity_id: str, submission_id: str,
    ) -> Mapping[str, object]:
        snapshot = self._snapshot_store().resolve(
            reference, expected_opportunity_id=opportunity_id,
            expected_submission_id=submission_id,
        )
        if not isinstance(snapshot.content, bytes):
            raise P7Stop("P7_SNAPSHOT_CONTENT_NOT_BYTES")
        return {
            "opportunity_id": opportunity_id,
            "submission_id": submission_id, "vacancy_id": snapshot.vacancy_id,
            "full_visible_hash": snapshot.full_visible_hash,
            "content_sha256": hashlib.sha256(snapshot.content).hexdigest(),
            "source_fork_fingerprint": snapshot.source_fork_fingerprint,
            "master_hash": snapshot.master_hash,
        }

    def bind_exact(
        self, target: ApprovedTarget, proof: PreSendProof, submission_id: str,
    ) -> BoundProof:
        if self._proof.get(target.opportunity_id) != proof:
            raise P7Stop("P7_HH_BIND_PROOF_NOT_CURRENT")
        # Re-read the exact Q/H/S/T payload immediately before native bind.
        q, formula = self._prepared_sheet(target, proof.cover_text)
        if q != proof.q_value or formula != proof.q_formula:
            raise P7Stop("P7_HH_BIND_Q_FORMULA_CHANGED")
        return self.native.bind_exact(
            target, hh_resume_id=proof.hh_resume_id,
            submission_id=submission_id, cover=proof.cover_text,
            expected_resume_title=self._family(target.opportunity_id).slot.title,
        )

    def persist_intent_once(
        self, target: ApprovedTarget, submission_id: str, reference: str,
    ) -> None:
        proof = self._proof.get(target.opportunity_id)
        if proof is None:
            raise P7Stop("P7_DURABLE_INTENT_WITHOUT_PRE_SEND")
        q, formula = self._prepared_sheet(target, proof.cover_text)
        if q != proof.q_value or formula != proof.q_formula:
            raise P7Stop("P7_INTENT_Q_FORMULA_CHANGED")
        if self.sheets.applicationlog_contains(target.opportunity_id):
            raise P7Stop("P7_INTENT_APPLOG_ALREADY_PRESENT")
        self.native.persist_intent_once(target, submission_id, reference)

    def _require_confirmed_native(
        self, target: ApprovedTarget, submission_id: str,
        reference: str, cover: str,
    ) -> None:
        expected = (target, submission_id, reference, _digest(cover.encode("utf-8")))
        if self._confirmed_native.get(target.opportunity_id) != expected:
            raise P7Stop("P7_SHEETS_WRITE_WITHOUT_MATCHING_NATIVE_HH_CONFIRMATION")

    def submit_once(
        self, target: ApprovedTarget, submission_id: str,
        reference: str, cover: str,
    ) -> SendResult:
        result = self.native.submit_once(target, submission_id, reference, cover)
        if not isinstance(result, SendResult):
            raise P7Stop("P7_NATIVE_SEND_RECEIPT_INVALID")
        if result.state == "SUBMITTED_CONFIRMED":
            proof = self._proof.get(target.opportunity_id)
            if (result.dispatch_attempted is not True or result.target_used is not True
                or proof is None or proof.cover_sha256 != _digest(cover.encode("utf-8"))
                or target.opportunity_id in self._confirmed_native):
                raise P7Stop("P7_NATIVE_CONFIRMED_RECEIPT_OR_COVER_DRIFT")
            self._confirmed_native[target.opportunity_id] = (
                target, submission_id, reference, _digest(cover.encode("utf-8")),
            )
        return result

    def append_confirmed_log(
        self, target: ApprovedTarget, submission_id: str,
        reference: str, cover: str,
    ) -> None:
        self._require_confirmed_native(target, submission_id, reference, cover)
        self.sheets.append_confirmed_log(target, submission_id, reference, cover)

    def readback_log(
        self, target: ApprovedTarget, submission_id: str,
        reference: str, cover: str,
    ) -> bool:
        self._require_confirmed_native(target, submission_id, reference, cover)
        return self.sheets.readback_log(target, submission_id, reference, cover)

    def _confirmed_log_time(self, target: ApprovedTarget) -> str:
        receipt = self._confirmed_native.get(target.opportunity_id)
        log = self.sheets._pending_log.get(target.opportunity_id)
        if (log is None or receipt is None or receipt[0] != target
            or (log[0], log[4]) != receipt[1:3]):
            raise P7Stop("P7_PIPELINE_REQUIRES_MATCHING_CANONICAL_LOG")
        # The JS host validates V's Moscow date against the canonical log's
        # write timestamp, not a separate clock read taken after log readback.
        return log[2]

    def mark_sent_pipeline(self, target: ApprovedTarget, submitted_at: str) -> None:
        self.sheets.mark_sent_pipeline(target, self._confirmed_log_time(target))

    def readback_pipeline(self, target: ApprovedTarget, submitted_at: str) -> bool:
        return self.sheets.readback_pipeline(target, self._confirmed_log_time(target))


def run_trusted_p7(
    *, packet: dict[str, object], port: StdioSheetsPort | P7LocalReceiptBoundPort,
    installed_root: Path, state_root: Path,
    authority: SendAuthority | None,
    trusted_user_decision: Callable[[SendAuthority], bool] | None,
) -> dict[str, object]:
    """Host-only composition; no direct packet/flag/env authorization path."""
    if authority is None:
        return {"status": "AUTHORIZATION_PENDING", "items": [],
                "submit_attempts": 0, "submitted_confirmed": 0}
    requested = tuple(item.opportunity_id for item in authority.targets)
    # Validate authority BEFORE starting extension/connected reads.
    authority.verify(
        requested, trusted_user_decision=trusted_user_decision,
        now=datetime.now(timezone.utc),
    )
    if not isinstance(packet.get("items"), dict):
        raise P7Stop("P7_REVIEWED_PACKET_MISSING")
    if set(packet["items"]) != set(requested):
        raise P7Stop("P7_PACKET_NOT_EXACT_APPROVED_ALLOWLIST")
    if "families" in packet and set(packet["families"]) != set(requested):
        raise P7Stop("P7_PER_OPP_FAMILY_SCOPE_INVALID")
    with NativeP7HH(installed_root, state_root) as native:
        backend = ConnectedP7Backend(packet, port, native, state_root)
        return submit_authorized(
            requested, authority=authority,
            trusted_user_decision=trusted_user_decision, backend=backend,
        )
