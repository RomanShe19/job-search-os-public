"""Adversarial execution of production popup preparation; never click submit."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("defect", ["none", "wrong_id", "drift", "bad_cover", "duplicate", "absent"])
def test_production_popup_prepare(defect: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for production JS regression")
    path = (Path(__file__).resolve().parents[2] / "hh_retrieval" /
            "browser_extension/phase15_native/application_content.js")
    source = path.read_text(encoding="utf-8")
    helper_start = source.index("async function awaitStableVacancyResumePopup(")
    helper_end = source.index("\nasync function inspectVacancyPopupReadOnly(", helper_start)
    stable_helper = source[helper_start:helper_end]
    cards_start = source.index("function boundedResumeCards(")
    cards_end = source.index("\nfunction visibleResumePopup(", cards_start)
    start = source.index("async function prepareVacancyPopup(")
    end = source.index("\nasync function inspectForm(", start)
    prelude = r"""
const assert = require("node:assert/strict");
const FP = "sha256:" + "a".repeat(64);
const requireVacancyPageRoute = () => {};
const requireAcceptedTargetFingerprint = () => {};
const sleep = async () => {};
const visible = () => true;
const sha256Ref = async () => FP;
const inspectVacancyPopupReadOnly = async () => ({state:"VACANCY_POPUP_CHOOSER_OBSERVED",
 observation_scope:"HH_MAGRITTE_RESUME_CARDS", resume_option_count:16});
const parseInitialApplicationState = () => ({already_applied:false,entries:[{raw_id:"approved"}]});
let clicks = 0, coverBinds = 0, observations = 0;
class HTMLInputElement {}
const input = new HTMLInputElement();
const icon = {};
const container = {children:[input],querySelectorAll:()=>[icon]};
const card = {querySelectorAll:selector => {
 if (selector === '[data-qa="resume-title"]') return [{textContent:"Approved title"}];
 if (selector === '[data-qa="radio-container"]') return [container];
 if (selector === '[data-qa="radio"]') return [icon];
 return [];
},click:()=>clicks++};
const dialog = {querySelectorAll:selector => selector === 'label[data-qa="cell"]' ?
 (DEFECT === "duplicate" ? [card,card] : DEFECT === "absent" ? [] : [card]) : []};
const visibleResumePopup = () => [dialog];
const statefulBridgeRequest = async action => {
 assert.equal(action, "observe");
 if (clicks > 0) observations++;
 return {selected_count:1, selected_target:DEFECT !== "wrong_id",
 selected_state_ref:DEFECT === "drift" && observations === 2 ? "changed" : "stable"};
};
const bindCover = async () => {coverBinds++; return {state:"BOUND_EXACT",sha256:"cover"};};
const proveCover = async () => ({state:"BOUND_EXACT",sha256:DEFECT === "bad_cover" ? "wrong" : "cover"});
const exactSubmitControls = () => [{click:() => {throw Error("SUBMIT MUST NEVER BE CLICKED");}}];
"""
    assertions = r"""
(async () => {
 const run = () => prepareVacancyPopup({vacancyId:"134674373",targetFingerprint:FP,
  expectedTitle:"Approved title",coverText:"Verified exact letter",coverRequired:true});
 if (DEFECT === "none") {
   const result = await run();
   assert.equal(result.state, "POPUP_PREPARED_EXACT");
   assert.equal(result.exact_resume_id_verified, true);
   assert.equal(result.cover_bound_exact, true);
   assert.equal(result.application_submits, 0);
   assert.equal(clicks, 1); assert.equal(coverBinds, 1);
 } else {
   await assert.rejects(run(), /APP_(OUTBOUND_BINDING_NOT_EXACT|POPUP_PREPARATION_UNPROVEN|POPUP_TARGET_TITLE_NOT_UNIQUE)/);
   if (["duplicate","absent"].includes(DEFECT)) assert.equal(clicks, 0);
   if (DEFECT === "wrong_id") assert.equal(coverBinds, 0);
 }
})().catch(error => {console.error(error);process.exit(1);});
"""
    result = subprocess.run([node, "-e", "const DEFECT=" + repr(defect) + ";\n" +
                             prelude + source[cards_start:cards_end] + stable_helper + source[start:end] + assertions],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
