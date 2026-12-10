"""Native HH popup PREPARE_ONLY. Never submits or stages Sheets readiness."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from .cover_editorial_gate import verify_editorial_review
from .cover_format_gate import validate_cover_format
from .extension_runtime_sync import temporary_exact_extension
from .hh_application_surface import BrowserNativeApplicationSurface, HHApplicationSurfaceError


def prepare(*, freshness: Path, target_proof: Path, parity: Path,
            cover_receipt: Path, installed_root: Path) -> dict[str, object]:
    source = json.loads(freshness.read_text(encoding="utf-8"))
    target = json.loads(target_proof.read_text(encoding="utf-8"))
    baseline = json.loads(parity.read_text(encoding="utf-8"))
    letter = json.loads(cover_receipt.read_text(encoding="utf-8"))
    if (baseline.get("state") != "PASS" or baseline.get("passed") is not True
        or baseline.get("diffs") != [] or baseline.get("protected_field_diffs") != []
        or baseline.get("platform_representation_gaps") != []
        or baseline.get("title") != target.get("title")
        or letter.get("state") != "EDITORIAL_REVIEWED_NOT_BOUND_NOT_READY"):
        raise ValueError("POPUP_PREPARE_SOURCE_AUTHORITY_INVALID")
    opp, vacancy = letter["opportunity_id"], letter["vacancy_id"]
    rows = [row for row in source.get("rows", []) if row.get("opportunity_id") == opp]
    if (source.get("mode") != "READ_ONLY" or source.get("stop_reason") is not None
        or len(rows) != 1 or rows[0].get("vacancy_id") != vacancy
        or rows[0].get("url") != f"https://hh.ru/vacancy/{vacancy}"
        or rows[0].get("evidence_status") != "LIVE"):
        raise ValueError("POPUP_PREPARE_FRESHNESS_INVALID")
    observed = datetime.fromisoformat(rows[0]["observed_at"].replace("Z", "+00:00"))
    age = (datetime.now(timezone.utc) - observed).total_seconds()
    if not 0 <= age <= 86400:
        raise ValueError("POPUP_PREPARE_FRESHNESS_EXPIRED")
    cover = validate_cover_format(letter["cover"])
    verify_editorial_review(opportunity_id=opp, vacancy_id=vacancy,
                            cover_text=cover, review=letter["review"])
    fingerprint = target["id_ref"]
    with temporary_exact_extension(installed_root) as extension:
        print("EXTENSION_SYNCED:" + json.dumps(extension), flush=True)
        with BrowserNativeApplicationSurface(timeout_seconds=45,
                accepted_target_fingerprint=fingerprint) as surface:
            result = surface.prepare_vacancy_popup(vacancy_id=vacancy,
                target_fingerprint=fingerprint, expected_title=target["title"], cover_text=cover)
    print("EXTENSION_RESTORED", flush=True)
    return {"schema_version": 1, "mode": "PREPARE_ONLY", "opportunity_id": opp,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "form": result.safe_summary(), "extension_source_hash": extension["source_hash"],
            "sheets_ready": False, "pipeline_writes": 0, "applicationlog_appends": 0,
            "application_submits": 0}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("freshness", "target-proof", "parity", "cover-receipt", "installed-root", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("POPUP_PREPARE_RECEIPT_ALREADY_EXISTS")
    try:
        report = prepare(freshness=args.freshness, target_proof=args.target_proof,
                         parity=args.parity, cover_receipt=args.cover_receipt,
                         installed_root=args.installed_root)
        code = 0
    except (HHApplicationSurfaceError, ValueError) as exc:
        report = {"schema_version": 1, "mode": "PREPARE_ONLY", "state": "STOPPED_SAFE",
                  "reason": getattr(exc, "code", str(exc)), "application_submits": 0,
                  "pipeline_writes": 0, "applicationlog_appends": 0}
        code = 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
