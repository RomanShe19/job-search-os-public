from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from hh_retrieval import verification_service
from hh_retrieval.phase10 import ExactFetchOutcome
from hh_retrieval.qualification_models import SemanticDecisionKind
from hh_retrieval.verification_models import VerificationReasonCode
from hh_retrieval.verification_service import VerificationServiceError, verify
from tests.test_verification_service import (
    _FinalVerifier,
    _SemanticVerifier,
    _decision,
    _evidence,
    _setup,
)


class _AdvancingClock:
    def __init__(self, start: datetime) -> None:
        self.value = start

    def now(self, tz=UTC) -> datetime:
        result = self.value
        self.value += timedelta(minutes=6)
        return result.astimezone(tz)


def test_live_verify_uses_refreshing_clock_after_slow_semantics_and_fetches(
    tmp_path, monkeypatch
) -> None:
    start = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
    clock = _AdvancingClock(start)
    monkeypatch.setattr(verification_service, "datetime", type("LiveDateTime", (datetime,), {"now": classmethod(lambda cls, tz=None: clock.now(tz))}))
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path,
        {"101": SemanticDecisionKind.ACTIONABLE, "102": SemanticDecisionKind.ACTIONABLE},
    )
    evidence_time = start + timedelta(minutes=12)
    class Fetcher:
        def fetch(self, request):
            return ExactFetchOutcome(_evidence(request.vacancy_id, retrieved_at=evidence_time), None, 1)

    class Semantic(_SemanticVerifier):
        def __call__(self, evidence, policy, profile):
            result = super().__call__(evidence, policy, profile)
            clock.value += timedelta(minutes=7)
            return result

    decisions = {key: _decision(key) for key in ("101", "102")}
    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        fetcher=Fetcher(),
        semantic_verifier=Semantic(decisions),
        final_verifier=_FinalVerifier(),
        sleeper=lambda _: None,
    )
    assert set(result.ready_ids) == {"101", "102"}


def test_explicit_now_still_rejects_future_and_stale_exact_evidence(tmp_path) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path,
        {"101": SemanticDecisionKind.ACTIONABLE},
    )
    now = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)

    for evidence_time in (now + timedelta(minutes=6), now - timedelta(hours=25)):
        class Fetcher:
            def fetch(self, request):
                return ExactFetchOutcome(_evidence(request.vacancy_id, retrieved_at=evidence_time), None, 1)

        with pytest.raises(VerificationServiceError) as error:
            verify(
                operator_root=operator_root,
                qualification_root=qroot,
                verification_root=vroot,
                qualification_config=config,
                now=now,
                fetcher=Fetcher(),
                semantic_verifier=_SemanticVerifier({"101": _decision("101")}),
                final_verifier=_FinalVerifier(),
                sleeper=lambda _: None,
            )
        assert error.value.reason_code is VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED