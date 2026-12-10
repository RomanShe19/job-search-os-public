from __future__ import annotations

from copy import deepcopy

import pytest

from resume_adaptation.issue147_intake_executor import (
    APPLICATION_LOG_HEADERS,
    ApprovedIntake,
    IntakeExecutorError,
    Issue147IntakeExecutor,
    PIPELINE_HEADERS,
)
from resume_adaptation.issue147_intake_plan import IntakeProposal
from resume_adaptation.semantic_sheets_host import PIPELINE_SHEET_ID, SPREADSHEET_ID


HEADERS = list(PIPELINE_HEADERS)
LOG_HEADER = list(APPLICATION_LOG_HEADERS)
SMOKE = [["PASS"] + [""] * 15 for _ in range(10)]


def approved(opp="OPP-0099", vacancy="123456789"):
    proposal = IntakeProposal(
        batch_id="BATCH-147-01", opportunity_id=opp, company="Synthetic LLC",
        title="Synthetic Engineer", exact_hh_url=f"https://hh.ru/vacancy/{vacancy}",
        vacancy_id=vacancy, checked_date="2026-10-16", geography="Москва",
        wfr_status="Подтверждено", fit="STRETCH", priority="P2", track="Engineering",
        adaptation="Лёгкая", next_action="Review sourced evidence", notes="Synthetic evidence",
        discovery_date="2026-10-15", source_scope="SOURCE_SPECIFIC/HH",
        source_sha256="sha256:" + "a" * 64, review_binding="synthetic-reviewed-source",
    )
    evidence = {"approved": True, "decision": "STRETCH", "vacancy_id": vacancy,
               "source_sha256": proposal.source_sha256, "fit": "STRETCH",
               "wfr_status": "Подтверждено", "critical_unknown": False}
    return ApprovedIntake(proposal, evidence)


class MemorySheets:
    def __init__(self):
        self.rows: list[list[object]] = [[""] * 40 for _ in range(999)]
        self.rows[0] = HEADERS[:]
        for rownum, row in enumerate(self.rows[1:], start=2):
            row[16] = f'=IF(Y{rownum}="","","Готова")'

        self.log: list[list[object]] = [LOG_HEADER[:]]
        self.smoke = deepcopy(SMOKE)
        self.writes = []

        self.raise_after_write = False
        self.corrupt_readback = False
        self.reads = []
        self.pipeline_scans = 0
        self.mutate_on_fresh_scan = False
        self.replayed_receipt = None

    def read(self, *, spreadsheet_id, range_a1, value_render_option):
        assert spreadsheet_id == SPREADSHEET_ID
        self.reads.append(range_a1)
        tab, cells = range_a1.split("!")
        if tab == "Pipeline":
            if cells == "A1:AN1":
                return [self.rows[0][:]]
            if cells.startswith("A2:AN") and cells != "A2:AN2":
                self.pipeline_scans += 1
                if self.mutate_on_fresh_scan and self.pipeline_scans == 2:
                    self.rows[2][1] = "concurrent"
                end = int(cells.split(":AN")[1])
                return [r[:] for r in self.rows[1:end]]
            import re
            match = re.fullmatch(r"([A-Z]+)(\d+):([A-Z]+)(\d+)", cells)
            assert match
            c1, r1, c2, r2 = match.groups()
            def col(s):
                result = 0
                for x in s:
                    result = result * 26 + ord(x) - 64
                return result - 1
            row = self.rows[int(r1) - 1]
            vals = row[col(c1):col(c2) + 1]
            if value_render_option == "FORMULA":
                vals = [self.rows[int(r1) - 1][x] for x in range(col(c1), col(c2) + 1)]
            else:
                vals = [self.rows[int(r1) - 1][x] for x in range(col(c1), col(c2) + 1)]
                vals = ["" if isinstance(v, str) and v.startswith("=") else v for v in vals]
                vals = [False if v is False else v for v in vals]
            if self.corrupt_readback and int(r1) >= 2:
                if self.writes:
                    vals = list(vals)
                    if col(c1) <= 24 <= col(c2):
                        vals[24 - col(c1)] = "PROVIDER_RETURNED_DIFFERENT_TYPED_VALUE"
                    elif col(c1) <= 38 <= col(c2):
                        vals[38 - col(c1)] = "PROVIDER_RETURNED_DIFFERENT_TYPED_VALUE"
            return [vals]
        if tab == "ApplicationLog":
            return [r[:] for r in self.log]
        if tab == "SmokeTest v2.1":
            return deepcopy(self.smoke)
        raise AssertionError(range_a1)

    def batch_update(self, *, spreadsheet_id, requests):
        assert spreadsheet_id == SPREADSHEET_ID
        self.writes.append(deepcopy(requests))
        if not requests and self.replayed_receipt is not None:
            return deepcopy(self.replayed_receipt)

        for req in requests:
            u = req["updateCells"]
            assert u["range"]["sheetId"] == PIPELINE_SHEET_ID
            r, c = u["range"]["startRowIndex"], u["range"]["startColumnIndex"]
            value = u["rows"][0]["values"][0]["userEnteredValue"]
            self.rows[r][c] = value.get("boolValue", value.get("stringValue"))
        if self.raise_after_write:
            raise TimeoutError("ambiguous provider outcome")
        return {"replies": [{} for _ in requests]}


