"""Prove production MAIN bridge permits observation only on vacancy popups."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_popup_state_route_never_allows_selection() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for production route regression")
    path = (Path(__file__).resolve().parents[2] / "hh_retrieval" /
            "browser_extension/phase15_native/application_state_bridge.js")
    source = path.read_text(encoding="utf-8")
    start = source.index("    function appStateRoute(")
    end = source.index("\n    function appStateEntries(", start)
    code = r"""
const assert = require("node:assert/strict");
const APP_STATE_VACANCY_ID = /^[1-9][0-9]{5,15}$/;
const window = {location: {href: "https://hh.ru/vacancy/134674373"}};
""" + source[start:end] + r"""
assert.equal(appStateRoute("observe"), "134674373");
assert.equal(appStateRoute("select"), "134674373");
for (const action of ["prove", "invalid"]) {
  assert.throws(() => appStateRoute(action), /APP_FORM_ROUTE_MISMATCH/);
}
for (const url of ["http://hh.ru/vacancy/134674373",
 "https://other.ru/vacancy/134674373", "https://hh.ru/vacancy/134674373?x=1",
 "https://hh.ru/vacancy/134674373#x", "https://hh.ru/vacancy/1"]) {
  window.location.href = url;
  assert.throws(() => appStateRoute("observe"), /APP_FORM_ROUTE_MISMATCH/);
  assert.throws(() => appStateRoute("select"), /APP_FORM_ROUTE_MISMATCH/);
}
window.location.href = "https://hh.ru/applicant/vacancy_response?vacancyId=134674373";
for (const action of ["observe", "select", "prove"]) {
  assert.equal(appStateRoute(action), "134674373");
}
"""
    result = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
