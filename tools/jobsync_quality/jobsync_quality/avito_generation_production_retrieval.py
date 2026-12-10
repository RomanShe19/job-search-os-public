from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jobsync_quality.avito_generation_sweep_start_apply import (
    source_authority_lock,
    validate_started_event,
)
from jobsync_quality.avito_generation_sweep_start_apply import (
    validate_apply_anchor as validate_start_apply_anchor,
)
from jobsync_quality.avito_generation_sweep_start_readiness import (
    validate_readiness_anchor,
    validate_route_plan,
)
from jobsync_quality.avito_pilot import _fetch, parse_category_vacancies, parse_root
from jobsync_quality.avito_reconcile import (
    _fetch_html,
    parse_category_independent,
    parse_root_independent,
)
from jobsync_quality.avito_target_accept_readiness import (
    _git_blob_sha,
    _iso,
    _load_json,
    _parse_timestamp,
    _relative_runtime_ref,
)
from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256

_SOURCE = "corp-avito"
_LINEAGE = "avito-public-career-catalog"
_CANDIDATE = "cv-avito-public-career-catalog-20260918-v3"
_GENERATION = 1
_TARGET_EVENT_ID = "target-accept-g1-a0700a54160d656e"
_TARGET_EVENT_DIGEST = "b279097ef491b513faa9f20c616f586c0f25144e1e947705492d52067f1395a1"
_COMPOSITE_ID = "composite-sweep-g1-468543a3e4c53e94"
_COMPOSITE_START_DIGEST = "d778c431d5ff5d5dd050ef01e3e934101eac230968be1187c6868ed883c45339"
_COMPOSITE_RECEIPT_DIGEST = "4c5640f98d7c0c1657891075f7c5052836db7b59de9e425feede72e407470fac"
_BASELINE_DIGEST = "c4fa29808f5815273b833ed6e04f194ad2d8c5243743a4dbdce1df8a2501477d"
_SEED_EXPIRY = "2026-09-19T11:45:08.191549Z"
_ROUTE_LEASE_SECONDS = 120
_COMPOSITE_START_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/composite_sweeps/starts/"
    "composite-sweep-g1-468543a3e4c53e94.json"
)
_COMPOSITE_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "generation1_composite_start_apply_v1/composite_start_apply_receipt.json"
)
_BASELINE_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "handoff_baseline_seed/candidate_baseline.json"
)
_REQUIRED_BINDINGS = {
    "research/process/JOBSYNC_AVITO_V3_GENERATION1_COMPOSITE_START_ACCEPTANCE_2026-09-18.md",
    "research/process/JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md",
    "tools/jobsync_quality/fixtures/avito_v3_generation1_composite_start_apply_anchor_v1.json",
    "tools/jobsync_quality/jobsync_quality/avito_generation_sweep_start_apply.py",
    "tools/jobsync_quality/fixtures/avito_v3_generation1_sweep_start_readiness_anchor_v1.json",
    "tools/jobsync_quality/jobsync_quality/avito_pilot.py",
    "tools/jobsync_quality/jobsync_quality/avito_reconcile.py",
    "tools/jobsync_quality/fixtures/avito_br_candidate_basis_v3.json",
    "tools/jobsync_quality/fixtures/avito_candidate_refresh_intent.json",
}


class AvitoGenerationProductionRetrievalError(RuntimeError):
    """Raised when generation-1 production retrieval must fail closed."""


def _self_digest(value: dict[str, Any]) -> None:
    digest = value.get("payload_digest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise AvitoGenerationProductionRetrievalError("payload_digest must be SHA-256")
    if jcs_sha256({k: v for k, v in value.items() if k != "payload_digest"}) != digest:
        raise AvitoGenerationProductionRetrievalError("payload_digest mismatch")


def _write_exact(path: Path, value: dict[str, Any]) -> None:
    if path.exists():
        if canonical_jcs_bytes(_load_json(path)) != canonical_jcs_bytes(value):
            raise AvitoGenerationProductionRetrievalError(
                f"existing runtime artifact drifted: {path}"
            )
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="strict")).hexdigest()


def _record_id(url: str) -> str:
    return f"corp-avito:url:{_sha(url)}"


def _route_fingerprint(url: str) -> str:
    return _sha(url)


