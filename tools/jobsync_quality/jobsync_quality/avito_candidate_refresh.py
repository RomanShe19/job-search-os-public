from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from jobsync_quality.avito_pilot import AvitoPilotError, execute_pilot
from jobsync_quality.avito_reconcile import AvitoReconciliationError, reconcile
from jobsync_quality.contracts import load_json

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class AvitoCandidateRefreshError(RuntimeError):
    """Raised when fresh Avito candidate evidence is incomplete or unsafe."""


def _require_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AvitoCandidateRefreshError(f"{field} must be a non-empty string")
    return value.strip()


def _require_sha256(value: Any, field: str) -> str:
    text = _require_string(value, field)
    if _SHA256_RE.fullmatch(text) is None:
        raise AvitoCandidateRefreshError(f"{field} must be a SHA-256 digest")
    return text


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def validate_packet_title_integrity(packet: dict[str, Any]) -> int:
    vacancies = packet.get("vacancies")
    vacancy_count = packet.get("vacancy_count")
    if not isinstance(vacancies, list):
        raise AvitoCandidateRefreshError("candidate packet vacancies must be a list")
    if not isinstance(vacancy_count, int) or isinstance(vacancy_count, bool):
        raise AvitoCandidateRefreshError("candidate packet vacancy_count must be an integer")
    if len(vacancies) != vacancy_count:
        raise AvitoCandidateRefreshError("candidate packet vacancy cardinality mismatch")

    seen_urls: set[str] = set()
    for index, vacancy in enumerate(vacancies):
        if not isinstance(vacancy, dict):
            raise AvitoCandidateRefreshError(
                f"candidate packet vacancy[{index}] must be an object"
            )
        url = _require_string(vacancy.get("url"), f"vacancy[{index}].url")
        if url in seen_urls:
            raise AvitoCandidateRefreshError(
                f"duplicate exact URL in candidate packet: {url}"
            )
        seen_urls.add(url)
        title = vacancy.get("title")
        if not isinstance(title, str) or not title.strip():
            raise AvitoCandidateRefreshError(
                f"candidate material title missing for exact URL: {url}"
            )
    return len(vacancies)


def build_reconciliation_expectation(
    intent: dict[str, Any],
    pilot_result: dict[str, Any],
) -> dict[str, Any]:
    if pilot_result.get("state") != "COMPLETED_BOUNDED":
        raise AvitoCandidateRefreshError("pilot did not complete bounded")

    value = intent.get("value")
    if not isinstance(value, dict):
        raise AvitoCandidateRefreshError("intent value packet must be an object")
    expected_total = value.get("expected_root_total")
    expected_category_count = value.get("expected_category_count")
    if not isinstance(expected_total, int) or isinstance(expected_total, bool):
        raise AvitoCandidateRefreshError("expected_root_total must be an integer")
    if not isinstance(expected_category_count, int) or isinstance(
        expected_category_count, bool
    ):
        raise AvitoCandidateRefreshError("expected_category_count must be an integer")

    observed_fields = {
        "root_total": expected_total,
        "category_count": expected_category_count,
        "vacancy_count": expected_total,
    }
    for field, expected in observed_fields.items():
        if pilot_result.get(field) != expected:
            raise AvitoCandidateRefreshError(
                f"pilot {field} mismatch: expected={expected} "
                f"observed={pilot_result.get(field)}"
            )

    run_id = _require_string(pilot_result.get("run_id"), "pilot_result.run_id")
    packet_sha = _require_sha256(
        pilot_result.get("candidate_packet_sha256"),
        "pilot_result.candidate_packet_sha256",
    )
    terminal_sha = _require_sha256(
        pilot_result.get("terminal_receipt_sha256"),
        "pilot_result.terminal_receipt_sha256",
    )

    return {
        "schema_version": 1,
        "pilot_run_id": run_id,
        "source_name": "Avito",
        "source_url": "https://career.avito.com/vacancies/",
        "candidate_packet_sha256": packet_sha,
        "terminal_receipt_sha256": terminal_sha,
        "expected_root_total": expected_total,
        "expected_category_count": expected_category_count,
        "expected_vacancy_count": expected_total,
        "network": {
            "allowed_host": "career.avito.com",
            "max_requests": 20,
            "timeout_seconds": 20,
            "max_response_bytes": 2_000_000,
            "allowed_content_type": "text/html",
        },
    }


