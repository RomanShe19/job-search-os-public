from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable

from hh_retrieval.operator_models import CandidateBatchItem, EpochManifest, OperationMode
from hh_retrieval.operator_state import (
    CANDIDATE_BATCH_SCHEMA_VERSION,
    OPERATOR_STATE_SCHEMA_VERSION,
    create_epoch,
    create_operation,
    validate_runtime_root,
    write_active,
    write_candidate_batch,
    write_epoch_manifest,
    write_operation,
)

CONTRACT_REF = "sha256:" + "a" * 64
NOW = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)


def normalized_candidate(
    vacancy_id: str,
    *,
    title: str = "IT Project Manager",
    company: str = "Example",
    published_at: str | None = "2026-09-02T10:00:00+00:00",
    updated_at: str | None = None,
    retrieved_at: str = "2026-09-02T12:00:00+00:00",
    area: str = "Москва",
    work_format: str | None = "REMOTE",
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "integration_revision": "phase14-sourcing-handoff-v1",
        "source": "HH",
        "source_class": "HH",
        "vacancy_id": vacancy_id,
        "company_name": company,
        "title": title,
        "exact_url": f"https://hh.ru/vacancy/{vacancy_id}",
        "retrieved_at": retrieved_at,
        "verified_at": None,
        "live_status": "UNVERIFIED",
        "area": area,
        "work_format": work_format,
        "salary": None,
        "published_at": published_at,
        "updated_at": updated_at,
        "full_jd": None,
        "full_jd_source_kind": None,
        "source_run_id": "hh-inc-20260902T120000-test",
        "retrieval_lineage": [],
        "completeness_context": "MVP_BOUNDED_RETRIEVAL_ACCEPTED_WITH_KNOWN_LIMITATION",
        "geography_eligibility": "PENDING",
        "work_from_russia": "PENDING",
        "scope_eligibility": "PENDING",
        "eligibility": "PENDING",
        "fit": "PENDING",
        "duplicate_check": "PENDING_PIPELINE_HISTORY",
        "cv_adaptation": "PENDING",
        "handoff_state": "NORMALIZED",
    }


def establish_operator_batch(
    root_path: Path,
    candidates: Iterable[dict[str, object]],
) -> tuple[Path, str, str]:
    root = validate_runtime_root(root_path)
    epoch_id = "epoch-20260902-test"
    run_id = "hh-inc-20260902T120000-test"
    operation_id = f"op-{run_id}"
    create_epoch(root, epoch_id)
    manifest = EpochManifest(
        schema_version=OPERATOR_STATE_SCHEMA_VERSION,
        epoch_id=epoch_id,
        state="TRUSTED",
        operational_contract_ref=CONTRACT_REF,
        created_at="2026-09-02T10:00:00+00:00",
        activated_at="2026-09-02T10:01:00+00:00",
        baseline_run_id="hh-base-20260902-test",
        baseline_output_digest="sha256:" + "b" * 64,
    )
    write_epoch_manifest(root, manifest)
    write_active(root, epoch_id=epoch_id, operational_contract_ref=CONTRACT_REF)
    create_operation(root, operation_id)
    items = tuple(
        CandidateBatchItem(
            operator_batch_schema_version=CANDIDATE_BATCH_SCHEMA_VERSION,
            operation_id=operation_id,
            retrieval_run_id=run_id,
            operational_contract_ref=CONTRACT_REF,
            disposition="NEW",
            current_fingerprint="sha256:" + f"{index + 1:064x}"[-64:],
            previous_fingerprint=None,
            candidate=candidate,
        )
        for index, candidate in enumerate(candidates)
    )
    batch_ref, digest = write_candidate_batch(root, operation_id, items)
    ready = len(items)
    write_operation(
        root,
        operation_id,
        {
            "mode": OperationMode.ROUTINE.value,
            "epoch_id": epoch_id,
            "retrieval_run_id": run_id,
            "operational_contract_ref": CONTRACT_REF,
            "state": "COMPLETE",
            "started_at": "2026-09-02T11:59:00+00:00",
            "completed_at": "2026-09-02T12:01:00+00:00",
            "counts": {"new": ready, "changed": 0, "unchanged": 0, "ready": ready},
            "candidate_batch_ref": batch_ref,
            "output_digest": digest,
            "phase18_output_digest": "sha256:" + "c" * 64,
        },
    )
    return root, operation_id, digest or ""


def establish_zero_delta_operator(root_path: Path) -> tuple[Path, str]:
    root = validate_runtime_root(root_path)
    epoch_id = "epoch-20260902-test"
    run_id = "hh-inc-20260902T120000-test"
    operation_id = f"op-{run_id}"
    create_epoch(root, epoch_id)
    manifest = EpochManifest(
        schema_version=OPERATOR_STATE_SCHEMA_VERSION,
        epoch_id=epoch_id,
        state="TRUSTED",
        operational_contract_ref=CONTRACT_REF,
        created_at="2026-09-02T10:00:00+00:00",
        activated_at="2026-09-02T10:01:00+00:00",
        baseline_run_id="hh-base-20260902-test",
        baseline_output_digest="sha256:" + "b" * 64,
    )
    write_epoch_manifest(root, manifest)
    write_active(root, epoch_id=epoch_id, operational_contract_ref=CONTRACT_REF)
    create_operation(root, operation_id)
    write_operation(
        root,
        operation_id,
        {
            "mode": OperationMode.ROUTINE.value,
            "epoch_id": epoch_id,
            "retrieval_run_id": run_id,
            "operational_contract_ref": CONTRACT_REF,
            "state": "COMPLETE",
            "started_at": "2026-09-02T11:59:00+00:00",
            "completed_at": "2026-09-02T12:01:00+00:00",
            "counts": {"new": 0, "changed": 0, "unchanged": 4, "ready": 0},
            "candidate_batch_ref": None,
            "output_digest": None,
            "phase18_output_digest": "sha256:" + "c" * 64,
        },
    )
    return root, operation_id


def write_pipeline_jsonl(path: Path, rows: Iterable[dict[str, object]], *, now: datetime = NOW) -> Path:
    text = "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for row in rows
    )
    path.write_text(text, encoding="utf-8")
    timestamp = now.timestamp()
    os.utime(path, (timestamp, timestamp))
    return path


def write_profile(path: Path) -> Path:
    path.write_text(
        "Synthetic profile for tests: IT project delivery, integrations, UAT and go-live.",
        encoding="utf-8",
    )
    return path


def write_config(
    path: Path,
    *,
    pipeline_snapshot: Path,
    profile_context: Path,
    jit_limit: int = 20,
) -> Path:
    payload = {
        "schema_version": 1,
        "pipeline_snapshot": str(pipeline_snapshot),
        "profile_context": str(profile_context),
        "semantic_adapter": ["python", "unused-test-adapter.py"],
        "jit_limit": jit_limit,
        "pipeline_snapshot_max_age_hours": 24,
        "semantic_timeout_seconds": 30,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path
