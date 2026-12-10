"""Real P7 owner/Google adapter composition against a synthetic GET-only session."""
from __future__ import annotations

from copy import deepcopy
from urllib.parse import unquote

import pytest

from resume_adaptation import semantic_p7_local_sheets_preflight as mod
from resume_adaptation.semantic_p7_google_readonly import (
    P7GoogleReadOnlyError, P7GoogleReadOnlyPort,
)
from resume_adaptation.semantic_sheets_host import SPREADSHEET_ID


class Response:
    status_code = 200

    def __init__(self, values):
        self.values = values

    def json(self):
        return {"values": deepcopy(self.values)}


class GetOnlyGoogleSession:
    def __init__(self, ranges):
        self.ranges = ranges
        self.calls = []

    def get(self, url, *, params, timeout):
        assert url.startswith(
            "https://sheets.googleapis.com/v4/spreadsheets/"
            + SPREADSHEET_ID + "/values/"
        )
        assert timeout == 15.0
        assert params["majorDimension"] == "ROWS"
        a1 = unquote(url.split("/values/", 1)[1])
        self.calls.append((a1, params["valueRenderOption"]))
        return Response(self.ranges[(a1, params["valueRenderOption"])])

    def post(self, *args, **kwargs):
        raise AssertionError("NO SHEETS POST ALLOWED")


def _baseline():
    scan = [[] for _ in range(156)]
    scan[155] = ["OPP-0064"]
    row = [""] * 39
    row[1] = "Компания из текущей таблицы"
    row[2] = "Точная должность из таблицы"
    row[6] = "https://hh.ru/vacancy/134674373"
    row[16] = "История"
    row[20] = "Отклик отправлен"
    row[21] = "13.10.2026"
    row[22] = "Ожидать ответа работодателя (HH SUB-0023)"
    row[24] = "OPP-0064"
    row[38] = "FALSE"
    history = [[] for _ in range(22)]
    history[21] = [
        "SUB-0023", "OPP-0064", "2026-10-13", "HeadHunter / подтверждённый отклик",
        "resume-snapshot:v2:OPP-0064:RSNAP2-" + "a" * 64 + ":sha256:" + "b" * 64,
        "Т" * 650, "vacancy_id=134674373", "HH_AUTHENTICATED_CONFIRMED", "",
    ]
    return {
        ("Pipeline!Y2:Y996", "FORMATTED_VALUE"): scan,
        ("Pipeline!A157:AM157", "FORMATTED_VALUE"): [row],
        ("ApplicationLog!A2:I1000", "FORMATTED_VALUE"): history,
        ("Pipeline!Q157:Q157", "FORMULA"): [['=IF(Y157="","","История")']],
        ("Pipeline!Q157:Q157", "FORMATTED_VALUE"): [["История"]],
    }


def test_real_business_owner_read_only_historical_roundtrip():
    session = GetOnlyGoogleSession(_baseline())
    mod.verify_connected_p7_readonly(P7GoogleReadOnlyPort(session))
    assert ("Pipeline!Y2:Y996", "FORMATTED_VALUE") in session.calls
    assert ("ApplicationLog!A2:I1000", "FORMATTED_VALUE") in session.calls
    assert ("Pipeline!Q157:Q157", "FORMULA") in session.calls
    assert all(a1.startswith(("Pipeline!", "ApplicationLog!")) for a1, _ in session.calls)


@pytest.mark.parametrize("mutation", [
    "opp_missing", "opp_duplicate", "vacancy_changed", "not_sent", "sent_date_changed",
    "historical_log_missing", "historical_log_duplicate", "wrong_sub", "cover_truncated",
    "snapshot_changed", "legacy_basis_changed", "q_formula_changed", "q_effective_changed",
])
def test_historical_state_drift_stops_closed(mutation):
    ranges = _baseline()
    scan = ranges[("Pipeline!Y2:Y996", "FORMATTED_VALUE")]
    row = ranges[("Pipeline!A157:AM157", "FORMATTED_VALUE")][0]
    log = ranges[("ApplicationLog!A2:I1000", "FORMATTED_VALUE")]
    if mutation == "opp_missing":
        scan[155] = []
    elif mutation == "opp_duplicate":
        scan[0] = ["OPP-0064"]
    elif mutation == "vacancy_changed":
        row[6] = "https://hh.ru/vacancy/999999999"
    elif mutation == "not_sent":
        row[20] = "К отклику"
    elif mutation == "sent_date_changed":
        row[21] = "14.10.2026"
    elif mutation == "historical_log_missing":
        log[21] = []
    elif mutation == "historical_log_duplicate":
        log[0] = ["SUB-0023", "OPP-9999"]
    elif mutation == "wrong_sub":
        log[21][0] = "SUB-0024"
    elif mutation == "cover_truncated":
        log[21][5] = "Т" * 649
    elif mutation == "snapshot_changed":
        log[21][4] = "resume-snapshot:v2:OPP-9999:changed"
    elif mutation == "legacy_basis_changed":
        log[21][7] = "CONFIRMED_EXACT"
    elif mutation == "q_formula_changed":
        ranges[("Pipeline!Q157:Q157", "FORMULA")] = [["=" + "1+1"]]
    elif mutation == "q_effective_changed":
        ranges[("Pipeline!Q157:Q157", "FORMATTED_VALUE")] = [["Готова"]]
    with pytest.raises(mod.LocalP7SheetsPreflightError, match=r"P7_LOCAL_"):
        mod.verify_connected_p7_readonly(P7GoogleReadOnlyPort(GetOnlyGoogleSession(ranges)))


def test_write_method_always_denies_even_with_write_scoped_oauth():
    port = P7GoogleReadOnlyPort(GetOnlyGoogleSession(_baseline()))
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_PRODUCTION_WRITES_NOT_AUTHORIZED"):
        port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=[{"updateCells": {}}])


def test_unexpected_get_failure_is_sanitized():
    session = GetOnlyGoogleSession(_baseline())
    session.ranges.pop(("Pipeline!Y2:Y996", "FORMATTED_VALUE"))
    with pytest.raises(mod.LocalP7SheetsPreflightError, match="P7_LOCAL_CONNECTED_SHEETS_READ_FAILED"):
        mod.verify_connected_p7_readonly(P7GoogleReadOnlyPort(session))


def test_cli_uses_saved_session_without_browser_or_write(monkeypatch, tmp_path, capsys):
    session = GetOnlyGoogleSession(_baseline())
    monkeypatch.setattr(mod, "_private_state_dir", lambda: tmp_path)
    monkeypatch.setattr(mod, "verified_session", lambda **kwargs: (session, None, None))
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "P7_LOCAL_CONNECTED_P7_SHEETS_READONLY_PASS" in out
    assert "P7_LOCAL_GOOGLE_WRITES_DISABLED" in out
    assert "P7_NO_HH_SUBMIT" in out


def test_cli_failure_will_not_show_secret_or_readback(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(mod, "_private_state_dir", lambda: tmp_path)

    def fail(**kwargs):
        raise mod.P7DesktopOAuthError("P7_GOOGLE_DESKTOP_TOKEN_MISSING")

    monkeypatch.setattr(mod, "verified_session", fail)
    assert mod.main() == 2
    captured = capsys.readouterr()
    assert "P7_GOOGLE_DESKTOP_TOKEN_MISSING" in captured.err
    assert "P7_LOCAL_CONNECTED_P7_SHEETS_READONLY_PASS" not in captured.out
