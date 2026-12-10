"""Execute the production observer against the proven two-input/card topology."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("defect", ["none", "missing", "duplicate", "two_selected", "missing_opener"])
def test_production_magritte_observer(defect: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for production JS DOM regression")
    source = (Path(__file__).resolve().parents[2] / "hh_retrieval" /
              "browser_extension/phase15_native/application_content.js").read_text(encoding="utf-8")
    start = source.index("async function awaitExactVacancyResumePopup(")
    end = source.index("\nasync function inspectForm(", start)
    inspect_start = source.index("async function inspectVacancyPopupReadOnly(")
    inspect_end = source.index("\nasync function prepareVacancyPopup(", inspect_start)
    support_start = source.index("function visibleVacancyResumeDetailControls(")
    support_end = source.index("\nasync function awaitExactVacancyResumePopup(", support_start)
    cards_start = source.index("function boundedResumeCards(")
    cards_end = source.index("\nfunction visibleResumePopup(", cards_start)
    prelude = r"""
const assert = require("node:assert/strict");
class Element {
  getAttribute() { return null; }
  closest() { return this.card || null; }
}
class HTMLInputElement extends Element {
  constructor(checked) { super(); this.checked = checked; this.type = "radio"; }
}
class HTMLButtonElement extends Element {}
const visible = () => true;
const sleep = async () => {};
const requireVacancyPageRoute = () => {};
const window = {location:{href:"https://hh.ru/vacancy/136978941"}};
const popupDomStructureDiagnostic = () => ({});
let clicks = 0;
const cells = Array.from({length:16}, (_, i) => {
  const input = new HTMLInputElement(i === 0);
  const title = {textContent:"Family " + i};
  const icon = {};
  const container = {
    children:[input, {}, {}],
    querySelectorAll:() => [icon]
  };
  const cell = new Element();
  cell.querySelectorAll = selector =>
    selector.includes("radio-container") ? [container] :
    selector.includes("resume-title") ? [title] :
    selector === '[data-qa="radio"]' ? [icon] : [];
  cell.input = input; cell.container = container;
  input.card = cell;
  return cell;
});
const dialog = {
  querySelector:() => cells[0],
  querySelectorAll:selector => selector === 'label[data-qa="cell"]' ? cells :
    selector.includes('input[type="radio"]') ? cells.map(c => c.input) : [],
  contains:() => true
};
let popupPresent = true;
const visibleResumePopup = () => popupPresent ? [dialog] : [];
const document = {body:{innerText:"Вакансия в архиве"}, querySelectorAll:() => []};
"""
    scenarios = {
        "none": "",
        "missing": "cells[3].container.children = [];",
        "duplicate": "cells[3].container.children = [cells[0].input];",
        "two_selected": "cells[3].input.checked = true;",
        "missing_opener": "popupPresent = false;",
    }
    assertions = r"""
(async () => {
  if (DEFECT === "two_selected") {
    await assert.rejects(inspectVacancyPopupReadOnly("136978941"),
                         /APP_POPUP_MAGRITTE_SELECTION_UNPROVEN_2/);
  } else {
    const result = await inspectVacancyPopupReadOnly("136978941");
    assert.equal(result.application_submits, 0);
    assert.equal(result.exact_resume_id_verified, false);
    if (DEFECT === "none") {
      assert.equal(result.state, "VACANCY_POPUP_CHOOSER_OBSERVED");
      assert.equal(result.resume_option_count, 16);
      assert.equal(result.selected_radio_count, 1);
      assert.equal(result.observation_scope, "HH_MAGRITTE_RESUME_CARDS");
    } else {
      assert.equal(result.state, "VACANCY_POPUP_DOM_UNVERIFIED");
      assert.equal(result.resume_option_count, 0);
      if (DEFECT === "missing_opener") {
        assert.equal(result.dom_diagnostic.page_probe.archived_text_present, 1);
        assert.equal(result.dom_diagnostic.page_probe.main_qa_count, 0);
      }
    }
  }
  assert.equal(clicks, 0);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    script = prelude + source[cards_start:cards_end] + source[support_start:support_end] + source[start:end] + source[inspect_start:inspect_end] + scenarios[defect]
    script += assertions.replace("DEFECT", repr(defect))
    result = subprocess.run([node, "-"], input=script, text=True,
                            capture_output=True, timeout=15, check=False)
    assert result.returncode == 0, result.stderr


def test_production_archive_marker_and_challenge_precedence() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required")
    source = (Path(__file__).resolve().parents[2] / "hh_retrieval" /
              "browser_extension/phase15_native/application_content.js").read_text(encoding="utf-8")
    start = source.index("function requireVacancyPageRoute(")
    end = source.index("\nfunction visibleResumePopup(", start)
    script = r"""
const assert = require("node:assert/strict");
const VACANCY_ID = /^[1-9][0-9]{5,15}$/;
const window = {location:{href:"https://hh.ru/vacancy/137057181"}};
const visible = n => n.shown;
let markers = [];
const document = {body:{innerText:"Вакансия в архиве"},
                  querySelectorAll:() => markers};
""" + source[start:end] + r"""
// Text without the actual marker is not terminal proof.
requireVacancyPageRoute("137057181");
markers = [{shown:false}];
requireVacancyPageRoute("137057181");
markers = [{shown:true}];
assert.throws(() => requireVacancyPageRoute("137057181"), /APP_POPUP_VACANCY_ARCHIVED/);
markers.push({shown:true});
assert.throws(() => requireVacancyPageRoute("137057181"), /APP_POPUP_ARCHIVE_MARKER_AMBIGUOUS/);
document.body.innerText = "Подтвердите, что вы не робот";
assert.throws(() => requireVacancyPageRoute("137057181"), /APP_FORM_CHALLENGE/);
assert.throws(() => requireVacancyPageRoute("134674373"), /APP_POPUP_VACANCY_ROUTE_INVALID/);
"""
    result = subprocess.run([node, "-"], input=script, text=True, capture_output=True,
                            timeout=15, check=False)
    assert result.returncode == 0, result.stderr
