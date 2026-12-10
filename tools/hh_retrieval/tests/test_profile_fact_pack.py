from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from hh_retrieval.profile_fact_pack import (
    FactPackError,
    load_master_fact_pack,
    materialize_profile_context,
)
from hh_retrieval.qualification_config import QualificationConfigError, load_qualification_config
from hh_retrieval.qualification_inputs import load_profile_context
from hh_retrieval.qualification_service import qualify
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_semantic import SemanticAdapterResult

from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_pipeline_jsonl,
)


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fact(
    fact_id: str,
    value: str,
    *,
    locator: str,
    verification_state: str = "VERIFIED",
) -> dict[str, str]:
    return {
        "fact_id": fact_id,
        "value": value,
        "value_digest": _digest(value),
        "source_id": "master_resume",
        "source_document_digest": "sha256:" + "a" * 64,
        "source_document_version": "master-v1",
        "source_locator": locator,
        "verification_state": verification_state,
    }


def _write_pack(path: Path, facts: list[dict[str, str]]) -> Path:
    path.write_text(
        json.dumps(
            {"schema_version": 1, "pack_id": "career-master-v1", "facts": facts},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


class _ProfileRecorder:
    def __init__(self) -> None:
        self.profile_text = ""

    def evaluate(self, *, candidates, policy, profile):
        del policy
        self.profile_text = profile.text
        return SemanticAdapterResult(
            adapter_ref="fact-pack-test",
            model_ref="fact-pack-test",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic Fact Pack integration decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


def test_fact_pack_preserves_per_fact_provenance_and_education_counterexample(tmp_path: Path) -> None:
    pack_path = _write_pack(
        tmp_path / "facts.json",
        [
            _fact(
                "education.higher",
                "Higher education confirmed by the designated source.",
                locator="education/higher",
            ),
            _fact(
                "experience.it_delivery",
                "IT project delivery, integrations, UAT and go-live.",
                locator="experience/it-delivery",
            ),
        ],
    )

    pack = load_master_fact_pack(pack_path)

    assert len(pack.facts) == 2
    education = next(fact for fact in pack.facts if fact.fact_id == "education.higher")
    assert education.source_id == "master_resume"
    assert education.source_document_digest == "sha256:" + "a" * 64
    assert education.source_locator == "education/higher"
    assert education.value_digest == _digest(education.value)
    assert education.verification_state == "VERIFIED"
    assert "education.higher:" in pack.context.text
    assert "Missing fact = UNKNOWN." in pack.context.text
    assert "finance" not in pack.context.text.casefold()
    assert "budget" not in pack.context.text.casefold()
    assert "epm" not in pack.context.text.casefold()
    assert "kubernetes" not in pack.context.text.casefold()
    assert len(pack.context.text.encode("utf-8")) <= 2048


def test_fact_pack_fails_closed_on_value_mutation_unverified_fact_and_duplicate_id(
    tmp_path: Path,
) -> None:
    mutated = _fact("education.higher", "Confirmed", locator="education")
    mutated["value_digest"] = "sha256:" + "0" * 64
    with pytest.raises(FactPackError, match="value_digest"):
        load_master_fact_pack(_write_pack(tmp_path / "mutated.json", [mutated]))

    unverified = _fact(
        "education.higher",
        "Confirmed",
        locator="education",
        verification_state="UNVERIFIED",
    )
    with pytest.raises(FactPackError, match="VERIFIED"):
        load_master_fact_pack(_write_pack(tmp_path / "unverified.json", [unverified]))

    duplicate = _fact("education.higher", "Confirmed", locator="education")
    with pytest.raises(FactPackError, match="unique"):
        load_master_fact_pack(_write_pack(tmp_path / "duplicate.json", [duplicate, duplicate]))


def test_fact_pack_budget_fails_closed_instead_of_silently_expanding_context(tmp_path: Path) -> None:
    facts = [
        _fact(
            f"fact.{index:03d}",
            "x" * 100,
            locator=f"section/{index}",
        )
        for index in range(30)
    ]

    with pytest.raises(FactPackError, match="2048-byte budget"):
        load_master_fact_pack(_write_pack(tmp_path / "oversized-render.json", facts))


def test_materialized_context_is_content_addressed_and_read_back_verified(tmp_path: Path) -> None:
    pack = load_master_fact_pack(
        _write_pack(
            tmp_path / "facts.json",
            [_fact("education.higher", "Confirmed", locator="education")],
        )
    )
    qroot = tmp_path / "qualification"
    qroot.mkdir()

    first = materialize_profile_context(pack, qroot)
    second = materialize_profile_context(pack, qroot)

    assert first == second
    assert first.name == f"profile-{pack.pack_digest.removeprefix('sha256:')}.txt"
    assert load_profile_context(first).digest == pack.context.digest
    assert first.read_text(encoding="utf-8") == pack.context.text
    if os.name != "nt":
        assert first.stat().st_mode & 0o077 == 0


def test_config_fact_pack_path_materializes_bounded_profile_for_existing_qualifier(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        (normalized_candidate("101"),),
    )
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    pack_path = _write_pack(
        tmp_path / "facts.json",
        [
            _fact(
                "education.higher",
                "Higher education confirmed by the designated source.",
                locator="education/higher",
            )
        ],
    )
    config_path = qroot / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": str(pipeline),
                "profile_fact_pack": str(pack_path),
                "semantic_adapter": ["python", "unused-test-adapter.py"],
                "jit_limit": 20,
                "pipeline_snapshot_max_age_hours": 24,
                "semantic_timeout_seconds": 30,
            }
        ),
        encoding="utf-8",
    )
    config = load_qualification_config(qroot, config_path)
    recorder = _ProfileRecorder()

    result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config_path,
        now=NOW,
        semantic_evaluator=recorder,
    )

    assert config.uses_structured_fact_pack is True
    assert config.fact_pack_digest and config.fact_pack_digest.startswith("sha256:")
    assert config.fact_pack_provenance_digest and config.fact_pack_provenance_digest.startswith(
        "sha256:"
    )
    assert config.fact_pack_count == 1
    assert "education.higher:" in recorder.profile_text
    assert "Missing fact = UNKNOWN." in recorder.profile_text
    assert result.profile_digest == load_profile_context(config.profile_context).digest


def test_config_rejects_ambiguous_legacy_and_fact_pack_profile_sources(tmp_path: Path) -> None:
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    legacy = tmp_path / "profile.md"
    legacy.write_text("legacy", encoding="utf-8")
    pack = _write_pack(
        tmp_path / "facts.json",
        [_fact("education.higher", "Confirmed", locator="education")],
    )
    config = qroot / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": str(pipeline),
                "profile_context": str(legacy),
                "profile_fact_pack": str(pack),
                "semantic_adapter": ["python", "unused-test-adapter.py"],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(QualificationConfigError, match="exactly one"):
        load_qualification_config(qroot, config)
