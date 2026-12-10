from dataclasses import replace

import pytest

from resume_adaptation.errors import PlannerError
from resume_adaptation.models import (
    AdaptationDecision,
    ApplicationChannel,
    MasterSnapshot,
    OpportunityInput,
)
from resume_adaptation.planner import build_spec, classify_adaptation


def _master() -> MasterSnapshot:
    return MasterSnapshot("doc-1", "rev-1", "sha256:master", {})


def _opportunity() -> OpportunityInput:
    return OpportunityInput(
        opportunity_id="OPP-0042",
        vacancy_source_url="https://hh.ru/vacancy/42",
        vacancy_fingerprint="sha256:vacancy",
        vacancy_evidence_checked_at="2026-09-10T09:00:00+03:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="Лёгкая",
    )


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Лёгкая", AdaptationDecision.LIGHT_ADAPTATION),
        ("Существенная", AdaptationDecision.SUBSTANTIVE_ADAPTATION),
        ("не требуется", AdaptationDecision.MASTER_SUFFICIENT),
    ],
)
def test_classify_adaptation_uses_only_known_labels(label: str, expected: AdaptationDecision) -> None:
    assert classify_adaptation(label) is expected


def test_unknown_label_fails_closed() -> None:
    with pytest.raises(PlannerError, match="unsupported adaptation label"):
        classify_adaptation("maybe")


def test_spec_hash_is_deterministic() -> None:
    first = build_spec(_opportunity(), _master())
    second = build_spec(_opportunity(), _master())
    assert first.spec_hash == second.spec_hash
    assert first.spec_id == second.spec_id


def test_semantic_spec_identity_is_channel_independent() -> None:
    hh = _opportunity()
    direct = replace(
        hh,
        vacancy_source_url="https://employer.example/jobs/42",
        vacancy_evidence_checked_at="2026-09-10T11:00:00+03:00",
        application_channel=ApplicationChannel.DIRECT_EMPLOYER,
    )
    assert build_spec(hh, _master()).spec_hash == build_spec(direct, _master()).spec_hash


def test_semantic_decision_override_does_not_revert_to_upstream_label() -> None:
    spec = build_spec(
        _opportunity(),
        _master(),
        decision=AdaptationDecision.MASTER_SUFFICIENT,
    )
    assert spec.decision is AdaptationDecision.MASTER_SUFFICIENT


def test_semantic_decision_participates_in_spec_identity() -> None:
    light = build_spec(
        _opportunity(),
        _master(),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )
    master = build_spec(
        _opportunity(),
        _master(),
        decision=AdaptationDecision.MASTER_SUFFICIENT,
    )
    assert light.spec_hash != master.spec_hash
    assert light.spec_id != master.spec_id


def test_missing_exact_url_fails_closed() -> None:
    with pytest.raises(PlannerError, match="missing exact vacancy URL"):
        build_spec(replace(_opportunity(), vacancy_source_url=""), _master())