def refresh_and_reconcile(
    repo_root: Path,
    intent_path: Path,
    runtime_root: Path,
) -> dict[str, Any]:
    intent = load_json(intent_path)
    pilot_result = execute_pilot(repo_root, intent_path, runtime_root)
    packet_path = Path(
        _require_string(
            pilot_result.get("candidate_packet_path"),
            "pilot_result.candidate_packet_path",
        )
    )
    if not packet_path.is_file():
        raise AvitoCandidateRefreshError("fresh candidate packet is missing")
    packet = load_json(packet_path)
    title_count = validate_packet_title_integrity(packet)

    expectation = build_reconciliation_expectation(intent, pilot_result)
    run_dir = packet_path.parent
    expectation_path = run_dir / "candidate_refresh_reconciliation_expectation.json"
    _write_json_exclusive(expectation_path, expectation)

    reconciliation = reconcile(runtime_root, expectation_path)
    if reconciliation.get("state") != "RECONCILED_EXACT":
        raise AvitoCandidateRefreshError("fresh independent reconciliation did not pass")
    if reconciliation.get("missing_count") != 0 or reconciliation.get("extra_count") != 0:
        raise AvitoCandidateRefreshError("fresh exact-set reconciliation is not exact")
    if reconciliation.get("external_write_count") != 0:
        raise AvitoCandidateRefreshError("fresh reconciliation external writes must be zero")
    if reconciliation.get("exact_url_count") != title_count:
        raise AvitoCandidateRefreshError(
            "title-integrity count differs from reconciled exact URL count"
        )

    receipt = {
        "schema_version": 1,
        "state": "REFRESH_RECONCILED_EXACT",
        "candidate_status": "UNVALIDATED_FRESH_PACKET_READY",
        "source_id": "corp-avito",
        "pilot_run_id": pilot_result["run_id"],
        "root_total": pilot_result["root_total"],
        "category_count": pilot_result["category_count"],
        "vacancy_count": pilot_result["vacancy_count"],
        "title_integrity_state": "PASS_NON_EMPTY_VISIBLE_TITLE",
        "non_empty_title_count": title_count,
        "candidate_packet_sha256": pilot_result["candidate_packet_sha256"],
        "terminal_receipt_sha256": pilot_result["terminal_receipt_sha256"],
        "reconciliation_id": reconciliation["reconciliation_id"],
        "reconciliation_receipt_sha256": reconciliation[
            "reconciliation_receipt_sha256"
        ],
        "missing_count": reconciliation["missing_count"],
        "extra_count": reconciliation["extra_count"],
        "no_downstream_mutation": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
    }
    receipt_path = run_dir / "candidate_refresh_receipt.json"
    _write_json_exclusive(receipt_path, receipt)
    return {
        **receipt,
        "candidate_packet_path": str(packet_path),
        "reconciliation_receipt_path": reconciliation[
            "reconciliation_receipt_path"
        ],
        "candidate_refresh_receipt_path": str(receipt_path),
        "candidate_refresh_receipt_sha256": _sha256(receipt_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--intent", required=True, type=Path)
    parser.add_argument("--runtime-root", required=True, type=Path)
    args = parser.parse_args()

    try:
        result = refresh_and_reconcile(
            args.repo_root.resolve(),
            args.intent.resolve(),
            args.runtime_root.resolve(),
        )
    except (
        AvitoCandidateRefreshError,
        AvitoPilotError,
        AvitoReconciliationError,
        OSError,
    ) as exc:
        print(json.dumps({"state": "FAILED_SAFE", "error": str(exc)}, ensure_ascii=False))
        return 2

    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
