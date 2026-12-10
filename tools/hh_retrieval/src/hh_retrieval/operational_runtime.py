from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from .bootstrap import parse_session_input
from .vps_extension_launcher import VpsLauncherRefused, vps_chromium_opted_in
from .browser_search_transport import BrowserNativeSearchFetcher
from .contracts import FailureKind, QueryCompletion
from .operator_scope import load_operator_production_scope, materialize_operator_partitions
from .phase5 import RetrievalQueryRunner, SQLiteRetrievalStore
from .phase8 import load_manifest as load_phase8_manifest
from .phase15_secret import unseal_session_secret
from .phase18 import (
    IncrementalPartitionExpectation,
    IncrementalWindow,
    PHASE18_SORTING,
    PHASE18_STRATEGY,
    apply_incremental_window,
)

OPERATIONAL_CONTRACT_SCHEMA_VERSION = 2
CANDIDATE_ORDER_CONTRACT = "numeric-vacancy-id-asc-v1"
TRANSIENT_PARTITION_RESUME_RETRIES = 2
TRANSIENT_PARTITION_RESUME_BASE_DELAY_SECONDS = 4.0


class OperationalRuntimeError(RuntimeError):
    """Raised when the shared user-local retrieval runtime must stop safely."""

    def __init__(self, message: str, *, failure: FailureKind | None = None) -> None:
        super().__init__(message)
        self.failure = failure


@dataclass(frozen=True, slots=True)
class CanonicalPartition:
    query_id: str
    partition_id: str
    base_url: str
    max_page: int

    def as_contract_dict(self) -> dict[str, object]:
        return {
            "query_id": self.query_id,
            "partition_id": self.partition_id,
            "base_url": self.base_url,
            "max_page": self.max_page,
        }


def load_canonical_partitions() -> tuple[CanonicalPartition, ...]:
    root = Path(__file__).resolve().parents[2]
    manifest = load_phase8_manifest(root / "config" / "phase8_scope_v2_remediation.json")
    scope = load_operator_production_scope(
        root / "config" / "operator_production_scope_v1.json",
        phase8_manifest=manifest,
    )
    materialized = materialize_operator_partitions(scope, phase8_manifest=manifest)
    partitions = tuple(
        CanonicalPartition(item.query_id, item.partition_id, item.base_url, item.max_page)
        for item in materialized
    )
    identities = {(item.query_id, item.partition_id) for item in partitions}
    if len(partitions) != 36 or len(identities) != len(partitions):
        raise OperationalRuntimeError("Canonical HH production partition set is invalid.")
    return partitions


def expected_partitions(
    partitions: Sequence[CanonicalPartition],
) -> tuple[IncrementalPartitionExpectation, ...]:
    return tuple(
        IncrementalPartitionExpectation(item.query_id, item.partition_id, item.max_page)
        for item in partitions
    )


def operational_contract_payload(
    partitions: Sequence[CanonicalPartition],
) -> dict[str, object]:
    if not partitions:
        raise OperationalRuntimeError("Operational contract requires canonical partitions.")
    identities = [(item.query_id, item.partition_id) for item in partitions]
    if len(set(identities)) != len(identities):
        raise OperationalRuntimeError("Operational contract contains duplicate partition identities.")
    return {
        "operator_contract_schema_version": OPERATIONAL_CONTRACT_SCHEMA_VERSION,
        "phase18_strategy": PHASE18_STRATEGY,
        "sorting_contract": PHASE18_SORTING,
        "candidate_order_contract": CANDIDATE_ORDER_CONTRACT,
        "partitions": [item.as_contract_dict() for item in partitions],
    }


def operational_contract_ref(partitions: Sequence[CanonicalPartition]) -> str:
    payload = operational_contract_payload(partitions)
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def load_session_material(
    *,
    unseal: Callable[[], str] = unseal_session_secret,
    parse: Callable[[str], object] = parse_session_input,
):
    raw = unseal()
    try:
        return parse(raw)
    finally:
        raw = ""


def partition_resume_delay(retry_index: int) -> float:
    if retry_index < 0:
        raise ValueError("retry_index must be non-negative.")
    return TRANSIENT_PARTITION_RESUME_BASE_DELAY_SECONDS * (2**retry_index)


def run_retrieval(
    retrieval: SQLiteRetrievalStore,
    partitions: Sequence[CanonicalPartition],
    *,
    run_id: str,
    scope_revision: str,
    window: IncrementalWindow | None,
    runner_factory=RetrievalQueryRunner,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    try:
        vps_chromium_opted_in()
    except VpsLauncherRefused as exc:
        raise OperationalRuntimeError("VPS browser opt-in is invalid or unsafe.") from exc
    fetcher = BrowserNativeSearchFetcher()
    runner = runner_factory(fetcher=fetcher, store=retrieval)
    try:
        for partition in partitions:
            base_url = (
                apply_incremental_window(partition.base_url, window)
                if window is not None
                else partition.base_url
            )
            for retry_index in range(TRANSIENT_PARTITION_RESUME_RETRIES + 1):
                result = runner.run(
                    run_id=run_id,
                    scope_revision=scope_revision,
                    query_id=partition.query_id,
                    partition_id=partition.partition_id,
                    base_url=base_url,
                    sorting=PHASE18_SORTING,
                    max_page=partition.max_page,
                )
                if result.completion is QueryCompletion.COMPLETE and result.failure is None:
                    break
                if (
                    result.failure is FailureKind.TRANSPORT_HTTP_FAILED
                    and retry_index < TRANSIENT_PARTITION_RESUME_RETRIES
                ):
                    sleep(partition_resume_delay(retry_index))
                    continue
                failure = result.failure.value if result.failure is not None else "INCOMPLETE"
                raise OperationalRuntimeError(
                    f"Retrieval failed closed at {partition.query_id}/{partition.partition_id}: {failure}.",
                    failure=result.failure,
                )
    finally:
        close = getattr(fetcher, "close", None)
        if callable(close):
            close()
