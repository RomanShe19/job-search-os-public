from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jobsync_quality.avito_generation_production_retrieval import (
    _classify_observation,
    _record_id,
    _self_digest,
    _validate_current_heads,
    _write_exact,
)
from jobsync_quality.avito_generation_sweep_start_apply import source_authority_lock
from jobsync_quality.avito_generation_sweep_start_readiness import validate_route_plan
from jobsync_quality.avito_pilot import _fetch, parse_category_vacancies, parse_root
from jobsync_quality.avito_reconcile import (
    _fetch_html,
    parse_category_independent,
    parse_root_independent,
)
from jobsync_quality.avito_target_accept_readiness import (
    _iso,
    _load_json,
    _parse_timestamp,
    _relative_runtime_ref,
)
from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256

_SOURCE = "corp-avito"
_LINEAGE = "avito-public-career-catalog"
_GENERATION = 1
_TARGET_EVENT_ID = "target-accept-g1-a0700a54160d656e"
_TARGET_EVENT_DIGEST = (
    "b279097ef491b513faa9f20c616f586c0f25144e1e947705492d52067f1395a1"
)
_BASELINE_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/baseline_updates/candidates/"
    "baseline-update-g1-f9a29e8871492f15.baseline.json"
)
_BASELINE_DIGEST = (
    "2e3c998a15a8debc4b1ebb2c6da5edcc67fa0e8acf2baeb37ac784461657cc93"
)
_TTL_SECONDS = 86_400
_MAX_SUCCESSFUL_SWEEPS = 1


class AvitoGenerationRevalidationError(RuntimeError):
    """Raised when current generation revalidation cannot complete safely."""


def _repo_path(repo_root: Path, ref: str) -> Path:
    path = (repo_root / ref).resolve()
    if not path.is_relative_to(repo_root.resolve()):
        raise AvitoGenerationRevalidationError("runtime ref escapes repo root")
    return path


def _generation_root(br_root: Path) -> Path:
    return br_root / "accepted_generations" / _SOURCE / _LINEAGE / str(_GENERATION)


def _events_dir(br_root: Path) -> Path:
    return _generation_root(br_root) / "revalidations" / "events"


def _starts_dir(br_root: Path) -> Path:
    return _generation_root(br_root) / "revalidations" / "starts"


def _attempts_dir(br_root: Path) -> Path:
    return _generation_root(br_root) / "revalidations" / "attempts"


def _fingerprint(kind: str, url: str) -> str:
    return hashlib.sha256(f"{kind}|{url}".encode()).hexdigest()[:24]


def _revalidation_id(sequence: int) -> str:
    semantic_key = (
        f"{_SOURCE}|{_LINEAGE}|{_GENERATION}|{_TARGET_EVENT_ID}|"
        f"generation-revalidation-{sequence}"
    )
    suffix = hashlib.sha256(semantic_key.encode()).hexdigest()[:16]
    return f"revalidation-g1-{suffix}"


def _load_events(br_root: Path) -> list[dict[str, Any]]:
    directory = _events_dir(br_root)
    if not directory.exists():
        return []
    if not directory.is_dir():
        raise AvitoGenerationRevalidationError(
            "revalidation event namespace is invalid"
        )
    events: list[dict[str, Any]] = []
    for path in directory.glob("*.json"):
        event = _load_json(path)
        _self_digest(event)
        source_ok = event.get("source_id") == _SOURCE
        lineage_ok = event.get("coverage_target_lineage_id") == _LINEAGE
        if not source_ok or not lineage_ok:
            raise AvitoGenerationRevalidationError(
                "foreign event in Avito revalidation stream"
            )
        if event.get("target_authority_generation") != _GENERATION:
            raise AvitoGenerationRevalidationError(
                "revalidation generation drifted"
            )
        events.append(event)
    events.sort(key=lambda item: item.get("revalidation_sequence", -1))
    for index, event in enumerate(events, start=1):
        if event.get("revalidation_sequence") != index:
            raise AvitoGenerationRevalidationError(
                "revalidation sequence is not contiguous"
            )
        if event.get("revalidation_id") != _revalidation_id(index):
            raise AvitoGenerationRevalidationError(
                "revalidation deterministic ID drifted"
            )
    return events


