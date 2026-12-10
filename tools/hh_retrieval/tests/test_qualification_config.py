from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_retrieval.qualification_config import QualificationConfigError, load_qualification_config
from hh_retrieval.qualification_state import validate_qualification_root


def test_config_defaults_and_relative_paths(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    inputs = root / "inputs"
    inputs.mkdir()
    (inputs / "pipeline.csv").write_text("x", encoding="utf-8")
    (inputs / "profile.md").write_text("profile", encoding="utf-8")
    config = root / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": "inputs/pipeline.csv",
                "profile_context": "inputs/profile.md",
                "semantic_adapter": ["python", "adapter.py"],
            }
        ),
        encoding="utf-8",
    )

    parsed = load_qualification_config(root)

    assert parsed.pipeline_snapshot == root / "inputs" / "pipeline.csv"
    assert parsed.profile_context == root / "inputs" / "profile.md"
    assert parsed.jit_limit == 20
    assert parsed.pipeline_snapshot_max_age_hours == 24
    assert parsed.semantic_timeout_seconds == 120
    assert parsed.semantic_workers == 6
    assert parsed.pipeline_refresh_source is None


def test_config_resolves_optional_pipeline_refresh_source(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    inputs = root / "inputs"
    inputs.mkdir()
    (inputs / "pipeline.csv").write_text("x", encoding="utf-8")
    (inputs / "pipeline-source.csv").write_text("x", encoding="utf-8")
    (inputs / "profile.md").write_text("profile", encoding="utf-8")
    config = root / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": "inputs/pipeline.csv",
                "pipeline_refresh_source": "inputs/pipeline-source.csv",
                "profile_context": "inputs/profile.md",
                "semantic_adapter": ["python", "adapter.py"],
            }
        ),
        encoding="utf-8",
    )

    parsed = load_qualification_config(root)

    assert parsed.pipeline_refresh_source == root / "inputs" / "pipeline-source.csv"


@pytest.mark.parametrize("jit_limit", [0, 21, 50, 51, True, "20"])
def test_config_rejects_invalid_jit_limit(tmp_path: Path, jit_limit) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    config = root / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": "pipeline.csv",
                "profile_context": "profile.md",
                "semantic_adapter": ["python", "adapter.py"],
                "jit_limit": jit_limit,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(QualificationConfigError, match="jit_limit"):
        load_qualification_config(root)


def test_config_accepts_production_semantic_workers_six(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    config = root / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": "pipeline.csv",
                "profile_context": "profile.md",
                "semantic_adapter": ["python", "adapter.py"],
                "semantic_workers": 6,
            }
        ),
        encoding="utf-8",
    )

    assert load_qualification_config(root).semantic_workers == 6


@pytest.mark.parametrize("semantic_workers", [0, 7, True, "6"])
def test_config_rejects_invalid_semantic_workers(tmp_path: Path, semantic_workers) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    config = root / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": "pipeline.csv",
                "profile_context": "profile.md",
                "semantic_adapter": ["python", "adapter.py"],
                "semantic_workers": semantic_workers,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(QualificationConfigError, match="semantic_workers"):
        load_qualification_config(root)
