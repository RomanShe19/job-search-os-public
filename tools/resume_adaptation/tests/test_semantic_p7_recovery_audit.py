"""Synthetic post-crash read-only reconciliation acceptance tests."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from resume_adaptation.semantic_p7_recovery_audit import (
    P7RecoveryAuditStop, audit_recovery_readonly,
)

OPP = "OPP-0248"
SUB = "SUB-0248"
VAC = "138072991"
REF = f"resume-snapshot:v2:{OPP}:RSNAP2-{'a'*64}:sha256:{'b'*64}"
COVER = "Подтверждённое письмо: проверка без отправки."
SHA = "sha256:" + hashlib.sha256(COVER.encode()).hexdigest()
STAMP = "2026-10-13T10:10:00Z"
DATE = "13.10.2026"
SERIAL = (datetime.fromisoformat(STAMP.replace("Z", "+00:00"))
          .astimezone(ZoneInfo("Europe/Moscow")).date()
          - datetime(1899, 12, 30).date()).days


class FakeReadOnlyPort:
    def __init__(self, *, stage="", with_log=False):
        self.calls = []
        self.row = [""] * 39
        self.row[1] = "Синтетическая компания"
        self.row[2] = "Delivery Manager"
        self.row[6] = f"https://hh.ru/vacancy/{VAC}"
        self.row[24] = OPP
        self.row[38] = "FALSE"
        self.row[20] = stage
        self.row[16] = "История" if stage == "Отклик отправлен" else "Готова"
        if stage == "Отклик отправлен":
            self.row[21] = DATE
            self.row[22] = f"Ожидать ответа работодателя (HH {SUB})"
        self.log = [[SUB, OPP, STAMP, "HEADHUNTER", REF, COVER,
                     f"vacancy_id={VAC}; cover_sha256={SHA}; no_retry=true",
                     "CONFIRMED_EXACT"]] if with_log else []
        self.q_formula = "=IF(Y248=\"\",\"\",\"История\")"
        self.serial = SERIAL

    def read(self, *, spreadsheet_id, range_a1, value_render_option):
        self.calls.append((range_a1, value_render_option))
        assert spreadsheet_id == "EXAMPLE_PIPELINE_SPREADSHEET_ID"
        if range_a1 == "Pipeline!Y2:Y996":
            return [[""]] * 246 + [[OPP]]
        if range_a1 == "Pipeline!A248:AM248":
            return [list(self.row)]
        if range_a1 == "Pipeline!Q248:Q248":
            if value_render_option == "FORMULA":
                return [[self.q_formula]]
            return [[self.row[16]]]
        if range_a1 == "Pipeline!V248:V248":
            return [[self.serial]]
        if range_a1 == "ApplicationLog!A2:I1000":
            return self.log
        raise AssertionError(range_a1)


def make_intent(tmp_path: Path, **changes) -> Path:
    root = tmp_path / "state"
    folder = root / OPP
    folder.mkdir(parents=True)
    claim_dir = root / "submission-claims"
    claim_dir.mkdir()
    record = {
        "schema_version": 1, "opportunity_id": OPP, "vacancy_id": VAC,
        "submission_id": SUB, "snapshot_reference": REF,
        "hh_resume_fingerprint": "sha256:" + "c" * 64,
        "cover_sha256": SHA,
        "irreversible_dispatch_or_unknown_after_crash": True,
        "created_at": "2026-10-13T10:09:00+00:00",
    }
    record.update(changes)
    for p in [folder / "dispatch-intent.json", claim_dir / f"{SUB}.json"]:
        p.write_text(json.dumps(record), encoding="utf-8")
    return root


def audited(root: Path, port: FakeReadOnlyPort) -> str:
    result = audit_recovery_readonly(state_root=root, opportunity_id=OPP, port=port)
    assert not any(name.startswith("post") for name, _ in port.calls)
    return result


def test_ambiguous_hh_intent_without_log_never_certifies_submit(tmp_path):
    root = make_intent(tmp_path)
    p = FakeReadOnlyPort()
    assert audited(root, p) == "P7_RECOVERY_INTENT_PRESENT_HH_OUTCOME_UNKNOWN_NO_RETRY"


def test_confirmed_log_pipeline_pending_classified_without_repair(tmp_path):
    root = make_intent(tmp_path)
    p = FakeReadOnlyPort(with_log=True)
    assert audited(root, p) == "P7_RECOVERY_LOG_PRESENT_PIPELINE_PENDING_MANUAL_REVIEW"


def test_sheets_consistent_still_does_not_reattest_hh(tmp_path):
    root = make_intent(tmp_path)
    p = FakeReadOnlyPort(stage="Отклик отправлен", with_log=True)
    assert audited(root, p) == "P7_RECOVERY_SHEETS_CONSISTENT_HH_RECEIPT_NOT_REATTESTED"


@pytest.mark.parametrize("field,value", [
    ("irreversible_dispatch_or_unknown_after_crash", False),
    ("snapshot_reference", "bad"),
    ("cover_sha256", "bad"),
    ("vacancy_id", "0"),
    ("schema_version", 2),
    ("created_at", "not-a-date"),
])
def test_invalid_intent_stop(tmp_path, field, value):
    root = make_intent(tmp_path, **{field: value})
    with pytest.raises(P7RecoveryAuditStop, match="P7_RECOVERY_INTENT_"):
        audited(root, FakeReadOnlyPort())


def test_claim_mismatch_blocks_all_remote_reads(tmp_path):
    root = make_intent(tmp_path)
    path = root / "submission-claims" / f"{SUB}.json"
    data = json.loads(path.read_text())
    data["cover_sha256"] = "sha256:" + "a" * 64
    path.write_text(json.dumps(data))
    port = FakeReadOnlyPort()
    with pytest.raises(P7RecoveryAuditStop, match="P7_RECOVERY_CLAIM_MISMATCH"):
        audited(root, port)
    assert port.calls == []


def test_no_log_with_sent_status_is_not_repaired(tmp_path):
    root = make_intent(tmp_path)
    with pytest.raises(P7RecoveryAuditStop, match="P7_RECOVERY_SENT_WITHOUT_LOG_STOP"):
        audited(root, FakeReadOnlyPort(stage="Отклик отправлен"))


def test_duplicate_log_rows_fail_closed(tmp_path):
    root = make_intent(tmp_path)
    p = FakeReadOnlyPort(with_log=True)
    p.log.append(list(p.log[0]))
    with pytest.raises(P7RecoveryAuditStop, match="P7_RECOVERY_DUPLICATE_LOG_STOP"):
        audited(root, p)


def test_log_sha_mismatch_is_never_confirmed(tmp_path):
    root = make_intent(tmp_path)
    p = FakeReadOnlyPort(with_log=True)
    p.log[0][5] = "tampered cover"
    with pytest.raises(P7RecoveryAuditStop, match="P7_RECOVERY_LOG_IDENTITY_DRIFT"):
        audited(root, p)


def test_wrong_pipeline_identity_fails_closed(tmp_path):
    root = make_intent(tmp_path)
    p = FakeReadOnlyPort()
    p.row[6] = "https://hh.ru/vacancy/123456789"
    with pytest.raises(P7RecoveryAuditStop, match="P7_RECOVERY_PIPELINE_TARGET_DRIFT"):
        audited(root, p)


def test_corrupt_q_formula_fails_closed(tmp_path):
    root = make_intent(tmp_path)
    p = FakeReadOnlyPort()
    p.q_formula = "=1+1"
    with pytest.raises(P7RecoveryAuditStop, match="P7_RECOVERY_Q_FORMULA_DRIFT"):
        audited(root, p)


def test_changed_pipeline_date_fails_closed(tmp_path):
    root = make_intent(tmp_path)
    p = FakeReadOnlyPort(stage="Отклик отправлен", with_log=True)
    p.serial += 1
    with pytest.raises(P7RecoveryAuditStop, match="P7_RECOVERY_PIPELINE_LOG_READBACK_DRIFT"):
        audited(root, p)


def test_legacy_old_sub_is_frozen(tmp_path):
    root = make_intent(tmp_path, submission_id="SUB-0023")
    (root / "submission-claims" / f"{SUB}.json").rename(
        root / "submission-claims" / "SUB-0023.json")
    with pytest.raises(P7RecoveryAuditStop, match="P7_RECOVERY_HISTORICAL_IMMUTABLE"):
        audited(root, FakeReadOnlyPort())