def executor(port, **kwargs):
    return Issue147IntakeExecutor(port, accepted_single_writer=True, **kwargs)


def test_new_opportunity_exact_vacancy_identity_and_scope():
    port = MemorySheets()
    receipt = executor(port).execute([approved()])
    assert receipt.state == "VERIFIED_WRITE"
    assert receipt.opportunity_ids == ("OPP-0099",)
    assert port.rows[1][24] == "OPP-0099"
    assert port.rows[1][6] == "https://hh.ru/vacancy/123456789"
    assert "OPP-0099"[4:] != "123456789"
    cols = {r["updateCells"]["range"]["startColumnIndex"] for r in port.writes[0]}
    assert cols == {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
                    17, 20, 22, 23, 24, 25, 29, 38, 39}
    assert cols.isdisjoint({16, 18, 19, 21, 26, 27, 28, *range(30, 38)})
    assert port.rows[1][16] == "=IF(Y2=\"\",\"\",\"Готова\")"
    assert port.rows[1][18:20] == ["", ""]
    assert all("ApplicationLog!" not in str(r) for r in port.writes)
    assert "ApplicationLog!A1:I1000" in port.reads


def test_duplicate_opportunity_and_hh_history_block_without_write():
    port = MemorySheets()
    port.rows[1][24] = "OPP-0099"
    with pytest.raises(IntakeExecutorError, match="DUPLICATE_OPPORTUNITY"):
        executor(port).execute([approved()])
    assert not port.writes
    port = MemorySheets()
    port.log.append(["SUB-9999", "OPP-0099"] + [""] * 7)
    with pytest.raises(IntakeExecutorError, match="HISTORICAL_OPPORTUNITY"):
        executor(port).execute([approved()])
    assert not port.writes


def test_duplicate_hh_identity_blocks_independent_of_opp_id():
    port = MemorySheets()
    port.rows[1][6] = "https://hh.ru/vacancy/123456789"
    with pytest.raises(IntakeExecutorError, match="DUPLICATE_HH"):
        executor(port).execute([approved("OPP-0100")])
    assert not port.writes


def test_target_with_any_user_value_or_unavailable_formula_is_not_used():
    port = MemorySheets()
    port.rows[1][0] = "user-owned"
    with pytest.raises(IntakeExecutorError):
        executor(port, max_row=2).execute([approved()])
    assert not port.writes


def test_upstream_evidence_is_mandatory_and_bound():
    port = MemorySheets()
    item = approved()
    with pytest.raises(IntakeExecutorError, match="UPSTREAM_APPROVED"):
        executor(port).execute([ApprovedIntake(item.proposal, {} )])
    evidence = dict(item.evidence, vacancy_id="different")
    with pytest.raises(IntakeExecutorError, match="UPSTREAM_APPROVED"):
        executor(port).execute([ApprovedIntake(item.proposal, evidence)])
    assert not port.writes


def test_uncertain_write_is_not_retried():
    port = MemorySheets()
    port.raise_after_write = True
    run = executor(port)
    with pytest.raises(IntakeExecutorError, match="OUTCOME_UNKNOWN"):
        run.execute([approved()])
    assert len(port.writes) == 1
    with pytest.raises(IntakeExecutorError, match="RECONCILIATION"):
        run.execute([approved()])
    assert len(port.writes) == 1


def test_readback_mismatch_stops_after_one_write():
    port = MemorySheets()
    port.corrupt_readback = True
    with pytest.raises(IntakeExecutorError, match="RECONCILE_REQUIRED"):
        executor(port).execute([approved()])
    assert len(port.writes) == 1


def test_single_writer_required_and_stale_snapshot_stops():
    with pytest.raises(IntakeExecutorError, match="SINGLE_WRITER"):
        Issue147IntakeExecutor(MemorySheets())
    port = MemorySheets()
    port.mutate_on_fresh_scan = True
    with pytest.raises(IntakeExecutorError, match="STALE_SNAPSHOT"):
        executor(port).execute([approved()])
    assert not port.writes


