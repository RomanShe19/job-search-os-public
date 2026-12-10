"""Synthetic connected-Sheets P7 commit tests; no real HH/Sheets writes."""
from __future__ import annotations

import pytest
from jobsync_quality.submission_snapshot import SubmissionSnapshotError

from resume_adaptation.semantic_authorized_submit import ApprovedTarget, P7Stop
from resume_adaptation.semantic_p7_sheets_host import ConnectedP7Sheets

TARGET = ApprovedTarget("OPP-0064", "134674373", "Полилог, КГ", "Руководитель проектов (ИТ)")
REF = "resume-snapshot:v2:OPP-0064:RSNAP2-" + "a" * 64 + ":sha256:" + "b" * 64
COVER = "Здравствуйте!\n\nФактологически согласованное сопроводительное.\n\nСпасибо."
STAMP = "2026-10-11T16:30:00+00:00"


class FakeResolver:
    def resolve(self, reference, *, expected_opportunity_id, expected_submission_id):
        if (reference != REF or expected_opportunity_id != TARGET.opportunity_id
            or expected_submission_id != "SUB-0040"):
            raise SubmissionSnapshotError("SYNTHETIC_V2_RESOLUTION_REFUSED")
        return object()


class MemoryPort:
    def __init__(self):
        self.requests = []
        self.log = []
        self.pipeline = [""] * 39
        self.pipeline[1] = TARGET.company
        self.pipeline[2] = TARGET.vacancy_title
        self.pipeline[6] = f"https://hh.ru/vacancy/{TARGET.vacancy_id}"
        self.pipeline[16] = "Готова"
        self.pipeline[20] = "К отклику"
        self.pipeline[21] = ""
        self.pipeline[22] = "Старое действие"
        self.pipeline[24] = TARGET.opportunity_id
        self.pipeline[38] = "FALSE"
        self.serial = None
        self.duplicates = False

    def read(self, *, spreadsheet_id, range_a1, value_render_option):
        assert spreadsheet_id == "EXAMPLE_PIPELINE_SPREADSHEET_ID"
        if range_a1 == "Pipeline!Y2:Y996":
            out = [[TARGET.opportunity_id]]
            return out + ([[TARGET.opportunity_id]] if self.duplicates else [])
        if range_a1 == "Pipeline!A2:AM2":
            return [self.pipeline[:]]
        if range_a1 == "Pipeline!Q2:Q2" and value_render_option == "FORMULA":
            return [["=IF(Y2=\"\",\"\",\"Готова\")"]]
        if range_a1 == "Pipeline!V2:V2" and value_render_option == "UNFORMATTED_VALUE":
            return [[self.serial]]
        if range_a1 == "ApplicationLog!A2:I1000":
            return [r[:] for r in self.log]
        raise AssertionError(f"unexpected read {range_a1} {value_render_option}")

    def batch_update(self, *, spreadsheet_id, requests):
        assert spreadsheet_id == "EXAMPLE_PIPELINE_SPREADSHEET_ID"
        assert len(requests) == 1
        self.requests.extend(requests)
        req = requests[0]
        if "appendCells" in req:
            assert req["appendCells"]["sheetId"] == 1621650586
            assert req["appendCells"]["fields"] == "userEnteredValue"
            cells = req["appendCells"]["rows"][0]["values"]
            assert len(cells) == 9
            self.log.append([cell["userEnteredValue"]["stringValue"] for cell in cells])
        elif "updateCells" in req:
            spec = req["updateCells"]
            assert spec["start"] == {"sheetId": 860219, "rowIndex": 1, "columnIndex": 20}
            assert spec["fields"] == "userEnteredValue"
            values = spec["rows"][0]["values"]
            assert len(values) == 3
            self.pipeline[20] = values[0]["userEnteredValue"]["stringValue"]
            self.serial = values[1]["userEnteredValue"]["numberValue"]
            self.pipeline[21] = "11.10.2026"
            self.pipeline[22] = values[2]["userEnteredValue"]["stringValue"]
        else:
            raise AssertionError("unexpected write")
        return {"replies": [{}]}


