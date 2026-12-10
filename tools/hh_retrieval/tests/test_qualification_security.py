from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_retrieval.qualification_config import QualificationConfigError, load_qualification_config
from hh_retrieval.qualification_inputs import (
    QualificationIntegrityError,
    load_latest_candidate_batch,
)
from hh_retrieval.qualification_state import validate_qualification_root

from tests.qualification_helpers import (
    establish_operator_batch,
    normalized_candidate,
    write_pipeline_jsonl,
    write_profile,
)


def test_config_rejects_embedded_provider_credentials(tmp_path: Path) -> None:
    qroot = validate_qualification_root(tmp_path / "qualification")
    config = qroot / "config.json"
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", ())
    profile = write_profile(tmp_path / "profile.md")
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": str(pipeline),
                "profile_context": str(profile),
                "semantic_adapter": ["adapter", "--api-key=super-secret"],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(QualificationConfigError, match="credentials"):
        load_qualification_config(qroot, config)


@pytest.mark.parametrize("sensitive_key", ("cookies", "dpapi"))
def test_candidate_batch_rejects_nested_sensitive_fields(
    tmp_path: Path,
    sensitive_key: str,
) -> None:
    candidate = normalized_candidate("101")
    candidate["nested"] = {sensitive_key: "secret"}
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (candidate,)
    )

    with pytest.raises(QualificationIntegrityError, match="forbidden sensitive"):
        load_latest_candidate_batch(operator_root)

    assert (operator_root / "operations" / operation_id / "candidate_batch.jsonl").exists()


def test_qualification_package_never_imports_hh_session_or_network_runtime() -> None:
    package = Path(__file__).resolve().parents[1] / "src" / "hh_retrieval"
    targets = [
        "qualification_models.py",
        "qualification_state.py",
        "qualification_config.py",
        "qualification_inputs.py",
        "qualification_semantic.py",
        "qualification_service.py",
    ]
    combined = "\n".join((package / name).read_text(encoding="utf-8") for name in targets)

    assert "phase15_secret" not in combined
    assert "load_session" not in combined
    assert "run_retrieval(" not in combined
    assert "requests." not in combined
    assert "urllib.request" not in combined
