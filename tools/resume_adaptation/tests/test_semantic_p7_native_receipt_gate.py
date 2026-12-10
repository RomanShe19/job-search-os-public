"""Synthetic backend boundary: no HH network or production Sheets writes."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from resume_adaptation.semantic_authorized_submit import (
    ApprovedTarget, P7Stop, SendResult,
)
from resume_adaptation.semantic_p7_connected_backend import ConnectedP7Backend

TARGET = ApprovedTarget("OPP-0099", "123456789", "Synthetic Corp", "Synthetic Role")
SUB = "SUB-0099"
REF = "resume-snapshot:v2:OPP-0099:RSNAP2-" + "a" * 64 + ":sha256:" + "b" * 64
COVER = "Synthetic approved cover"
DIGEST = "sha256:" + hashlib.sha256(COVER.encode("utf-8")).hexdigest()
AT = "2026-10-13T20:59:59Z"


class FakeSheets:
    def __init__(self):
        self.writes: list[tuple] = []
        self._pending_log: dict[str, tuple[str, ...]] = {}

    def append_confirmed_log(self, target, submission_id, reference, cover):
        self.writes.append(("APPLOG", submission_id))
        self._pending_log[target.opportunity_id] = (
            submission_id, target.opportunity_id, AT, "HEADHUNTER", reference,
            cover, "synthetic", "CONFIRMED_EXACT", "",
        )

    def readback_log(self, target, submission_id, reference, cover):
        self.writes.append(("READBACK_LOG", submission_id))
        return True

    def mark_sent_pipeline(self, target, timestamp):
        self.writes.append(("PIPELINE_SENT", timestamp))

    def readback_pipeline(self, target, timestamp):
        self.writes.append(("READBACK_PIPELINE", timestamp))
        return True


@pytest.fixture
def backend():
    # Construct only this code boundary, bypassing __post_init__ which reads
    # private real family, HH browser and production Sheets prerequisites.
    b = object.__new__(ConnectedP7Backend)
    b._proof = {TARGET.opportunity_id: SimpleNamespace(cover_sha256=DIGEST)}
    b._confirmed_native = {}
    b.sheets = FakeSheets()
    b.native = SimpleNamespace(
        submit_once=lambda *_args: SendResult("SUBMITTED_CONFIRMED", True, True)
    )
    return b


def test_unconfirmed_send_cannot_append_canonical_log(backend):
    with pytest.raises(P7Stop, match="WITHOUT_MATCHING_NATIVE_HH_CONFIRMATION"):
        backend.append_confirmed_log(TARGET, SUB, REF, COVER)
    assert backend.sheets.writes == []


@pytest.mark.parametrize("result", [
    SendResult("NOT_SUBMITTED_CONFIRMED", True, False),
    SendResult("AMBIGUOUS", True, False),
])
def test_negative_or_ambiguous_native_receipt_cannot_write(backend, result):
    backend.native.submit_once = lambda *_: result
    assert backend.submit_once(TARGET, SUB, REF, COVER) == result
    with pytest.raises(P7Stop, match="WITHOUT_MATCHING_NATIVE_HH_CONFIRMATION"):
        backend.append_confirmed_log(TARGET, SUB, REF, COVER)
    assert backend.sheets.writes == []


@pytest.mark.parametrize("result", [
    SendResult("SUBMITTED_CONFIRMED", False, True),
    SendResult("SUBMITTED_CONFIRMED", True, False),
])
def test_incomplete_positive_native_receipt_is_rejected(backend, result):
    backend.native.submit_once = lambda *_: result
    with pytest.raises(P7Stop, match="RECEIPT_OR_COVER_DRIFT"):
        backend.submit_once(TARGET, SUB, REF, COVER)
    assert backend._confirmed_native == {}


def test_exact_confirmed_receipt_required_for_all_followup_writes(backend):
    assert backend.submit_once(TARGET, SUB, REF, COVER).state == "SUBMITTED_CONFIRMED"
    altered_target = ApprovedTarget(TARGET.opportunity_id, TARGET.vacancy_id,
                                    "Other Company", TARGET.vacancy_title)
    with pytest.raises(P7Stop, match="WITHOUT_MATCHING_NATIVE_HH_CONFIRMATION"):
        backend.append_confirmed_log(altered_target, SUB, REF, COVER)
    for changed in (("SUB-0100", REF, COVER), (SUB, REF + "a", COVER),
                    (SUB, REF, COVER + " changed")):
        with pytest.raises(P7Stop, match="WITHOUT_MATCHING_NATIVE_HH_CONFIRMATION"):
            backend.append_confirmed_log(TARGET, *changed)
    assert backend.sheets.writes == []
    backend.append_confirmed_log(TARGET, SUB, REF, COVER)
    assert backend.readback_log(TARGET, SUB, REF, COVER)
    assert backend.sheets.writes == [("APPLOG", SUB), ("READBACK_LOG", SUB)]


def test_pipeline_uses_same_canonical_log_timestamp_across_midnight(backend):
    backend.submit_once(TARGET, SUB, REF, COVER)
    backend.append_confirmed_log(TARGET, SUB, REF, COVER)
    # The coordinator's later clock read crosses Moscow midnight; a second
    # date would fail the connected JS host's log-anchored serial validation.
    backend.mark_sent_pipeline(TARGET, "2026-10-13T21:00:01Z")
    assert backend.readback_pipeline(TARGET, "2026-10-13T21:00:01Z")
    assert backend.sheets.writes[-2:] == [
        ("PIPELINE_SENT", AT), ("READBACK_PIPELINE", AT),
    ]


def test_duplicate_positive_native_receipt_cannot_replace_first(backend):
    backend.submit_once(TARGET, SUB, REF, COVER)
    with pytest.raises(P7Stop, match="RECEIPT_OR_COVER_DRIFT"):
        backend.submit_once(TARGET, "SUB-0100", REF, COVER)
    assert backend._confirmed_native[TARGET.opportunity_id][1] == SUB


def test_pipeline_without_written_log_stops(backend):
    backend.submit_once(TARGET, SUB, REF, COVER)
    with pytest.raises(P7Stop, match="REQUIRES_MATCHING_CANONICAL_LOG"):
        backend.mark_sent_pipeline(TARGET, AT)
    assert backend.sheets.writes == []
