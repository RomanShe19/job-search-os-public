from __future__ import annotations

from collections.abc import Mapping

from .contracts import (
    ControlAuditCompletion,
    PartitionCompletion,
    PrecisionMatrixCompletion,
    QueryCompletion,
    ScopeCompletion,
)


def derive_query_completion(
    partitions: Mapping[str, PartitionCompletion],
    mandatory_partition_ids: set[str],
) -> QueryCompletion:
    if not mandatory_partition_ids:
        return QueryCompletion.INCOMPLETE
    for partition_id in mandatory_partition_ids:
        if partitions.get(partition_id) is not PartitionCompletion.COMPLETE:
            return QueryCompletion.INCOMPLETE
    return QueryCompletion.COMPLETE


def derive_precision_matrix_completion(
    queries: Mapping[str, QueryCompletion],
    mandatory_query_ids: set[str],
) -> PrecisionMatrixCompletion:
    if not mandatory_query_ids:
        return PrecisionMatrixCompletion.INCOMPLETE
    for query_id in mandatory_query_ids:
        if queries.get(query_id) is not QueryCompletion.COMPLETE:
            return PrecisionMatrixCompletion.INCOMPLETE
    return PrecisionMatrixCompletion.COMPLETE


def derive_control_audit_completion(
    partitions: Mapping[str, PartitionCompletion],
    mandatory_partition_ids: set[str],
) -> ControlAuditCompletion:
    if not mandatory_partition_ids:
        return ControlAuditCompletion.INCOMPLETE
    for partition_id in mandatory_partition_ids:
        if partitions.get(partition_id) is not PartitionCompletion.COMPLETE:
            return ControlAuditCompletion.INCOMPLETE
    return ControlAuditCompletion.COMPLETE


def derive_scope_completion(
    precision_matrix: PrecisionMatrixCompletion,
    control_audit: ControlAuditCompletion,
) -> ScopeCompletion:
    if (
        precision_matrix is PrecisionMatrixCompletion.COMPLETE
        and control_audit is ControlAuditCompletion.COMPLETE
    ):
        return ScopeCompletion.COMPLETE
    return ScopeCompletion.INCOMPLETE
