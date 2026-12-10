from hh_retrieval.completion import (
    derive_control_audit_completion,
    derive_precision_matrix_completion,
    derive_query_completion,
    derive_scope_completion,
)
from hh_retrieval.contracts import (
    ControlAuditCompletion,
    PartitionCompletion,
    PrecisionMatrixCompletion,
    QueryCompletion,
    ScopeCompletion,
)


def test_complete_hierarchy_requires_every_mandatory_layer() -> None:
    query = derive_query_completion(
        {"p1": PartitionCompletion.COMPLETE, "p2": PartitionCompletion.COMPLETE},
        {"p1", "p2"},
    )
    matrix = derive_precision_matrix_completion({"q1": query}, {"q1"})
    control = derive_control_audit_completion(
        {"c1": PartitionCompletion.COMPLETE},
        {"c1"},
    )

    assert query is QueryCompletion.COMPLETE
    assert matrix is PrecisionMatrixCompletion.COMPLETE
    assert control is ControlAuditCompletion.COMPLETE
    assert derive_scope_completion(matrix, control) is ScopeCompletion.COMPLETE


def test_missing_mandatory_partition_fails_closed() -> None:
    query = derive_query_completion({"p1": PartitionCompletion.COMPLETE}, {"p1", "p2"})
    assert query is QueryCompletion.INCOMPLETE


def test_incomplete_query_blocks_precision_matrix_and_scope() -> None:
    matrix = derive_precision_matrix_completion(
        {"q1": QueryCompletion.COMPLETE, "q2": QueryCompletion.INCOMPLETE},
        {"q1", "q2"},
    )
    control = ControlAuditCompletion.COMPLETE

    assert matrix is PrecisionMatrixCompletion.INCOMPLETE
    assert derive_scope_completion(matrix, control) is ScopeCompletion.INCOMPLETE


def test_incomplete_control_blocks_scope_even_when_precision_is_complete() -> None:
    assert (
        derive_scope_completion(
            PrecisionMatrixCompletion.COMPLETE,
            ControlAuditCompletion.INCOMPLETE,
        )
        is ScopeCompletion.INCOMPLETE
    )


def test_empty_mandatory_sets_never_manufacture_complete() -> None:
    assert derive_query_completion({}, set()) is QueryCompletion.INCOMPLETE
    assert derive_precision_matrix_completion({}, set()) is PrecisionMatrixCompletion.INCOMPLETE
    assert derive_control_audit_completion({}, set()) is ControlAuditCompletion.INCOMPLETE
