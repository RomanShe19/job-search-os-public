"""Read-only current HH resume-slot census via the accepted local Chromium extension.

Never treats draft/unpublished as proof of an unused slot. Private identifiers
stay on the local device, outside the repository; no HH or Sheets mutations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from hh_retrieval.browser_extension_get_only import (
    BrowserNativeExtensionGetOnlyFetcher, launch_dedicated_chrome_get_only,
)
from .runtime_paths import default_state_root
from .browser_native_resume_observation import (
    _INVENTORY_PATH, _INVENTORY_URL, _capture_authenticated,
)
from .semantic_resume_cards import parse_hh_resume_cards
from .extension_runtime_sync import temporary_exact_extension

SLOT_CAP = 20


def reconcile_census_with_forms(inventory: dict, forms: dict) -> dict[str, object]:
    """Cross-source slot classification: unknown unfinished != reusable.

    The form evidence contains SHA-256 identifiers, not a list of supposedly
    free draft IDs. Nothing here promotes a slot to FREE_VERIFIED.
    """
    rows = inventory.get("rows")
    observations = forms.get("rows")
    if (inventory.get("complete_account_census") is not True
        or not isinstance(rows, list) or not rows
        or not isinstance(observations, list) or forms.get("checks") != len(observations)
        or forms.get("stop_reason") is not None):
        raise ValueError("INVENTORY_OR_FORM_RECEIPTS_INCOMPLETE")
    raw_ids = [item.get("hh_resume_id") for item in rows]
    if any(not isinstance(i, str) or not i for i in raw_ids) or len(set(raw_ids)) != len(raw_ids):
        raise ValueError("INVENTORY_IDS_MISSING_OR_DUPLICATE")
    # The first #137 read discovered only 8 completed IDs. Current card parser
    # independently observes all twenty, including unfinished cards. Both
    # receipt formats are supported without upgrading an unknown slot to free.
    all_have_state = all(type(item.get("unfinished")) is bool for item in rows)
    if any("unfinished" in item for item in rows) and not all_have_state:
        raise ValueError("INVENTORY_CARD_STATE_PARTIAL")
    complete_rows = [item for item in rows if not item["unfinished"]] if all_have_state else rows
    draft_count = sum(item["unfinished"] for item in rows) if all_have_state else None
    expected_refs = {
        "sha256:" + hashlib.sha256(item["hh_resume_id"].encode()).hexdigest()
        for item in complete_rows
    }
    complete = [x.get("form") for x in observations
                if x.get("form") is not None and x.get("status") == "SKIPPED_NOT_ELIGIBLE"
                and x.get("reason") == "HH_RESPONSE_NOT_POSSIBLE"]
    if not complete:
        raise ValueError("NO_HH_FORM_VISIBILITY_PROOF")
    unfinished: set[int] = set()
    for proof in complete:
        if not isinstance(proof, dict):
            raise ValueError("FORM_PROOF_INVALID")
        refs = proof.get("server_resume_refs")
        hidden = proof.get("hidden_server_resume_refs")
        if (not isinstance(refs, list) or not isinstance(hidden, list)
            or set(refs) != expected_refs or len(refs) != len(expected_refs)
            or set(hidden) != expected_refs or len(hidden) != len(expected_refs)
            or proof.get("server_resume_count") != len(complete_rows)
            or proof.get("hidden_server_resume_count") != len(complete_rows)
            or proof.get("response_impossible") is not True
            or proof.get("pre_submit_blocker") != "APP_RESPONSE_IMPOSSIBLE_ALL_COMPLETE_RESUMES_HIDDEN"):
            raise ValueError("HH_FORM_RESUME_ID_OR_VISIBILITY_DRIFT")
        count = proof.get("unfinished_resume_count")
        if (type(count) is not int or count < 0 or
            count + len(complete_rows) > SLOT_CAP or
            (draft_count is not None and count != draft_count)):
            raise ValueError("UNFINISHED_SLOT_COUNT_INVALID")
        unfinished.add(count)
    if len(unfinished) != 1:
        raise ValueError("UNFINISHED_SLOT_COUNT_DRIFT")
    missing = next(iter(unfinished))
    return {
        "schema_version": 1, "state": "READ_ONLY_RECONCILED",
        "complete_hidden_count": len(complete_rows), "complete_ids_matched": len(expected_refs),
        "unfinished_unverified_count": missing,
        "account_slot_count": len(complete_rows) + missing,
        "safe_free_verified": 0,
        "all_known_complete_not_selectable": True,
        "all_twenty_ids_observed": bool(all_have_state and len(rows) == SLOT_CAP),
        "history_confirmation_state": "INCOMPLETE",
        # "hidden" is the HH form's hiddenResumeIds membership, NOT an
        # independent reading of the account's saved visibility policy.
        "published_state": "ALL_KNOWN_COMPLETE_FORM_SERVER_HIDDEN",
        "visibility_setting_inferred": False,
        "moderation_status_inferred": False,
        "hidden_source": "HH_FORM_INITIAL_STATE_HIDDEN_RESUME_IDS",
        "observed_form_count": len(complete),
        "hh_writes": 0, "pipeline_writes": 0, "application_submits": 0,
    }


def census(
    fetcher: object, *, limit: int = SLOT_CAP, include_details: bool = True,
) -> dict[str, object]:
    """Read exact HH cards including unfinished slots; never infer freedom."""
    if not 1 <= limit <= SLOT_CAP:
        raise ValueError("HH_CENSUS_LIMIT_INVALID")
    html = _capture_authenticated(
        fetcher, url=_INVENTORY_URL, path=_INVENTORY_PATH,
        require_inventory_marker=True,
    )
    cards = parse_hh_resume_cards(html, slot_cap=SLOT_CAP)
    rows: list[dict[str, object]] = []
    for card in cards[:limit]:
        detail = None
        if include_details:
            path = "/resume/" + card.resume_id
            detail = _capture_authenticated(
                fetcher, url="https://hh.ru" + path, path=path,
                require_inventory_marker=False,
            )
        rows.append({
            "hh_resume_id": card.resume_id,
            "title": card.title,
            "unfinished": card.unfinished,
            "detail_sha256": (
                "sha256:" + hashlib.sha256(detail.encode("utf-8")).hexdigest()
                if isinstance(detail, str) else None
            ),
            "state": "UNKNOWN_HOLD",
            "history_verified_unused": False,
            "full_visible_master_parity": "UNPROVEN",
            "visibility": "UNPROVEN",
            "source": "AUTHENTICATED_HH_GET_ONLY",
        })
    return {
        "schema_version": 2, "observed_at": datetime.now(timezone.utc).isoformat(),
        "total_observed": len(cards),
        "details_read": len(rows) if include_details else 0,
        "complete_account_census": len(rows) == len(cards),
        "complete_count": sum(not c.unfinished for c in cards),
        "unfinished_count": sum(c.unfinished for c in cards),
        "slot_cap": SLOT_CAP,
        "rows": rows, "hh_mutations": 0, "application_submits": 0,
        "history_completeness": "UNPROVEN",
        "free_verified": 0, "unknown_hold": len(rows),
    }


def main() -> int:
    p = argparse.ArgumentParser(description="HH resume GET-only audit; no mutation")
    p.add_argument("--max-details", type=int, default=SLOT_CAP)
    p.add_argument("--card-only", action="store_true",
                   help="One authenticated profile GET; do not read individual resume details")
    p.add_argument("--private-output", type=Path)
    p.add_argument("--installed-root", type=Path, required=True)
    a = p.parse_args()
    destination = a.private_output
    if destination is None:
        destination = default_state_root() / "issue137" / "hh_inventory_private.json"
    if "job-search-os-issue137" in str(destination).lower():
        raise SystemExit("PRIVATE_INVENTORY_INSIDE_REPOSITORY_FORBIDDEN")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with temporary_exact_extension(a.installed_root):
            with BrowserNativeExtensionGetOnlyFetcher(timeout_seconds=45.0) as fetcher:
                ext = launch_dedicated_chrome_get_only()
                fetcher.wait_extension_ready(extension_id=ext, timeout_seconds=15.0)
                fetcher.wait_extension_worker_ready(extension_id=ext, timeout_seconds=15.0)
                result = census(
                    fetcher, limit=a.max_details, include_details=not a.card_only,
                )
    except Exception as exc:
        print(json.dumps({
            "state": "STOPPED_SAFE", "error": type(exc).__name__ + ":" + str(exc)[:150],
            "hh_mutations": 0, "application_submits": 0,
        }))
        return 2
    destination.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({
        "state": "READ_ONLY_COMPLETE" if result["complete_account_census"] else "PARTIAL",
        "total_observed": result["total_observed"], "details_read": result["details_read"],
        "complete_count": result["complete_count"],
        "unfinished_count": result["unfinished_count"],
        "free_verified": 0, "unknown_hold": result["unknown_hold"],
        "history_completeness": result["history_completeness"],
        "private_path": str(destination), "hh_mutations": 0, "application_submits": 0,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
