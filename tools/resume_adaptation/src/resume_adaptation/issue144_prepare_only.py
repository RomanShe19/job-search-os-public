"""Bounded Action 2 PREPARE_ONLY seam over the existing native semantic host.

This accepts a caller-built packet and a separately recorded exact-cover user
acceptance. It does not discover candidates, create editorial PASS evidence, or
provide any send path. Current Pipeline/JD/family checks remain in native host.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Mapping, Sequence

from .batch_execution import BatchContractError
from .semantic_native_host import run as run_native
from .semantic_native_host import RuntimeDependencies
from .semantic_operator import OperatorOptions

_OPP = re.compile(r"OPP-[0-9]{4,}")
_VACANCY = re.compile(r"[1-9][0-9]{5,15}")


def cover_sha256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def run_prepare_only(
    packet: dict,
    port,
    *,
    installed_root: Path,
    run_id: str,
    inspected_count: int,
    approved_targets: Sequence[Mapping[str, str]],
    cover_acceptances: Mapping[str, Mapping[str, str]],
    mode: str = "PREPARE_ONLY",
    runtime: RuntimeDependencies | None = None,
) -> dict:
    """Validate exact target/cover approvals, then call the existing native run.

    `approved_targets` are the caller's separately reviewed, current Pipeline
    identities. NativeSource independently re-reads Pipeline and live JD before
    any PREPARE write. Acceptance entries bind each OPP to exact cover bytes.
    """
    if mode not in {"PLAN_ONLY", "PREPARE_ONLY"}:
        raise BatchContractError("ISSUE144_PREPARE_MODE_INVALID")
    if type(inspected_count) is not int or not 0 <= inspected_count <= 25:
        raise BatchContractError("ISSUE144_INSPECTED_LIMIT_INVALID")
    if not isinstance(packet, dict) or not isinstance(packet.get("items"), dict):
        raise BatchContractError("ISSUE144_PACKET_INVALID")
    items = packet["items"]
    opps = tuple(items)
    if not 1 <= len(opps) <= 10 or len(set(opps)) != len(opps):
        raise BatchContractError("ISSUE144_PREPARED_LIMIT_INVALID")
    if any(not isinstance(opp, str) or not _OPP.fullmatch(opp) for opp in opps):
        raise BatchContractError("ISSUE144_OPP_INVALID")
    if inspected_count < len(opps):
        raise BatchContractError("ISSUE144_INSPECTED_COUNT_BELOW_TARGETS")
    if not isinstance(approved_targets, Sequence) or len(approved_targets) != len(opps):
        raise BatchContractError("ISSUE144_APPROVED_TARGET_SCOPE_MISMATCH")

    targets: dict[str, Mapping[str, str]] = {}
    for target in approved_targets:
        if not isinstance(target, Mapping):
            raise BatchContractError("ISSUE144_APPROVED_TARGET_INVALID")
        opp = target.get("opportunity_id")
        vid = target.get("vacancy_id")
        if (not isinstance(opp, str) or not _OPP.fullmatch(opp)
                or not isinstance(vid, str) or not _VACANCY.fullmatch(vid)
                or opp in targets):
            raise BatchContractError("ISSUE144_APPROVED_TARGET_IDENTITY_INVALID")
        targets[opp] = target
    if set(targets) != set(opps):
        raise BatchContractError("ISSUE144_APPROVED_TARGET_SCOPE_MISMATCH")

    families = packet.get("families")
    if not isinstance(families, dict) or set(families) != set(opps):
        raise BatchContractError("ISSUE144_PER_OPP_FAMILY_SCOPE_REQUIRED")
    if not isinstance(cover_acceptances, Mapping) or set(cover_acceptances) != set(opps):
        raise BatchContractError("ISSUE144_COVER_ACCEPTANCE_SCOPE_MISMATCH")
    for opp in opps:
        item = items[opp]
        target = targets[opp]
        if not isinstance(item, dict):
            raise BatchContractError("ISSUE144_ITEM_INVALID")
        if (item.get("vacancy_id") != target["vacancy_id"]
                or item.get("company") != target.get("company")
                or item.get("title") != target.get("title")):
            raise BatchContractError("ISSUE144_PACKET_PIPELINE_IDENTITY_MISMATCH")
        cover = item.get("cover")
        if not isinstance(cover, str) or not cover:
            raise BatchContractError("ISSUE144_COVER_MISSING")
        approval = cover_acceptances[opp]
        if (not isinstance(approval, Mapping)
                or approval.get("opportunity_id") != opp
                or approval.get("vacancy_id") != target["vacancy_id"]
                or approval.get("cover_sha256") != cover_sha256(cover)
                or approval.get("accepted") is not True):
            raise BatchContractError("ISSUE144_EXACT_USER_COVER_ACCEPTANCE_REQUIRED")
        review = item.get("review")
        if (not isinstance(review, Mapping)
                or review.get("schema_version") != 2
                or item.get("editorial_evidence_schema") != 2):
            raise BatchContractError("ISSUE144_SCHEMA2_EDITORIAL_EVIDENCE_REQUIRED")

    options = OperatorOptions(
        opps=opps, run_id=run_id, mode=mode,
        max_ready=min(len(opps), 8), max_fresh_checks=min(len(opps), 10),
    )
    options.validate()
    return run_native(packet, port, installed_root=installed_root, options=options,
                      runtime=runtime)