def test_real_schema_append_then_pipeline_with_readbacks():
    p = MemoryPort()
    stage = ConnectedP7Sheets(p, snapshot_resolver=FakeResolver())
    assert stage.current_pipeline("OPP-0064")[0]["vacancy_id"] == TARGET.vacancy_id
    assert stage.applicationlog_contains("OPP-0064") is False
    stage.append_confirmed_log(TARGET, "SUB-0040", REF, COVER)
    assert len(p.requests) == 1
    assert p.pipeline[20] == "К отклику"
    assert stage.readback_log(TARGET, "SUB-0040", REF, COVER)
    stage.mark_sent_pipeline(TARGET, STAMP)
    assert stage.readback_pipeline(TARGET, STAMP)
    assert len(p.requests) == 2
    assert p.pipeline[20] == "Отклик отправлен"
    assert p.pipeline[22] == "Ожидать ответа работодателя (HH SUB-0040)"
    assert p.pipeline[16] == "Готова"  # mock models formula-owned Q separately
    assert stage.applicationlog_contains("OPP-0064") is True
    assert p.log[0][4] == REF
    assert p.log[0][3] == "HEADHUNTER"
    assert p.log[0][7] == "CONFIRMED_EXACT"
    assert "T" in p.log[0][2] and p.log[0][2].endswith("Z")


def test_cannot_mark_sent_without_confirmed_app_log():
    p = MemoryPort()
    with pytest.raises(P7Stop, match="P7_PIPELINE_LOG_READBACK_REQUIRED"):
        ConnectedP7Sheets(p, snapshot_resolver=FakeResolver()).mark_sent_pipeline(TARGET, STAMP)
    assert p.requests == []


@pytest.mark.parametrize("changed", ["already_logged", "duplicate_opps", "wrong_url", "stage_sent", "critical_unknown"])
def test_preappend_negative_guards(changed):
    p = MemoryPort()
    if changed == "already_logged":
        p.log.append(["SUB-0011", TARGET.opportunity_id] + [""] * 7)
    elif changed == "duplicate_opps":
        p.duplicates = True
    elif changed == "wrong_url":
        p.pipeline[6] = "https://hh.ru/vacancy/134674374"
    elif changed == "stage_sent":
        p.pipeline[20] = "Отклик отправлен"
    elif changed == "critical_unknown":
        p.pipeline[38] = "TRUE"
    with pytest.raises(P7Stop):
        ConnectedP7Sheets(p, snapshot_resolver=FakeResolver()).append_confirmed_log(TARGET, "SUB-0040", REF, COVER)
    assert p.requests == []


def test_no_duplicate_append_or_second_pipeline_sent():
    p = MemoryPort()
    stage = ConnectedP7Sheets(p, snapshot_resolver=FakeResolver())
    stage.append_confirmed_log(TARGET, "SUB-0040", REF, COVER)
    with pytest.raises(P7Stop, match="P7_LOG_SECOND_APPEND_REFUSED"):
        stage.append_confirmed_log(TARGET, "SUB-0040", REF, COVER)
    stage.mark_sent_pipeline(TARGET, STAMP)
    with pytest.raises(P7Stop, match="P7_PIPELINE_SECOND_SENT_WRITE_REFUSED"):
        stage.mark_sent_pipeline(TARGET, STAMP)
    assert len(p.requests) == 2


def test_pipeline_q_missing_blocks_u_v_w_even_after_log():
    p = MemoryPort()
    stage = ConnectedP7Sheets(p, snapshot_resolver=FakeResolver())
    stage.append_confirmed_log(TARGET, "SUB-0040", REF, COVER)
    p.pipeline[16] = "На проверке"
    with pytest.raises(P7Stop, match="P7_PIPELINE_Q_NOT_READY"):
        stage.mark_sent_pipeline(TARGET, STAMP)
    assert len(p.requests) == 1


def test_corrupt_log_readback_blocks_pipeline_sent():
    p = MemoryPort()
    stage = ConnectedP7Sheets(p, snapshot_resolver=FakeResolver())
    stage.append_confirmed_log(TARGET, "SUB-0040", REF, COVER)
    p.log[0][5] = "DRIFTED"
    assert not stage.readback_log(TARGET, "SUB-0040", REF, COVER)
    with pytest.raises(P7Stop, match="P7_PIPELINE_LOG_READBACK_REQUIRED"):
        stage.mark_sent_pipeline(TARGET, STAMP)
    assert len(p.requests) == 1


def test_missing_v2_resolver_never_appends():
    p = MemoryPort()
    with pytest.raises(P7Stop, match="P7_LOG_V2_RESOLVER_MISSING"):
        ConnectedP7Sheets(p).append_confirmed_log(TARGET, "SUB-0040", REF, COVER)
    assert p.requests == []


def test_canonical_capture_drift_rejected_by_real_validator():
    from jobsync_quality.application_state import SubmissionRow, validate_application_log
    from jobsync_quality.contracts import QualityContractError

    row = SubmissionRow(
        "SUB-0040", TARGET.opportunity_id, "2026-10-13",
        "HeadHunter / подтверждённый отклик", REF, COVER,
        "vacancy_id=134674373; no_retry=true",
        "HH_AUTHENTICATED_CONFIRMED", "",
    )
    with pytest.raises(QualityContractError, match="unknown capture_basis"):
        validate_application_log([row], resume_version_resolver=FakeResolver())