def _fresh_pass(
    events: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any] | None:
    if not events:
        return None
    latest = events[-1]
    if latest.get("status") != "PASS":
        return None
    expiry = _parse_timestamp(
        latest.get("expires_at"),
        "revalidation.expires_at",
    )
    if now.astimezone(UTC) >= expiry:
        return None
    return latest


def _route_paths(
    br_root: Path,
    revalidation_id: str,
    kind: str,
    url: str,
) -> tuple[Path, Path]:
    root = _attempts_dir(br_root) / revalidation_id / kind
    root /= _fingerprint(kind, url)
    return root / "start.json", root / "terminal.json"


def _route_start(
    revalidation_id: str,
    sequence: int,
    kind: str,
    url: str,
    ordinal: int,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "schema_version": 1,
        "status": "STARTED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "revalidation_id": revalidation_id,
        "revalidation_sequence": sequence,
        "route_kind": kind,
        "route_ordinal": ordinal,
        "route_url": url,
        "route_fingerprint": _fingerprint(kind, url),
        "attempt_ordinal": 1,
        "retry_ordinal": 0,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_cutover_head_event_id_or_NONE": None,
        "started_at": _iso(datetime.now(UTC)),
        "network_request_count": 0,
        "external_write_count": 0,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def _validate_stored_route(
    start: dict[str, Any],
    terminal: dict[str, Any],
    revalidation_id: str,
    sequence: int,
    kind: str,
    url: str,
    ordinal: int,
) -> None:
    _self_digest(start)
    _self_digest(terminal)
    expected = {
        "revalidation_id": revalidation_id,
        "revalidation_sequence": sequence,
        "route_kind": kind,
        "route_ordinal": ordinal,
        "route_url": url,
        "route_fingerprint": _fingerprint(kind, url),
    }
    for field, value in expected.items():
        if start.get(field) != value or terminal.get(field) != value:
            raise AvitoGenerationRevalidationError(
                f"stored route {field} drifted"
            )
    if start.get("status") != "STARTED":
        raise AvitoGenerationRevalidationError(
            "stored route start status drifted"
        )
    if terminal.get("status") != "PASS":
        raise AvitoGenerationRevalidationError(
            "stored route terminal is not PASS"
        )
    if terminal.get("route_start_digest") != start.get("payload_digest"):
        raise AvitoGenerationRevalidationError(
            "stored route start digest drifted"
        )
    if terminal.get("network_request_count") != 1:
        raise AvitoGenerationRevalidationError(
            "stored route request accounting drifted"
        )


def _failed_terminal(start: dict[str, Any], error: Exception) -> dict[str, Any]:
    terminal: dict[str, Any] = {
        "schema_version": 1,
        "status": "FAILED_SAFE",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "revalidation_id": start["revalidation_id"],
        "revalidation_sequence": start["revalidation_sequence"],
        "route_kind": start["route_kind"],
        "route_ordinal": start["route_ordinal"],
        "route_url": start["route_url"],
        "route_fingerprint": start["route_fingerprint"],
        "route_start_digest": start["payload_digest"],
        "reason": f"{type(error).__name__}: {error}",
        "ended_at": _iso(datetime.now(UTC)),
        "network_request_count": 1,
        "external_write_count": 0,
    }
    terminal["payload_digest"] = jcs_sha256(terminal)
    return terminal


def _parse_primary(
    html: str,
    url: str,
    ordinal: int,
    category_names: dict[str, str],
) -> dict[str, Any]:
    if ordinal == 1:
        total, routes = parse_root(html, url)
        return {
            "root_total_or_NONE": total,
            "observed_category_urls": sorted(routes),
            "records": [],
        }
    slug = urlsplit(url).path.rstrip("/").split("/")[-1]
    parsed = parse_category_vacancies(html, url, slug)
    if not parsed:
        raise AvitoGenerationRevalidationError(
            f"primary category became empty: {url}"
        )
    records = [
        {
            "category": category_names[url],
            "title": item["title"],
            "url": item["url"],
            "vacancy_id": item["vacancy_id"],
        }
        for item in parsed
    ]
    return {
        "root_total_or_NONE": None,
        "observed_category_urls": [],
        "records": records,
    }


def _parse_independent(html: str, url: str, ordinal: int) -> dict[str, Any]:
    if ordinal == 1:
        total, routes = parse_root_independent(html, url)
        return {
            "root_total_or_NONE": total,
            "observed_category_urls": sorted(routes),
            "exact_urls": [],
        }
    slug = urlsplit(url).path.rstrip("/").split("/")[-1]
    observed = parse_category_independent(html, url, slug)
    if not observed:
        raise AvitoGenerationRevalidationError(
            f"independent category became empty: {url}"
        )
    return {
        "root_total_or_NONE": None,
        "observed_category_urls": [],
        "exact_urls": sorted(observed),
    }


def _run_route(
    br_root: Path,
    revalidation_id: str,
    sequence: int,
    kind: str,
    network: dict[str, Any],
    url: str,
    ordinal: int,
    category_names: dict[str, str],
) -> dict[str, Any]:
    start_path, terminal_path = _route_paths(
        br_root,
        revalidation_id,
        kind,
        url,
    )
    if terminal_path.is_file():
        if not start_path.is_file():
            raise AvitoGenerationRevalidationError(
                f"{kind} terminal exists without start"
            )
        start = _load_json(start_path)
        terminal = _load_json(terminal_path)
        _validate_stored_route(
            start,
            terminal,
            revalidation_id,
            sequence,
            kind,
            url,
            ordinal,
        )
        return terminal
    if start_path.exists():
        raise AvitoGenerationRevalidationError(
            f"unresolved {kind} route start blocks replay"
        )

    start = _route_start(
        revalidation_id,
        sequence,
        kind,
        url,
        ordinal,
    )
    with source_authority_lock(br_root):
        _validate_current_heads(br_root)
        _write_exact(start_path, start)

    try:
        metadata: dict[str, Any] = {}
        if kind == "primary":
            observation, html = _fetch(url, network)
            _classify_observation(observation, network)
            if html is None:
                raise AvitoGenerationRevalidationError(
                    "primary response did not decode"
                )
            data = _parse_primary(html, url, ordinal, category_names)
            metadata = {
                "http_status": 200,
                "response_bytes": observation["response_bytes"],
                "response_sha256": observation["response_sha256"],
            }
        elif kind == "independent":
            independent_network = {
                "allowed_host": "career.avito.com",
                "max_requests": 20,
                "timeout_seconds": network["timeout_seconds"],
                "max_response_bytes": network["max_response_bytes"],
                "allowed_content_type": "text/html",
            }
            html = _fetch_html(url, independent_network)
            data = _parse_independent(html, url, ordinal)
        else:
            raise AvitoGenerationRevalidationError(
                f"unsupported revalidation route kind: {kind}"
            )
        terminal: dict[str, Any] = {
            "schema_version": 1,
            "status": "PASS",
            "source_id": _SOURCE,
            "coverage_target_lineage_id": _LINEAGE,
            "target_authority_generation": _GENERATION,
            "revalidation_id": revalidation_id,
            "revalidation_sequence": sequence,
            "route_kind": kind,
            "route_ordinal": ordinal,
            "route_url": url,
            "route_fingerprint": _fingerprint(kind, url),
            "route_start_digest": start["payload_digest"],
            **metadata,
            **data,
            "ended_at": _iso(datetime.now(UTC)),
            "network_request_count": 1,
            "external_write_count": 0,
        }
        terminal["payload_digest"] = jcs_sha256(terminal)
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
        with source_authority_lock(br_root):
            _write_exact(terminal_path, _failed_terminal(start, exc))
        raise AvitoGenerationRevalidationError(
            f"{kind} revalidation route failed safely: {url}: {exc}"
        ) from exc

    with source_authority_lock(br_root):
        _validate_current_heads(br_root)
        _write_exact(terminal_path, terminal)
    return terminal


def _build_current_records(
    root: dict[str, Any],
    categories: list[dict[str, Any]],
    routes: list[str],
) -> list[dict[str, Any]]:
    root_total = root.get("root_total_or_NONE")
    if not isinstance(root_total, int) or root_total <= 0:
        raise AvitoGenerationRevalidationError(
            "current Avito root total is invalid"
        )
    if set(root.get("observed_category_urls", [])) != set(routes[1:]):
        raise AvitoGenerationRevalidationError(
            "current Avito category route set drifted"
        )
    records: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    seen_ids: set[str] = set()
    for terminal in categories:
        for raw in terminal["records"]:
            if raw["url"] in seen_urls or raw["vacancy_id"] in seen_ids:
                raise AvitoGenerationRevalidationError(
                    "cross-route Avito identity collision"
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
            records.append(
                {
                    **projection,
                    "material_projection_digest": jcs_sha256(projection),
                }
            )
    if len(records) != root_total:
        raise AvitoGenerationRevalidationError(
            f"current union count mismatch root={root_total} union={len(records)}"
        )
    return sorted(records, key=lambda item: item["exact_url"])


def _reconcile_independent(
    primary_records: list[dict[str, Any]],
    primary_root: dict[str, Any],
    independent_root: dict[str, Any],
    independent_categories: list[dict[str, Any]],
    routes: list[str],
) -> None:
    if independent_root.get("root_total_or_NONE") != primary_root.get(
        "root_total_or_NONE"
    ):
        raise AvitoGenerationRevalidationError(
            "independent Avito root total drifted"
        )
    if set(independent_root.get("observed_category_urls", [])) != set(
        routes[1:]
    ):
        raise AvitoGenerationRevalidationError(
            "independent Avito route set drifted"
        )
    primary_urls = {item["exact_url"] for item in primary_records}
    independent_urls: set[str] = set()
    for terminal in independent_categories:
        observed = set(terminal.get("exact_urls", []))
        if independent_urls & observed:
            raise AvitoGenerationRevalidationError(
                "independent cross-route duplicate identities"
            )
        independent_urls.update(observed)
    if primary_urls != independent_urls:
        raise AvitoGenerationRevalidationError(
            "independent Avito exact-set mismatch"
        )


def _baseline_accounting(
    baseline: dict[str, Any],
    records: list[dict[str, Any]],
) -> dict[str, int]:
    _self_digest(baseline)
    if baseline.get("payload_digest") != _BASELINE_DIGEST:
        raise AvitoGenerationRevalidationError(
            "authoritative Avito baseline digest drifted"
        )
    entries = baseline.get("entries")
    if not isinstance(entries, list):
        raise AvitoGenerationRevalidationError(
            "authoritative Avito baseline entries missing"
        )
    previous = {
        item["stable_identity"]: item
        for item in entries
        if isinstance(item, dict)
        and isinstance(item.get("stable_identity"), str)
    }
    if len(previous) != baseline.get("stable_identity_count"):
        raise AvitoGenerationRevalidationError(
            "authoritative Avito baseline cardinality drifted"
        )
    current = {item["record_id"]: item for item in records}
    if len(current) != len(records):
        raise AvitoGenerationRevalidationError(
            "current Avito stable identities are not unique"
        )
    new = len(set(current) - set(previous))
    not_observed = len(set(previous) - set(current))
    changed = 0
    unchanged = 0
    for identity in set(previous) & set(current):
        previous_digest = previous[identity].get("material_projection_digest")
        current_digest = current[identity]["material_projection_digest"]
        if previous_digest == current_digest:
            unchanged += 1
        else:
            changed += 1
    return {
        "new": new,
        "changed": changed,
        "unchanged": unchanged,
        "not_observed": not_observed,
        "previous_baseline_stable": len(previous),
    }


def _start_event(
    revalidation_id: str,
    sequence: int,
    routes: list[str],
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "schema_version": 1,
        "status": "STARTED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "revalidation_id": revalidation_id,
        "revalidation_sequence": sequence,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_cutover_head_event_id_or_NONE": None,
        "authoritative_baseline_ref": _BASELINE_REF,
        "authoritative_baseline_digest": _BASELINE_DIGEST,
        "required_routes": routes,
        "primary_request_ceiling": len(routes),
        "independent_request_ceiling": len(routes),
        "started_at": _iso(datetime.now(UTC)),
        "network_request_count": 0,
        "external_write_count": 0,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def _failed_event(
    revalidation_id: str,
    sequence: int,
    events: list[dict[str, Any]],
    error: Exception,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "schema_version": 1,
        "state": "FAILED_SAFE",
        "status": "FAIL",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "revalidation_id": revalidation_id,
        "revalidation_sequence": sequence,
        "previous_revalidation_id_or_NONE": (
            events[-1]["revalidation_id"] if events else None
        ),
        "target_accept_event_id": _TARGET_EVENT_ID,
        "reason": f"{type(error).__name__}: {error}",
        "failed_at": _iso(datetime.now(UTC)),
        "effective_trust_status": "STALE_REVALIDATION",
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def evaluate_and_apply(
    repo_root: Path,
    br_root: Path,
    readiness_anchor_path: Path,
    basis_path: Path,
    refresh_intent_path: Path,
    run_network: bool,
) -> dict[str, Any]:
    if not run_network:
        raise AvitoGenerationRevalidationError(
            "EXPLICIT_AVITO_REVALIDATION_NETWORK_RUN_REQUIRED"
        )
    events = _load_events(br_root)
    current = _fresh_pass(events, datetime.now(UTC))
    if current is not None:
        return {
            **current,
            "state": "PASS_AVITO_GENERATION_REVALIDATION",
            "effective_trust_status": "TRUSTED_FOR_COVERAGE",
            "execution_result": "READBACK_NOOP",
            "readback_confirmed": True,
        }

    _validate_current_heads(br_root)
    readiness_anchor = _load_json(readiness_anchor_path)
    basis = _load_json(basis_path)
    refresh_intent = _load_json(refresh_intent_path)
    routes = validate_route_plan(basis, refresh_intent, readiness_anchor)
    if len(routes) != 20:
        raise AvitoGenerationRevalidationError(
            "accepted Avito route cardinality drifted"
        )
    network = {
        "method": "GET",
        "allowed_hosts": readiness_anchor["allowed_hosts"],
        "max_requests": readiness_anchor["max_requests"],
        "max_traversal_steps": readiness_anchor["max_traversal_steps"],
        "timeout_seconds": readiness_anchor["timeout_seconds"],
        "max_retries": 0,
        "max_redirects": 0,
        "max_response_bytes": readiness_anchor["max_response_bytes"],
        "allowed_content_types": readiness_anchor["allowed_content_types"],
    }
    baseline_path = _repo_path(repo_root, _BASELINE_REF)
    if not baseline_path.is_file():
        raise AvitoGenerationRevalidationError(
            "authoritative Avito baseline is missing"
        )
    baseline = _load_json(baseline_path)

    sequence = len(events) + 1
    revalidation_id = _revalidation_id(sequence)
    start_path = _starts_dir(br_root) / f"{revalidation_id}.json"
    event_path = _events_dir(br_root) / f"{revalidation_id}.json"
    if start_path.exists() or event_path.exists():
        raise AvitoGenerationRevalidationError(
            "unresolved Avito revalidation state blocks replay"
        )
    start = _start_event(revalidation_id, sequence, routes)
    with source_authority_lock(br_root):
        _validate_current_heads(br_root)
        _write_exact(start_path, start)

    category_names = {
        item["url"]: item["name"]
        for item in refresh_intent["categories"]
    }
    try:
        primary = [
            _run_route(
                br_root,
                revalidation_id,
                sequence,
                "primary",
                network,
                url,
                ordinal,
                category_names,
            )
            for ordinal, url in enumerate(routes, start=1)
        ]
        independent = [
            _run_route(
                br_root,
                revalidation_id,
                sequence,
                "independent",
                network,
                url,
                ordinal,
                category_names,
            )
            for ordinal, url in enumerate(routes, start=1)
        ]
        records = _build_current_records(primary[0], primary[1:], routes)
        _reconcile_independent(
            records,
            primary[0],
            independent[0],
            independent[1:],
            routes,
        )
        accounting = _baseline_accounting(baseline, records)
        completed = datetime.now(UTC)
        event: dict[str, Any] = {
            "schema_version": 1,
            "state": "PASS_AVITO_GENERATION_REVALIDATION",
            "status": "PASS",
            "source_id": _SOURCE,
            "coverage_target_lineage_id": _LINEAGE,
            "target_authority_generation": _GENERATION,
            "revalidation_id": revalidation_id,
            "revalidation_sequence": sequence,
            "previous_revalidation_id_or_NONE": (
                events[-1]["revalidation_id"] if events else None
            ),
            "target_accept_event_id": _TARGET_EVENT_ID,
            "target_accept_event_digest": _TARGET_EVENT_DIGEST,
            "lineage_mutation_fence_epoch": 0,
            "authoritative_baseline_ref": _BASELINE_REF,
            "authoritative_baseline_digest": _BASELINE_DIGEST,
            "full_target_status": "PASS_FULL_TARGET_RECONCILED",
            "independence_basis": (
                "primary http.client+HTMLParser enumeration vs separate "
                "urllib+regex enumeration"
            ),
            "required_route_count": len(routes),
            "primary_request_count": len(primary),
            "independent_request_count": len(independent),
            "observation_count": len(records),
            **accounting,
            "revalidated_at": _iso(completed),
            "expires_at": _iso(
                completed + timedelta(seconds=_TTL_SECONDS)
            ),
            "max_successful_production_sweeps_after_revalidation": (
                _MAX_SUCCESSFUL_SWEEPS
            ),
            "successful_production_sweeps_after_revalidation": 0,
            "effective_trust_status": "TRUSTED_FOR_COVERAGE",
            "source_sweep_log_mutation_count": 0,
            "pipeline_mutation_count": 0,
            "application_log_mutation_count": 0,
            "employer_site_write_count": 0,
            "external_write_count": 0,
        }
        event["payload_digest"] = jcs_sha256(event)
        with source_authority_lock(br_root):
            _validate_current_heads(br_root)
            _write_exact(event_path, event)
            observed = _load_json(event_path)
            if canonical_jcs_bytes(observed) != canonical_jcs_bytes(event):
                raise AvitoGenerationRevalidationError(
                    "Avito generation revalidation exact read-back failed"
                )
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
        if not event_path.exists():
            failed = _failed_event(
                revalidation_id,
                sequence,
                events,
                exc,
            )
            with source_authority_lock(br_root):
                _write_exact(event_path, failed)
        raise AvitoGenerationRevalidationError(
            f"Avito generation revalidation failed safely: {exc}"
        ) from exc

    return {
        **event,
        "execution_result": "APPLIED",
        "revalidation_event_ref": _relative_runtime_ref(
            repo_root,
            event_path,
        ),
        "readback_confirmed": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    parser.add_argument("--readiness-anchor", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--refresh-intent", required=True, type=Path)
    parser.add_argument("--run-network", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate_and_apply(
            args.repo_root.resolve(),
            args.br_runtime_root.resolve(),
            args.readiness_anchor.resolve(),
            args.basis.resolve(),
            args.refresh_intent.resolve(),
            args.run_network,
        )
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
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