@pytest.mark.parametrize("changed", ["target", "formula", "application_log"])
def test_drift_in_last_prewrite_reads_prevents_every_write(changed):
    class DriftingPort(MemorySheets):
        def read(self, **kwargs):
            if kwargs["range_a1"] == "Pipeline!A2:AN2" and kwargs["value_render_option"] == "FORMULA":
                if changed == "target":
                    self.rows[1][1] = "Human-owned edit"
                elif changed == "formula":
                    self.rows[1][16] = "=FALSE()"
                else:
                    self.log.append(["SUB-0001", "OPP-0099"])
            return super().read(**kwargs)

    port = DriftingPort()
    with pytest.raises(IntakeExecutorError, match="STALE_SNAPSHOT_BEFORE_WRITE"):
        executor(port).execute([approved()])
    assert port.writes == []


@pytest.mark.parametrize("failure", ["read_error", "target_drift", "other_row_drift"])
def test_interrupted_or_drifted_postwrite_baseline_blocks_next_item(failure):
    class DriftingPort(MemorySheets):
        def read(self, **kwargs):
            accepting_first_write = (
                self.writes and self.pipeline_scans == 2 and kwargs["range_a1"] == "Pipeline!A2:AN1000"
            )
            if accepting_first_write:
                if failure == "read_error":
                    raise TimeoutError("baseline read timed out")
                if failure == "target_drift":
                    self.rows[1][1] = "Changed after verified readback"
                else:
                    self.rows[3][24] = "OPP-0100"
            return super().read(**kwargs)

    port = DriftingPort()
    run = executor(port)
    with pytest.raises(IntakeExecutorError, match="READBACK_BASELINE_UNCONFIRMED_RECONCILE_REQUIRED"):
        run.execute([approved(), approved("OPP-0100", "987654321")])
    assert len(port.writes) == 1
    with pytest.raises(IntakeExecutorError, match="UNCERTAIN_PRIOR_WRITE_RECONCILIATION_REQUIRED"):
        run.execute([approved("OPP-0101", "123456790")])
    assert len(port.writes) == 1


def test_no_ready_authority_or_history_cells_in_payload():
    port = MemorySheets()
    executor(port).execute([approved()])
    assert port.rows[1][16] == "=IF(Y2=\"\",\"\",\"Готова\")"
    assert port.rows[1][20] == "К отклику"
    assert all("ApplicationLog" not in str(request) for request in port.writes)
    assert len(PIPELINE_HEADERS) > 0


def test_typed_false_readback_trailing_blank_an_and_formula_cache():
    port = MemorySheets()
    port.rows[1][39] = ""
    receipt = executor(port).execute([approved()])
    assert receipt.target_values[0]
    assert port.rows[1][16].startswith("=")
    assert port.rows[1][38] is False


def test_template_false_am_is_blank_like_and_preserved_on_verified_write():
    port = MemorySheets()
    for row in port.rows[1:]:
        row[38] = False
    receipt = executor(port, max_row=3).execute([approved()])
    assert receipt.rows == (2,)
    assert port.rows[1][38] is False
    assert port.rows[1][16] == '=IF(Y2="","","Готова")'
    assert port.rows[2][38] is False


@pytest.mark.parametrize("column,value", [(38, True), (38, "FALSE"), (38, 0),
                                            (18, False), (19, False), (30, False)])
def test_non_default_false_or_other_am_values_keep_row_occupied(column, value):
    port = MemorySheets()
    port.rows[1][column] = value
    with pytest.raises(IntakeExecutorError, match="NO_BLANK"):
        executor(port, max_row=2).execute([approved()])
    assert not port.writes


def test_protected_history_orphan_row_cannot_be_reused():
    port = MemorySheets()
    port.rows[1][30] = "historical marker"
    with pytest.raises(IntakeExecutorError, match="NO_BLANK"):
        executor(port, max_row=2).execute([approved()])
    assert not port.writes


def test_two_item_batch_has_accepted_baseline_between_writes():
    port = MemorySheets()
    receipt = executor(port).execute([approved(), approved("OPP-0100", "987654321")])
    assert receipt.rows == (2, 3)
    assert len(port.writes) == 2
    # Initial snapshot, two pre-write snapshots, and one accepted snapshot per write.
    assert port.pipeline_scans == 5


def test_exact_positive_replay_receipt_is_required_for_no_change():
    port = MemorySheets()
    receipt = executor(port).execute([approved()])
    assert receipt.state == "VERIFIED_WRITE"
    # A prior caller receipt alone is not proof of current Sheet state.
    port.replayed_receipt = receipt
    with pytest.raises(IntakeExecutorError):
        executor(port).execute([approved()])