def test_readback_requires_v2_resolution_not_just_nine_fields():
    class RejectingResolver:
        def resolve(self, reference, *, expected_opportunity_id, expected_submission_id):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_MISSING")

    p = MemoryPort()
    stage = ConnectedP7Sheets(p, snapshot_resolver=FakeResolver())
    stage.append_confirmed_log(TARGET, "SUB-0040", REF, COVER)
    stage.snapshot_resolver = RejectingResolver()
    assert not stage.readback_log(TARGET, "SUB-0040", REF, COVER)
    with pytest.raises(P7Stop, match="P7_PIPELINE_LOG_READBACK_REQUIRED"):
        stage.mark_sent_pipeline(TARGET, STAMP)
    assert len(p.requests) == 1


def test_pipeline_date_uses_real_sheets_moscow_timezone():
    p = MemoryPort()
    stage = ConnectedP7Sheets(p, snapshot_resolver=FakeResolver())
    stage.append_confirmed_log(TARGET, "SUB-0040", REF, COVER)
    # October 11 22:30 UTC is October 12 in spreadsheet Europe/Moscow.
    stage.mark_sent_pipeline(TARGET, "2026-10-11T22:30:00+00:00")
    from datetime import date
    assert p.serial == (date(2026, 10, 12) - date(1899, 12, 30)).days
    assert stage.readback_pipeline(TARGET, "2026-10-11T22:30:00+00:00")


def test_actual_v2_store_validates_future_row_and_refuses_unresolved_snapshot(tmp_path):
    """Cross-package owner test: real validator + actual immutable v2 store."""
    import hashlib
    import json

    from jobsync_quality.application_state import SubmissionRow, validate_application_log
    from jobsync_quality.full_visible_submission_snapshot import FullVisibleSubmissionSnapshotStore

    payload = {
        "schema_version": 2,
        "target_title": "Synthetic test title",
        "profile": ["Synthetic profile"], "portfolio": ["example.invalid"],
        "skills": ["Synthetic skill"],
        "experience": [
            {"company": f"Synthetic employer {i}",
             "blocks": ["Synthetic supported project work"]}
            for i in range(5)
        ],
        "education": ["Synthetic degree"],
        "courses": ["Synthetic course"],
        "languages": ["Synthetic language"],
    }
    content = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    store = FullVisibleSubmissionSnapshotStore(tmp_path / "snapshots-v2")
    snapshot = store.freeze(
        opportunity_id=TARGET.opportunity_id,
        submission_id="SUB-0040",
        vacancy_id=TARGET.vacancy_id,
        source_fork_fingerprint="sha256:" + "a" * 64,
        master_revision="synthetic-master",
        master_hash="sha256:" + "b" * 64,
        canonical_base_fingerprint="sha256:" + "c" * 64,
        adaptation_spec_id="SYNTHETIC-P7-TEST",
        adaptation_spec_hash="sha256:" + "d" * 64,
        full_visible_payload=payload,
        full_visible_hash="sha256:" + hashlib.sha256(content).hexdigest(),
        frozen_at="2026-10-13T07:00:00Z",
    )

    port = MemoryPort()
    stage = ConnectedP7Sheets(port, snapshot_resolver=store)
    stage.append_confirmed_log(TARGET, "SUB-0040", snapshot.resume_version, COVER)
    assert stage.readback_log(TARGET, "SUB-0040", snapshot.resume_version, COVER)
    validate_application_log(
        [SubmissionRow(*port.log[0])], resume_version_resolver=store,
    )
    assert len(port.requests) == 1

    port2 = MemoryPort()
    stage2 = ConnectedP7Sheets(port2, snapshot_resolver=store)
    with pytest.raises(P7Stop, match="P7_LOG_CANONICAL_PREAPPEND_REJECTED"):
        stage2.append_confirmed_log(TARGET, "SUB-0041", REF, COVER)
    assert port2.requests == []


def test_historical_sub0023_capture_basis_fails_strict_canonical_schema(tmp_path):
    """Historical drift is surfaced; the fixture never edits the live row."""
    from jobsync_quality.application_state import SubmissionRow, validate_application_log
    from jobsync_quality.contracts import QualityContractError

    legacy = SubmissionRow(
        "SUB-0023", "OPP-0064", "2026-10-13",
        "HeadHunter / подтверждённый отклик", REF, COVER,
        "vacancy_id=134674373; no_retry=true",
        "HH_AUTHENTICATED_CONFIRMED", "",
    )
    with pytest.raises(QualityContractError, match="unknown capture_basis"):
        validate_application_log([legacy], resume_version_resolver=FakeResolver())
