from __future__ import annotations

import json

import pytest

import hh_retrieval.operator_cli as cli
from hh_retrieval.contracts import FailureKind
from hh_retrieval.operational_runtime import OperationalRuntimeError
from hh_retrieval.operator_models import (
    OperationMode,
    OperationPlan,
    OperationState,
    ReasonCode,
)


def test_unexpected_local_error_json_does_not_leak_exception_text(monkeypatch, capsys) -> None:
    marker = "do-not-emit-sensitive-runtime-detail"
    monkeypatch.setattr(cli, "run", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError(marker)))

    exit_code = cli.main(["run", "--json"])
    output = capsys.readouterr().out
    payload = json.loads(output)

    assert exit_code == 1
    assert payload == {
        "reason_code": ReasonCode.UNEXPECTED_LOCAL_ERROR.value,
        "state": OperationState.STOPPED_SAFE.value,
    }
    assert marker not in output


@pytest.mark.parametrize(
    ("failure", "expected_reason"),
    [
        (FailureKind.TRANSPORT_HTTP_FAILED, ReasonCode.TRANSIENT_HTTP_EXHAUSTED),
        (FailureKind.SESSION_EXPIRED, ReasonCode.SESSION_UNAVAILABLE),
        (FailureKind.SESSION_INVALID, ReasonCode.SESSION_UNAVAILABLE),
        (FailureKind.SESSION_CHALLENGED, ReasonCode.SESSION_CHALLENGED),
        (FailureKind.RATE_LIMITED, ReasonCode.RATE_LIMITED),
        (FailureKind.PARSE_DRIFT, ReasonCode.PARSER_FAILURE),
        (FailureKind.PAGE_PARTIAL, ReasonCode.SOURCE_INTEGRITY_UNCERTAIN),
        (FailureKind.CONVERGENCE_FAILED, ReasonCode.SOURCE_INTEGRITY_UNCERTAIN),
    ],
)
def test_runtime_failure_json_preserves_stable_reason_without_detail_leak(
    monkeypatch,
    capsys,
    failure: FailureKind,
    expected_reason: ReasonCode,
) -> None:
    marker = "Cookie: hhtoken=must-not-leak"

    def fail(*_args, **_kwargs):
        raise OperationalRuntimeError(marker, failure=failure)

    monkeypatch.setattr(cli, "run", fail)

    exit_code = cli.main(["run", "--json"])
    output = capsys.readouterr().out
    payload = json.loads(output)

    assert exit_code == 2
    assert payload == {
        "reason_code": expected_reason.value,
        "state": OperationState.STOPPED_SAFE.value,
    }
    assert "hhtoken" not in output
    assert marker not in output


def test_status_machine_output_preserves_stable_reason_code(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        cli,
        "status",
        lambda *_args, **_kwargs: OperationPlan(
            mode=OperationMode.ROUTINE,
            state=OperationState.RECOVERY_REQUIRED,
            reason="internal human-readable detail",
            reason_code=ReasonCode.CONTRACT_DRIFT,
            active_epoch_id="epoch-test",
            lookback_days=None,
            resume_run_id=None,
            operational_contract_ref="sha256:" + "a" * 64,
        ),
    )

    exit_code = cli.main(["status", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 3
    assert payload["state"] == OperationState.RECOVERY_REQUIRED.value
    assert payload["reason_code"] == ReasonCode.CONTRACT_DRIFT.value
