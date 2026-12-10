from __future__ import annotations

from dataclasses import replace

import pytest

from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationOperation,
    ApplicationChannel,
    MasterSnapshot,
    OperationType,
    OpportunityInput,
)
from resume_adaptation.planner import build_spec
from resume_adaptation.spec_identity import SpecIdentityError, assert_spec_identity


def _spec():
    master = MasterSnapshot("doc", "rev", "hash", {})
    opportunity = OpportunityInput(
        opportunity_id="OPP-1",
        vacancy_source_url="https://hh.ru/vacancy/42",
        vacancy_fingerprint="sha256:vacancy",
        vacancy_evidence_checked_at="2026-09-11T08:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )
    operation = AdaptationOperation(
        op_id="OP-1",
        type=OperationType.EMPHASIZE,
        section_id="SKILLS",
        fact_refs=("FACT-1",),
        vacancy_requirement_refs=("REQ-1",),
        rationale="Synthetic identity fixture.",
    )
    return build_spec(
        opportunity,
        master,
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def test_build_spec_identity_round_trips() -> None:
    assert_spec_identity(_spec())


def test_tampered_spec_hash_fails_closed() -> None:
    with pytest.raises(SpecIdentityError, match="HASH_MISMATCH"):
        assert_spec_identity(replace(_spec(), spec_hash="tampered"))


def test_tampered_spec_id_fails_closed() -> None:
    with pytest.raises(SpecIdentityError, match="ID_MISMATCH"):
        assert_spec_identity(replace(_spec(), spec_id="RAS-OPP-1-tampered"))