def _route_run_id(url: str) -> str:
    key = f"{_COMPOSITE_ID}|{url}|attempt-1|retry-0"
    return f"route-run-g1-{_sha(key)[:16]}"


def _repo_path(repo_root: Path, ref: str) -> Path:
    path = (repo_root / ref).resolve()
    if not path.is_relative_to(repo_root.resolve()):
        raise AvitoGenerationProductionRetrievalError("runtime ref escapes repo root")
    return path


def validate_anchor(repo_root: Path, anchor: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "retrieval_version": 1,
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "target_authority_generation": 1,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_start_event_ref": _COMPOSITE_START_REF,
        "composite_start_event_digest": _COMPOSITE_START_DIGEST,
        "composite_start_apply_receipt_ref": _COMPOSITE_RECEIPT_REF,
        "composite_start_apply_receipt_payload_digest": _COMPOSITE_RECEIPT_DIGEST,
        "initial_baseline_ref": _BASELINE_REF,
        "initial_baseline_digest": _BASELINE_DIGEST,
        "seed_revalidation_expires_at": _SEED_EXPIRY,
        "lineage_mutation_fence_epoch": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "retrieval_request_ceiling": 20,
        "independent_reconciliation_request_ceiling": 20,
        "route_lease_seconds": _ROUTE_LEASE_SECONDS,
        "max_retries": 0,
        "max_redirects": 0,
        "production_delivery_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
    }
    for field, wanted in expected.items():
        if anchor.get(field) != wanted:
            raise AvitoGenerationProductionRetrievalError(
                f"production retrieval anchor {field} drifted"
            )
    bindings = anchor.get("repo_bindings")
    if not isinstance(bindings, list):
        raise AvitoGenerationProductionRetrievalError("retrieval repo bindings missing")
    seen: set[str] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AvitoGenerationProductionRetrievalError("invalid retrieval repo binding")
        ref = binding.get("ref")
        blob = binding.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise AvitoGenerationProductionRetrievalError("retrieval binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise AvitoGenerationProductionRetrievalError("retrieval binding SHA invalid")
        if ref in seen:
            raise AvitoGenerationProductionRetrievalError(
                f"duplicate retrieval binding: {ref}"
            )
        seen.add(ref)
        if _git_blob_sha(repo_root, ref) != blob:
            raise AvitoGenerationProductionRetrievalError(
                f"repo binding drifted for {ref}"
            )
    if seen != _REQUIRED_BINDINGS:
        raise AvitoGenerationProductionRetrievalError("retrieval repo binding set drifted")


def _validate_start_receipt(receipt: dict[str, Any]) -> None:
    _self_digest(receipt)
    expected = {
        "state": "PASS_GENERATION_COMPOSITE_START_APPLY",
        "composite_start_status": "STARTED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_start_event_digest": _COMPOSITE_START_DIGEST,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "lineage_mutation_fence_epoch": 0,
        "coverage_authority": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "network_request_count": 0,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "readback_confirmed": True,
    }
    for field, wanted in expected.items():
        if receipt.get(field) != wanted:
            raise AvitoGenerationProductionRetrievalError(
                f"composite start receipt {field} drifted"
            )
    if receipt["payload_digest"] != _COMPOSITE_RECEIPT_DIGEST:
        raise AvitoGenerationProductionRetrievalError(
            "composite start receipt digest drifted"
        )


def _assert_empty(path: Path, label: str) -> None:
    if not path.exists():
        return
    if not path.is_dir() or any(path.iterdir()):
        raise AvitoGenerationProductionRetrievalError(f"{label} is not empty")


def _validate_current_heads(br_root: Path) -> None:
    _assert_empty(br_root / "source_global" / _SOURCE / "events", "source-global stream")
    target_dir = br_root / "target_transitions" / _SOURCE / _LINEAGE / "events"
    target_path = target_dir / f"{_TARGET_EVENT_ID}.json"
    if not target_dir.is_dir() or sorted(target_dir.iterdir()) != [target_path]:
        raise AvitoGenerationProductionRetrievalError("target transition head drifted")
    target = _load_json(target_path)
    _self_digest(target)
    if target["payload_digest"] != _TARGET_EVENT_DIGEST:
        raise AvitoGenerationProductionRetrievalError("TARGET_ACCEPT digest drifted")
    if target.get("target_authority_generation") != 1:
        raise AvitoGenerationProductionRetrievalError("generation drifted")
    if target.get("lineage_mutation_fence_epoch_at_accept") != 0:
        raise AvitoGenerationProductionRetrievalError("mutation fence drifted")
    _assert_empty(br_root / "cutovers" / _SOURCE / _LINEAGE / "events", "cutover stream")


def _validate_seed(start_event: dict[str, Any], now: datetime) -> None:
    if start_event.get("seed_revalidation_expires_at") != _SEED_EXPIRY:
        raise AvitoGenerationProductionRetrievalError("seed expiry binding drifted")
    if now.astimezone(UTC) >= _parse_timestamp(_SEED_EXPIRY, "seed_expiry"):
        raise AvitoGenerationProductionRetrievalError(
            "seed revalidation expired before production retrieval"
        )
    if start_event.get("successful_production_sweeps_since_accept") != 0:
        raise AvitoGenerationProductionRetrievalError("seed sweep counter drifted")
    if start_event.get("seed_max_successful_sweeps") != 1:
        raise AvitoGenerationProductionRetrievalError("seed sweep limit drifted")


def _classify_observation(observation: dict[str, Any], network: dict[str, Any]) -> None:
    if observation.get("method") != "GET":
        raise AvitoGenerationProductionRetrievalError("network method drifted")
    if observation.get("status_code") != 200:
        raise AvitoGenerationProductionRetrievalError(
            f"production route HTTP status not allowed: {observation.get('status_code')}"
        )
    if observation.get("redirect_url") is not None:
        raise AvitoGenerationProductionRetrievalError(
            "redirect not allowed during production retrieval"
        )
    content_type = str(observation.get("content_type") or "").split(";", 1)[0].strip()
    if content_type not in network["allowed_content_types"]:
        raise AvitoGenerationProductionRetrievalError(
            f"unexpected production content type: {content_type}"
        )
    if observation.get("response_bytes", 0) > network["max_response_bytes"]:
        raise AvitoGenerationProductionRetrievalError(
            "production response exceeded byte ceiling"
        )
    if observation.get("challenge_detected") is not False:
        raise AvitoGenerationProductionRetrievalError(
            "challenge detected during production retrieval"
        )
    if observation.get("parser_integrity") is not True:
        raise AvitoGenerationProductionRetrievalError(
            "production response parser integrity failed"
        )


def _route_start(url: str, ordinal: int, start_event: dict[str, Any]) -> dict[str, Any]:
    started = datetime.now(UTC)
    event = {
        "schema_version": 1,
        "route_run_schema_ref": "jobsync-route-run-start-v1",
        "status": "STARTED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_start_event_digest": _COMPOSITE_START_DIGEST,
        "route_run_id": _route_run_id(url),
        "route_sequence": 1,
        "previous_route_run_id_or_NONE": None,
        "route_ordinal": ordinal,
        "route_url": url,
        "route_fingerprint": _route_fingerprint(url),
        "attempt_ordinal": 1,
        "retry_ordinal": 0,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_source_global_head_event_id_or_NONE": None,
        "network": start_event["network"],
        "started_at": _iso(started),
        "lease_expires_at": _iso(started + timedelta(seconds=_ROUTE_LEASE_SECONDS)),
        "network_request_count": 0,
        "external_write_count": 0,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def _route_paths(generation_root: Path, url: str) -> tuple[Path, Path]:
    stream = generation_root / "route_runs" / _route_fingerprint(url)
    run_id = _route_run_id(url)
    return stream / "starts" / f"{run_id}.json", stream / "terminals" / f"{run_id}.json"


def _validate_route_start(event: dict[str, Any], url: str, ordinal: int) -> None:
    _self_digest(event)
    expected = {
        "status": "STARTED",
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_start_event_digest": _COMPOSITE_START_DIGEST,
        "route_run_id": _route_run_id(url),
        "route_ordinal": ordinal,
        "route_url": url,
        "route_fingerprint": _route_fingerprint(url),
        "attempt_ordinal": 1,
        "retry_ordinal": 0,
        "network_request_count": 0,
        "external_write_count": 0,
    }
    for field, wanted in expected.items():
        if event.get(field) != wanted:
            raise AvitoGenerationProductionRetrievalError(f"route start {field} drifted")
    _parse_timestamp(event.get("lease_expires_at"), "route_start.lease_expires_at")


def _route_terminal(
    start: dict[str, Any],
    observation: dict[str, Any],
    *,
    root_total: int | None = None,
    category_urls: list[str] | None = None,
    records: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    event = {
        "schema_version": 1,
        "route_run_schema_ref": "jobsync-route-run-terminal-v1",
        "status": "COMPLETE",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "route_run_id": start["route_run_id"],
        "route_start_payload_digest": start["payload_digest"],
        "route_ordinal": start["route_ordinal"],
        "route_url": start["route_url"],
        "route_fingerprint": start["route_fingerprint"],
        "attempt_ordinal": 1,
        "retry_ordinal": 0,
        "http_status": 200,
        "content_type": observation["content_type"],
        "response_bytes": observation["response_bytes"],
        "response_sha256": observation["response_sha256"],
        "challenge_detected": False,
        "parser_integrity": True,
        "root_total_or_NONE": root_total,
        "observed_category_urls": category_urls or [],
        "records": records or [],
        "ended_at": _iso(datetime.now(UTC)),
        "network_request_count": 1,
        "external_write_count": 0,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def _validate_route_terminal(event: dict[str, Any], start: dict[str, Any]) -> None:
    _self_digest(event)
    if event.get("status") != "COMPLETE":
        raise AvitoGenerationProductionRetrievalError(
            f"route terminal is not COMPLETE: {event.get('status')}"
        )
    for field in ("route_run_id", "route_ordinal", "route_url", "route_fingerprint"):
        if event.get(field) != start.get(field):
            raise AvitoGenerationProductionRetrievalError(
                f"route terminal {field} drifted"
            )
    if event.get("route_start_payload_digest") != start["payload_digest"]:
        raise AvitoGenerationProductionRetrievalError(
            "route terminal start digest drifted"
        )
    if event.get("network_request_count") != 1:
        raise AvitoGenerationProductionRetrievalError(
            "route terminal request accounting drifted"
        )


def _failed_route(start: dict[str, Any], error: Exception) -> dict[str, Any]:
    event = {
        "schema_version": 1,
        "route_run_schema_ref": "jobsync-route-run-terminal-v1",
        "status": "FAILED_SAFE",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "route_run_id": start["route_run_id"],
        "route_start_payload_digest": start["payload_digest"],
        "route_ordinal": start["route_ordinal"],
        "route_url": start["route_url"],
        "route_fingerprint": start["route_fingerprint"],
        "attempt_ordinal": 1,
        "retry_ordinal": 0,
        "reason": f"{type(error).__name__}: {error}",
        "ended_at": _iso(datetime.now(UTC)),
        "network_request_count": 1,
        "external_write_count": 0,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def _fetch_route(
    br_root: Path,
    generation_root: Path,
    start_event: dict[str, Any],
    url: str,
    ordinal: int,
    category_names: dict[str, str],
) -> dict[str, Any]:
    start_path, terminal_path = _route_paths(generation_root, url)
    if terminal_path.is_file():
        if not start_path.is_file():
            raise AvitoGenerationProductionRetrievalError(
                "route terminal exists without start"
            )
        start = _load_json(start_path)
        terminal = _load_json(terminal_path)
        _validate_route_start(start, url, ordinal)
        _validate_route_terminal(terminal, start)
        return terminal
    if start_path.is_file():
        start = _load_json(start_path)
        _validate_route_start(start, url, ordinal)
        expiry = _parse_timestamp(start["lease_expires_at"], "route_start.lease_expires_at")
        state = "ORPHANED" if datetime.now(UTC) >= expiry else "INFLIGHT"
        raise AvitoGenerationProductionRetrievalError(
            f"unresolved route start blocks replay: {start['route_run_id']} {state}"
        )

    start = _route_start(url, ordinal, start_event)
    with source_authority_lock(br_root):
        _validate_current_heads(br_root)
        _validate_seed(start_event, datetime.now(UTC))
        _write_exact(start_path, start)

    try:
        observation, html = _fetch(url, start_event["network"])
        _classify_observation(observation, start_event["network"])
        if html is None:
            raise AvitoGenerationProductionRetrievalError(
                "production response did not decode"
            )
        if ordinal == 1:
            root_total, observed = parse_root(html, url)
            terminal = _route_terminal(
                start,
                observation,
                root_total=root_total,
                category_urls=sorted(observed),
            )
        else:
            slug = urlsplit(url).path.rstrip("/").split("/")[-1]
            raw = parse_category_vacancies(html, url, slug)
            if not raw:
                raise AvitoGenerationProductionRetrievalError(
                    f"production category became empty: {url}"
                )
            terminal = _route_terminal(
                start,
                observation,
                records=[
                    {
                        "category": category_names[url],
                        "title": item["title"],
                        "url": item["url"],
                        "vacancy_id": item["vacancy_id"],
                    }
                    for item in raw
                ],
            )
    except Exception as exc:
        with source_authority_lock(br_root):
            _write_exact(terminal_path, _failed_route(start, exc))
        raise AvitoGenerationProductionRetrievalError(
            f"production route failed safely: {url}: {exc}"
        ) from exc

    with source_authority_lock(br_root):
        _validate_current_heads(br_root)
        _validate_seed(start_event, datetime.now(UTC))
        _write_exact(terminal_path, terminal)
    return terminal


def _build_packet(
    start_event: dict[str, Any],
    root: dict[str, Any],
    categories: list[dict[str, Any]],
) -> dict[str, Any]:
    root_total = root.get("root_total_or_NONE")
    if not isinstance(root_total, int) or isinstance(root_total, bool) or root_total <= 0:
        raise AvitoGenerationProductionRetrievalError("production root total invalid")
    declared = set(start_event["required_routes"][1:])
    if declared != set(root.get("observed_category_urls", [])):
        raise AvitoGenerationProductionRetrievalError(
            "production root category route set drifted"
        )
    seen_urls: set[str] = set()
    seen_ids: set[str] = set()
    records: list[dict[str, Any]] = []
    category_rows: list[dict[str, Any]] = []
    for terminal in categories:
        route_records = terminal["records"]
        category_rows.append(
            {
                "url": terminal["route_url"],
                "observed_count": len(route_records),
                "response_sha256": terminal["response_sha256"],
            }
        )
        for raw in route_records:
            if raw["url"] in seen_urls or raw["vacancy_id"] in seen_ids:
                raise AvitoGenerationProductionRetrievalError(
                    f"cross-route duplicate identity: {raw['url']}"
                )
            seen_urls.add(raw["url"])
            seen_ids.add(raw["vacancy_id"])
            projection = {
                "record_id": _record_id(raw["url"]),
                "source_id": _SOURCE,
                "vacancy_id": raw["vacancy_id"],
                "exact_url": raw["url"],
                "visible_title": raw["title"],
                "source_category": raw["category"],
                "identity_state": "STABLE",
                "qualification_state": "UNASSESSED",
            }
            records.append({**projection, "material_projection_digest": jcs_sha256(projection)})
    if len(records) != root_total:
        raise AvitoGenerationProductionRetrievalError(
            f"production union count mismatch root={root_total} union={len(records)}"
        )
    return {
        "schema_version": 1,
        "observation_schema_ref": "avito-enumeration-observation-v1",
        "identity_contract_ref": "avito-exact-url-identity-v1",
        "change_detection_contract_ref": "avito-enumeration-change-v1",
        "material_projection_schema_ref": "avito-enumeration-projection-v1",
        "accounting_contract_ref": "avito-root-category-exact-union-v1",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "root_total": root_total,
        "category_count": len(category_rows),
        "route_unique_total": len(records),
        "composite_unique": len(records),
        "cross_route_duplicate_occurrences": 0,
        "composite_stable": len(records),
        "composite_provisional": 0,
        "composite_unresolved": 0,
        "categories": category_rows,
        "records": sorted(records, key=lambda item: item["exact_url"]),
        "external_write_count": 0,
    }


def _apply_change_accounting(packet: dict[str, Any], baseline: dict[str, Any]) -> None:
    entries = baseline.get("entries")
    if not isinstance(entries, list):
        raise AvitoGenerationProductionRetrievalError("baseline entries invalid")
    previous = {
        item["stable_identity"]: item
        for item in entries
        if isinstance(item, dict) and isinstance(item.get("stable_identity"), str)
    }
    if len(previous) != baseline.get("stable_identity_count"):
        raise AvitoGenerationProductionRetrievalError("baseline cardinality drifted")
    current: set[str] = set()
    new = changed = unchanged = 0
    for record in packet["records"]:
        identity = record["record_id"]
        current.add(identity)
        old = previous.get(identity)
        if old is None:
            record["change_state"] = "NEW"
            new += 1
        elif old.get("material_projection_digest") == record["material_projection_digest"]:
            record["change_state"] = "UNCHANGED"
            unchanged += 1
        else:
            record["change_state"] = "CHANGED"
            changed += 1
    not_observed = len(set(previous) - current)
    if packet["composite_stable"] != new + changed + unchanged:
        raise AvitoGenerationProductionRetrievalError(
            "composite stable accounting equation failed"
        )
    if len(previous) != changed + unchanged + not_observed:
        raise AvitoGenerationProductionRetrievalError(
            "previous baseline accounting equation failed"
        )
    packet.update(
        {
            "new": new,
            "changed": changed,
            "unchanged": unchanged,
            "change_unknown": 0,
            "previous_baseline_stable": len(previous),
            "not_observed": not_observed,
            "disappeared_confirmed": 0,
        }
    )
    packet["payload_digest"] = jcs_sha256(packet)


def _independent_reconcile(packet: dict[str, Any], network: dict[str, Any]) -> dict[str, Any]:
    independent = {
        "allowed_host": "career.avito.com",
        "max_requests": 20,
        "timeout_seconds": network["timeout_seconds"],
        "max_response_bytes": network["max_response_bytes"],
        "allowed_content_type": "text/html",
    }
    root_url = "https://career.avito.com/vacancies/"
    root_html = _fetch_html(root_url, independent)
    request_count = 1
    total, root_routes = parse_root_independent(root_html, root_url)
    declared = {item["url"] for item in packet["categories"]}
    if total != packet["root_total"] or root_routes != declared:
        raise AvitoGenerationProductionRetrievalError(
            "independent root reconciliation drifted"
        )
    by_route = {url: set() for url in declared}
    for record in packet["records"]:
        parts = urlsplit(record["exact_url"]).path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "vacancies":
            raise AvitoGenerationProductionRetrievalError(
                f"record URL lost canonical form: {record['exact_url']}"
            )
        slug = parts[1]
        matches = [
            route
            for route in declared
            if urlsplit(route).path.strip("/").split("/")[-1] == slug
        ]
        if len(matches) != 1:
            raise AvitoGenerationProductionRetrievalError(
                f"record route mapping is ambiguous: {record['exact_url']}"
            )
        by_route[matches[0]].add(record["exact_url"])
    observed_all: set[str] = set()
    rows: list[dict[str, Any]] = []
    for route in sorted(declared):
        html = _fetch_html(route, independent)
        request_count += 1
        if request_count > independent["max_requests"]:
            raise AvitoGenerationProductionRetrievalError(
                "independent reconciliation request ceiling exceeded"
            )
        slug = urlsplit(route).path.rstrip("/").split("/")[-1]
        observed = set(parse_category_independent(html, route, slug))
        if observed != by_route[route]:
            raise AvitoGenerationProductionRetrievalError(
                f"independent exact-set mismatch for {route}"
            )
        if observed_all & observed:
            raise AvitoGenerationProductionRetrievalError(
                "independent cross-route duplicate identities"
            )
        observed_all.update(observed)
        rows.append(
            {
                "url": route,
                "exact_url_count": len(observed),
                "missing_count": 0,
                "extra_count": 0,
            }
        )
    packet_urls = {item["exact_url"] for item in packet["records"]}
    if observed_all != packet_urls:
        raise AvitoGenerationProductionRetrievalError(
            "independent full exact-set reconciliation mismatch"
        )
    receipt = {
        "schema_version": 1,
        "state": "RECONCILED_EXACT",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "observation_packet_digest": packet["payload_digest"],
        "root_total": total,
        "category_count": len(rows),
        "exact_url_count": len(observed_all),
        "missing_count": 0,
        "extra_count": 0,
        "request_count": request_count,
        "external_write_count": 0,
        "categories": rows,
        "ended_at": _iso(datetime.now(UTC)),
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    return receipt


def _terminal_composite(
    packet: dict[str, Any],
    reconciliation: dict[str, Any],
    route_terminals: list[dict[str, Any]],
) -> dict[str, Any]:
    event = {
        "schema_version": 1,
        "composite_terminal_schema_ref": "jobsync-composite-sweep-terminal-v1",
        "status": "COMPLETE_RECONCILED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_start_event_digest": _COMPOSITE_START_DIGEST,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_source_global_head_event_id_or_NONE": None,
        "route_terminal_digests": [item["payload_digest"] for item in route_terminals],
        "route_count": len(route_terminals),
        "retrieval_request_count": len(route_terminals),
        "observation_packet_digest": packet["payload_digest"],
        "reconciliation_receipt_digest": reconciliation["payload_digest"],
        "root_total": packet["root_total"],
        "composite_unique": packet["composite_unique"],
        "composite_stable": packet["composite_stable"],
        "composite_provisional": 0,
        "composite_unresolved": 0,
        "new": packet["new"],
        "changed": packet["changed"],
        "unchanged": packet["unchanged"],
        "change_unknown": 0,
        "previous_baseline_stable": packet["previous_baseline_stable"],
        "not_observed": packet["not_observed"],
        "disappeared_confirmed": 0,
        "successful_production_sweep_count_delta": 1,
        "baseline_update_status": "NOT_APPLIED",
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "ended_at": _iso(datetime.now(UTC)),
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def execute(
    repo_root: Path,
    anchor_path: Path,
    start_apply_anchor_path: Path,
    readiness_anchor_path: Path,
    basis_path: Path,
    refresh_intent_path: Path,
    br_root: Path,
    run_network: bool,
) -> dict[str, Any]:
    if not run_network:
        raise AvitoGenerationProductionRetrievalError("EXPLICIT_NETWORK_RUN_SWITCH_REQUIRED")
    anchor = _load_json(anchor_path)
    start_apply_anchor = _load_json(start_apply_anchor_path)
    readiness_anchor = _load_json(readiness_anchor_path)
    basis = _load_json(basis_path)
    refresh_intent = _load_json(refresh_intent_path)
    validate_anchor(repo_root, anchor)
    validate_start_apply_anchor(repo_root, start_apply_anchor)
    validate_readiness_anchor(repo_root, readiness_anchor)
    routes = validate_route_plan(basis, refresh_intent, readiness_anchor)

    start_path = _repo_path(repo_root, _COMPOSITE_START_REF)
    receipt_path = _repo_path(repo_root, _COMPOSITE_RECEIPT_REF)
    baseline_path = _repo_path(repo_root, _BASELINE_REF)
    if not start_path.is_file() or not receipt_path.is_file() or not baseline_path.is_file():
        raise AvitoGenerationProductionRetrievalError(
            "accepted production-start runtime evidence is missing"
        )
    start_event = _load_json(start_path)
    start_receipt = _load_json(receipt_path)
    validate_started_event(start_apply_anchor, readiness_anchor, start_event, routes)
    if start_event["payload_digest"] != _COMPOSITE_START_DIGEST:
        raise AvitoGenerationProductionRetrievalError("composite start digest drifted")
    _validate_start_receipt(start_receipt)
    with source_authority_lock(br_root):
        _validate_current_heads(br_root)
        _validate_seed(start_event, datetime.now(UTC))

    generation_root = br_root / "accepted_generations" / _SOURCE / _LINEAGE / "1"
    artifact_dir = generation_root / "composite_sweeps" / "artifacts" / _COMPOSITE_ID
    packet_path = artifact_dir / "observation_packet.json"
    recon_path = artifact_dir / "independent_reconciliation_receipt.json"
    terminal_path = generation_root / "composite_sweeps" / "terminals" / f"{_COMPOSITE_ID}.json"
    if terminal_path.is_file():
        terminal = _load_json(terminal_path)
        packet = _load_json(packet_path)
        reconciliation = _load_json(recon_path)
        for artifact in (terminal, packet, reconciliation):
            _self_digest(artifact)
        if terminal.get("status") != "COMPLETE_RECONCILED":
            raise AvitoGenerationProductionRetrievalError(
                "existing composite terminal is not successful"
            )
        if terminal["observation_packet_digest"] != packet["payload_digest"]:
            raise AvitoGenerationProductionRetrievalError("existing packet binding drifted")
        if terminal["reconciliation_receipt_digest"] != reconciliation["payload_digest"]:
            raise AvitoGenerationProductionRetrievalError(
                "existing reconciliation binding drifted"
            )
        return {
            "schema_version": 1,
            "state": "PASS_GENERATION_PRODUCTION_RETRIEVAL",
            "composite_terminal_status": "COMPLETE_RECONCILED",
            "execution_result": "REPLAY_NOOP",
            "composite_sweep_id": _COMPOSITE_ID,
            "target_authority_generation": 1,
            "observation_packet_digest": packet["payload_digest"],
            "reconciliation_receipt_digest": reconciliation["payload_digest"],
            "composite_terminal_digest": terminal["payload_digest"],
            "retrieval_request_count": 0,
            "independent_reconciliation_request_count": 0,
            "production_delivery_mutation_count": 0,
            "consumer_mutation_count": 0,
            "source_sweep_log_mutation_count": 0,
            "external_write_count": 0,
        }

    category_names = {item["url"]: item["name"] for item in refresh_intent["categories"]}
    route_terminals = [
        _fetch_route(br_root, generation_root, start_event, url, ordinal, category_names)
        for ordinal, url in enumerate(routes, start=1)
    ]
    packet = _build_packet(start_event, route_terminals[0], route_terminals[1:])
    baseline = _load_json(baseline_path)
    if jcs_sha256(baseline) != _BASELINE_DIGEST:
        raise AvitoGenerationProductionRetrievalError("baseline digest drifted")
    _apply_change_accounting(packet, baseline)
    _write_exact(packet_path, packet)
    reconciliation = _independent_reconcile(packet, start_event["network"])
    _write_exact(recon_path, reconciliation)
    terminal = _terminal_composite(packet, reconciliation, route_terminals)
    with source_authority_lock(br_root):
        _validate_current_heads(br_root)
        _validate_seed(start_event, datetime.now(UTC))
        _write_exact(terminal_path, terminal)
        if canonical_jcs_bytes(_load_json(terminal_path)) != canonical_jcs_bytes(terminal):
            raise AvitoGenerationProductionRetrievalError(
                "composite terminal exact read-back failed"
            )
    return {
        "schema_version": 1,
        "state": "PASS_GENERATION_PRODUCTION_RETRIEVAL",
        "composite_terminal_status": "COMPLETE_RECONCILED",
        "execution_result": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "root_total": packet["root_total"],
        "composite_unique": packet["composite_unique"],
        "new": packet["new"],
        "changed": packet["changed"],
        "unchanged": packet["unchanged"],
        "not_observed": packet["not_observed"],
        "successful_production_sweeps_since_accept": 1,
        "observation_packet_ref": _relative_runtime_ref(repo_root, packet_path),
        "observation_packet_digest": packet["payload_digest"],
        "reconciliation_receipt_ref": _relative_runtime_ref(repo_root, recon_path),
        "reconciliation_receipt_digest": reconciliation["payload_digest"],
        "composite_terminal_ref": _relative_runtime_ref(repo_root, terminal_path),
        "composite_terminal_digest": terminal["payload_digest"],
        "retrieval_request_count": len(route_terminals),
        "independent_reconciliation_request_count": reconciliation["request_count"],
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--anchor", required=True, type=Path)
    parser.add_argument("--start-apply-anchor", required=True, type=Path)
    parser.add_argument("--readiness-anchor", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--refresh-intent", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    parser.add_argument("--run-network", action="store_true")
    args = parser.parse_args()
    try:
        result = execute(
            args.repo_root.resolve(),
            args.anchor.resolve(),
            args.start_apply_anchor.resolve(),
            args.readiness_anchor.resolve(),
            args.basis.resolve(),
            args.refresh_intent.resolve(),
            args.br_runtime_root.resolve(),
            args.run_network,
        )
    except (RuntimeError, OSError) as exc:
        print(
            json.dumps(
                {"state": "FAILED_SAFE", "error": str(exc)},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())