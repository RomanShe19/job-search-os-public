"""Offline synthetic test only: zero OAuth, zero real Google calls, zero HH."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from resume_adaptation.semantic_p7_google_write_transport import P7GoogleWriteError
from resume_adaptation.semantic_p7_local_receipt_bound_port import P7LocalReceiptBoundPort
from resume_adaptation.semantic_sheets_host import SPREADSHEET_ID

from test_semantic_p7_google_write_transport import (
    confirmed_log, prepare, sent,
)


class Result:
    status_code = 200

    def __init__(self, value):
        self.value = value

    def json(self):
        return deepcopy(self.value)


class FakeGoogle:
    def __init__(self):
        self.posts = []
        self.log = []
        self.failure = False

    def post(self, url, *, json, timeout):
        self.posts.append(deepcopy(json))
        if self.failure:
            raise TimeoutError("SECRET SHOULD NEVER APPEAR")
        return Result({"replies": [{} for _ in json["requests"]]})

    def get(self, url, *, params, timeout):
        return Result({"values": deepcopy(self.log)})


@dataclass(frozen=True)
class Target:
    opportunity_id: str = "OPP-9999"
    vacancy_id: str = "134674373"
    company: str = "Test Company"
    vacancy_title: str = "Test Role"


class FakeSheets:
    def __init__(self):
        self._pending_log = {}
        self.readback_ok = True
        self.row = 16
        self.same_target = True
        self.readback_calls = 0

    def readback_log(self, target, sub, ref, cover):
        self.readback_calls += 1
        return self.readback_ok

    def _locate(self, opp):
        return self.row, ["a"]

    def _exact_target(self, row, target):
        return self.same_target


class FakeOwner:
    def __init__(self):
        self.sheets = FakeSheets()
        self._confirmed_native = {}
        self._proof = {}

    def confirm(self):
        values = [item["userEnteredValue"]["stringValue"]
                  for item in confirmed_log()[0]["appendCells"]["rows"][0]["values"]]
        target = Target()
        self._confirmed_native[target.opportunity_id] = (
            target, values[0], values[4],
            "sha256:" + __import__("hashlib").sha256(values[5].encode()).hexdigest(),
        )
        self._proof[target.opportunity_id] = SimpleNamespace(
            opportunity_id=target.opportunity_id, vacancy_id=target.vacancy_id,
            company=target.company, vacancy_title=target.vacancy_title,
            cover_sha256=self._confirmed_native[target.opportunity_id][3],
        )
        return values


def create(*, confirmed=False):
    google = FakeGoogle()
    owner = FakeOwner()
    port = P7LocalReceiptBoundPort(google)
    port.bind_native_owner(owner)
    values = owner.confirm() if confirmed else None
    return port, owner, google, values


def batch(port, requests):
    return port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=requests)


def test_no_owner_or_native_receipt_never_posts():
    google = FakeGoogle()
    port = P7LocalReceiptBoundPort(google)
    with pytest.raises(P7GoogleWriteError, match="NATIVE_RECEIPT_REQUIRED"):
        batch(port, confirmed_log())
    assert not google.posts
    port, owner, google, _ = create()
    with pytest.raises(P7GoogleWriteError, match="NATIVE_RECEIPT_REQUIRED"):
        batch(port, confirmed_log())
    assert not google.posts


def test_no_prepare_write_even_with_confirmed_receipt():
    port, owner, google, _ = create(confirmed=True)
    with pytest.raises(P7GoogleWriteError, match="PREPARE_NOT_AUTHORIZED"):
        batch(port, prepare())
    assert not google.posts


@pytest.mark.parametrize("drift", ["opp", "sub", "ref", "hash", "proof", "vacancy", "company"])
def test_native_receipt_scope_is_exact(drift):
    port, owner, google, _ = create(confirmed=True)
    if drift == "opp":
        target = Target(opportunity_id="OPP-9988")
        old = owner._confirmed_native.pop("OPP-9999")
        owner._confirmed_native["OPP-9999"] = (target, *old[1:])
    if drift == "sub":
        target, _, ref, digest = owner._confirmed_native["OPP-9999"]
        owner._confirmed_native["OPP-9999"] = (target, "SUB-8888", ref, digest)
    if drift == "ref":
        target, sub, _, digest = owner._confirmed_native["OPP-9999"]
        owner._confirmed_native["OPP-9999"] = (target, sub, "other", digest)
    if drift == "hash":
        target, sub, ref, _ = owner._confirmed_native["OPP-9999"]
        owner._confirmed_native["OPP-9999"] = (target, sub, ref, "sha256:" + "f" * 64)
    if drift == "proof":
        owner._proof.clear()
    if drift == "company":
        owner._proof["OPP-9999"].company = "Other Corp"
    if drift == "vacancy":
        target = Target(vacancy_id="7654321")
        old = owner._confirmed_native["OPP-9999"]
        owner._confirmed_native["OPP-9999"] = (target, *old[1:])
    with pytest.raises(P7GoogleWriteError):
        batch(port, confirmed_log())
    assert not google.posts


def test_bind_twice_denied():
    port, owner, google, _ = create()
    with pytest.raises(P7GoogleWriteError, match="ALREADY_BOUND"):
        port.bind_native_owner(owner)
    assert not google.posts


def test_log_then_readback_then_sent_single_item():
    port, owner, google, values = create(confirmed=True)
    result = batch(port, confirmed_log())
    assert len(result["replies"]) == 1
    with pytest.raises(P7GoogleWriteError, match="SENT_LOG_NOT_CONFIRMED"):
        batch(port, sent())
    owner.sheets._pending_log["OPP-9999"] = tuple(values)
    with pytest.raises(P7GoogleWriteError, match="SENT_READBACK_NOT_PROVEN"):
        batch(port, sent())
    google.log = [values]
    port.read(spreadsheet_id=SPREADSHEET_ID,
              range_a1="ApplicationLog!A2:I1000", value_render_option="FORMATTED_VALUE")
    assert len(batch(port, sent())["replies"]) == 1
    assert len(google.posts) == 2
    assert owner.sheets.readback_calls > 0
    with pytest.raises(P7GoogleWriteError):
        batch(port, sent())
    assert len(google.posts) == 2


@pytest.mark.parametrize("drift", ["readback", "row", "identity", "date", "sub"])
def test_log_to_pipeline_drift_blocks_before_http_post(drift):
    port, owner, google, values = create(confirmed=True)
    batch(port, confirmed_log())
    owner.sheets._pending_log["OPP-9999"] = tuple(values)
    google.log = [values]
    port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="ApplicationLog!A2:I1000",
              value_render_option="FORMATTED_VALUE")
    req = sent()
    if drift == "readback":
        owner.sheets.readback_ok = False
    elif drift == "row":
        owner.sheets.row = 18
    elif drift == "identity":
        owner.sheets.same_target = False
    elif drift == "date":
        req[0]["updateCells"]["rows"][0]["values"][1]["userEnteredValue"]["numberValue"] = 46309
    elif drift == "sub":
        req = sent(sub="SUB-8888")
    with pytest.raises(P7GoogleWriteError):
        batch(port, req)
    assert len(google.posts) == 1


def test_uncertain_post_never_retries():
    port, owner, google, _ = create(confirmed=True)
    google.failure = True
    with pytest.raises(P7GoogleWriteError, match="OUTCOME_UNKNOWN") as err:
        batch(port, confirmed_log())
    assert "SECRET" not in str(err.value)
    with pytest.raises(P7GoogleWriteError, match="AMBIGUOUS_WRITE_STOP"):
        batch(port, confirmed_log())
    assert len(google.posts) == 1


def test_wrong_workbook_and_historical_opp_never_post():
    port, owner, google, _ = create(confirmed=True)
    with pytest.raises(P7GoogleWriteError, match="WORKBOOK_OUTSIDE_SCOPE"):
        port.batch_update(spreadsheet_id="other", requests=confirmed_log())
    with pytest.raises(P7GoogleWriteError):
        batch(port, confirmed_log(opp="OPP-0064", sub="SUB-0023"))
    assert not google.posts
