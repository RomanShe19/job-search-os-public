"""No Google network calls, tokens, or HH dispatch in these tests."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from resume_adaptation.semantic_p7_google_readonly import (
    P7GoogleReadOnlyError, P7GoogleReadOnlyPort, probe_existing_user_adc,
)
from resume_adaptation.semantic_sheets_host import SPREADSHEET_ID


class Session:
    def __init__(self, status=200, values=None, *, error=None):
        self.calls = []
        self.status, self.values, self.error = status, values, error

    def get(self, url, *, params, timeout):
        self.calls.append((url, params, timeout))
        if self.error:
            raise self.error
        return SimpleNamespace(status_code=self.status,
                               json=lambda: {"values": self.values if self.values is not None else []})


def read(port, target="Pipeline!Y157:Y157", workbook=SPREADSHEET_ID, render="FORMATTED_VALUE"):
    return port.read(spreadsheet_id=workbook, range_a1=target, value_render_option=render)


def test_actual_sheets_get_url_and_render_option():
    s = Session(values=[["OPP-0064"]])
    assert read(P7GoogleReadOnlyPort(s)) == [["OPP-0064"]]
    assert s.calls == [(
        f"https://sheets.googleapis.com/v4/spreadsheets/{SPREADSHEET_ID}/values/"
        "Pipeline%21Y157%3AY157",
        {"valueRenderOption": "FORMATTED_VALUE", "majorDimension": "ROWS"}, 15.0,
    )]


@pytest.mark.parametrize("target", [
    "Pipeline!A2:AM2", "Pipeline!Y2:Y996", "Pipeline!Q157:Q157",
    "Pipeline!U157:W157", "Pipeline!V157:V157",
    "ApplicationLog!A2:I1000", "ApplicationLog!A23:I23",
])
def test_supported_exact_a1_read_surfaces(target):
    s = Session()
    assert read(P7GoogleReadOnlyPort(s), target) == []
    assert len(s.calls) == 1


@pytest.mark.parametrize("target", [
    "Other!A1:B2", "Pipeline!AN2:AN2", "Pipeline!A1:A1001",
    "ApplicationLog!J1:J1", "Pipeline!A1:A1;destroy", "Pipeline!A2:Q1",
    "Pipeline!a2:A3", "Pipeline!A0:A2", "Pipeline!A1000:A1001",
    "ApplicationLog!A1:AM1", "Pipeline!Q157", "Pipeline!A2:A2?valueRenderOption=FORMULA",
])
def test_bad_ranges_are_rejected_before_http(target):
    s = Session()
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_RANGE_FORBIDDEN"):
        read(P7GoogleReadOnlyPort(s), target)
    assert not s.calls


def test_wrong_spreadsheet_id_refused_without_http():
    s = Session()
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_WORKBOOK_OUTSIDE_SCOPE"):
        read(P7GoogleReadOnlyPort(s), workbook="OTHER")
    assert s.calls == []


def test_unrecognized_render_refused():
    s = Session()
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_RENDER_FORBIDDEN"):
        read(P7GoogleReadOnlyPort(s), render="FORMULA&evil=1")
    assert s.calls == []


def test_read_http_denied_no_body_leaked():
    s = Session(status=403)
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_AUTH_OR_SCOPE_DENIED"):
        read(P7GoogleReadOnlyPort(s))
    assert len(s.calls) == 1


def test_read_500_no_retry():
    s = Session(status=500)
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_READ_HTTP_FAILED"):
        read(P7GoogleReadOnlyPort(s))
    assert len(s.calls) == 1


def test_read_network_fail_does_not_log_secrets_or_retry():
    s = Session(error=OSError("Sensitive server message"))
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_READ_TRANSPORT_FAILED") as raised:
        read(P7GoogleReadOnlyPort(s))
    assert "Sensitive" not in str(raised.value)
    assert len(s.calls) == 1


@pytest.mark.parametrize("data", [["not-row"], [[None]], {"not": "matrix"}])
def test_malformed_values_rejected(data):
    s = Session(values=data)
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_READ_RESULT_INVALID"):
        read(P7GoogleReadOnlyPort(s))


def test_batch_update_is_unconditionally_forbidden_without_http():
    s = Session()
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_PRODUCTION_WRITES_NOT_AUTHORIZED"):
        P7GoogleReadOnlyPort(s).batch_update(
            spreadsheet_id=SPREADSHEET_ID,
            requests=[{"appendCells": {"sheetId": 1621650586}}],
        )
    assert s.calls == []


def test_safe_readonly_probe(monkeypatch, capsys):
    rows = {
        "Pipeline!Y157:Y157": [["OPP-0064"]],
        "Pipeline!U157:W157": [["Отклик отправлен", "13.10.2026", "Ожидание"]],
        "Pipeline!Q157:Q157": [["=IF(Y157=\"\",\"\",\"История\")"]],
        "ApplicationLog!A23:I23": [["SUB-0023", "OPP-0064"]],
    }
    class ProbeSession:
        def get(self, url, *, params, timeout):
            key = url.split("/values/")[1].replace("%21", "!").replace("%3A", ":")
            return SimpleNamespace(status_code=200, json=lambda: {"values": rows[key]})
    monkeypatch.setattr(
        "resume_adaptation.semantic_p7_google_readonly.existing_user_adc_session",
        lambda: ProbeSession(),
    )
    probe_existing_user_adc()
    output = capsys.readouterr().out
    assert "P7_GOOGLE_EXISTING_USER_ADC_READONLY_PASS" in output
    assert "P7_GOOGLE_PRODUCTION_WRITES_DISABLED" in output
    assert "SUB-0023" not in output


def test_historical_probe_mismatch_is_not_auth_success(monkeypatch):
    monkeypatch.setattr(
        "resume_adaptation.semantic_p7_google_readonly.existing_user_adc_session",
        lambda: Session(values=[["other"]]),
    )
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_HISTORICAL_READBACK_MISMATCH"):
        probe_existing_user_adc()
