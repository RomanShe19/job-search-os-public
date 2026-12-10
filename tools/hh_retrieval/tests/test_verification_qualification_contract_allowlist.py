from __future__ import annotations

import pytest

from hh_retrieval.qualification_codex import ADAPTER_REF, CONTRACT_DIGEST, MODEL
from hh_retrieval.qualification_codex_keyed import CONTRACT_DIGEST as KEYED_CONTRACT_DIGEST
from hh_retrieval.verification_qualification_binding import (
    VerificationQualificationBindingError,
    _ACCEPTED_QUALIFICATION_CONTRACT_DIGESTS,
    _validate_accepted_runtime,
)


def _manifest(contract_digest: str) -> dict[str, object]:
    return {
        "adapter_ref": ADAPTER_REF,
        "model_ref": MODEL,
        "runtime_metadata": {
            "runtime_version": "codex-cli 0.150.1",
            "model": MODEL,
            "model_identity": "REQUESTED",
            "reasoning": "low",
            "contract_digest": contract_digest,
            "input_bytes": 1024,
            "elapsed_ms": 1000,
            "tools_used": 0,
            "cost_usd": "UNKNOWN",
            "input_tokens": 100,
            "output_tokens": 20,
            "cached_input_tokens": 0,
        },
    }


def test_verification_binding_accepts_exact_reviewed_contract_allowlist() -> None:
    assert _ACCEPTED_QUALIFICATION_CONTRACT_DIGESTS == frozenset(
        {CONTRACT_DIGEST, KEYED_CONTRACT_DIGEST}
    )
    _validate_accepted_runtime(_manifest(CONTRACT_DIGEST))
    _validate_accepted_runtime(_manifest(KEYED_CONTRACT_DIGEST))


def test_verification_binding_rejects_unreviewed_contract_digest() -> None:
    unreviewed = "sha256:" + "0" * 64
    assert unreviewed not in _ACCEPTED_QUALIFICATION_CONTRACT_DIGESTS

    with pytest.raises(
        VerificationQualificationBindingError,
        match="contract/runtime is stale",
    ) as exc:
        _validate_accepted_runtime(_manifest(unreviewed))

    assert exc.value.kind == "STALE"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("adapter_ref", "unreviewed-adapter"),
        ("model_ref", "unreviewed-model"),
    ],
)
def test_verification_binding_keeps_adapter_model_checks_strict(
    field: str,
    value: str,
) -> None:
    manifest = _manifest(KEYED_CONTRACT_DIGEST)
    manifest[field] = value

    with pytest.raises(VerificationQualificationBindingError) as exc:
        _validate_accepted_runtime(manifest)

    assert exc.value.kind == "STALE"
