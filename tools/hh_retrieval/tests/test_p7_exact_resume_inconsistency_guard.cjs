"use strict";

// Standalone deterministic Node test. No browser, HH account or network.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(
  path.join(__dirname, "..", "browser_extension", "phase15_native", "application_content.js"),
  "utf8",
);
const start = source.indexOf("function requireTargetOnlyResumeConsistency(");
const end = source.indexOf("\nasync function requireExactTarget(", start);
assert.ok(start >= 0 && end > start, "guard extracted from production content script");
const check = vm.runInNewContext(
  source.slice(start, end) + "\nrequireTargetOnlyResumeConsistency",
  Object.create(null),
);
function expect(state, target, expected) {
  let actual = null;
  try { check(state, target); } catch (error) { actual = error.message; }
  assert.equal(actual, expected);
}
const base = { server_resume_numeric_keys: ["100", "200", "300"] };
expect({ ...base, resume_inconsistency_count: 0,
  resume_inconsistency_keys: [] }, "100", null);
expect({ ...base, resume_inconsistency_count: 2,
  resume_inconsistency_keys: ["200", "300"] }, "100", null);
expect({ ...base, resume_inconsistency_count: 1,
  resume_inconsistency_keys: ["100"] }, "100",
  "APP_TARGET_RESUME_INCONSISTENCIES_PRESENT");
for (const keys of [["missing"], ["999"], ["resumeId"]]) {
  expect({ ...base, resume_inconsistency_count: 1,
    resume_inconsistency_keys: keys }, "100",
    "APP_RESUME_INCONSISTENCIES_MAPPING_UNPROVEN");
}
expect({ ...base, resume_inconsistency_count: 2,
  resume_inconsistency_keys: ["200"] }, "100",
  "APP_RESUME_INCONSISTENCIES_MAPPING_UNPROVEN");
expect({ ...base, resume_inconsistency_count: null,
  resume_inconsistency_keys: null }, "100",
  "APP_RESUME_INCONSISTENCIES_MAPPING_UNPROVEN");
expect({ ...base, resume_inconsistency_count: 1,
  resume_inconsistency_keys: ["200"] }, "900",
  "APP_RESUME_INCONSISTENCIES_MAPPING_UNPROVEN");
const startShape = source.indexOf("function safeResumeInconsistencyShape(");
const endShape = source.indexOf("\nfunction parseInitialApplicationState(", startShape);
assert.ok(startShape >= 0 && endShape > startShape, "safe shape helper in production");
const shapeFn = vm.runInNewContext(
  source.slice(startShape, endShape) + "\nsafeResumeInconsistencyShape",
  Object.create(null),
);
const raw = { resume: [{ inconsistencies: { inconsistency: [
  { type: "EXPERIENCE", required: "PRIVATE", actual: "PRIVATE" },
] } }] };
const shape = shapeFn(raw, {"123":{}, "456":{}});
assert.equal(shape.map_kind, "OBJECT");
assert.equal(shape.map_key_count, 1);
assert.equal(shape.numeric_root_key_count, 0);
assert.equal(shape.non_numeric_root_key_count, 1);
assert.equal(shape.resume_key_kind, "ARRAY");
assert.equal(shape.resume_array_length, 1);
assert.equal(shape.nested_items_with_inconsistencies_field_count, 1);
const serialized = JSON.stringify(shape);
assert.ok(!serialized.includes("PRIVATE") && !serialized.includes("EXPERIENCE"));
assert.ok(!serialized.includes("123") && !serialized.includes("456"));

// The real 2026-10-12 popup SSR omits the field entirely (map_kind=NULL).
// An authenticated response-page zero witness is mandatory; it is NOT
// equivalent to an empty object or an account-level no-issues assumption.
const absent = {
  server_resume_numeric_keys: ["100", "200"],
  resume_inconsistency_count: null,
  resume_inconsistency_keys: null,
  inconsistency_shape: {map_kind:"NULL"},
};
assert.throws(() => check(absent, "100"), /APP_RESUME_INCONSISTENCIES_MAPPING_UNPROVEN/);
assert.doesNotThrow(() => check(absent, "100", true));
assert.throws(() => check({...absent,
  inconsistency_shape:{map_kind:"SCALAR"}}, "100", true),
  /APP_RESUME_INCONSISTENCIES_MAPPING_UNPROVEN/);
assert.throws(() => check({...absent,
  resume_inconsistency_keys:["resume"], resume_inconsistency_count:1,
  inconsistency_shape:{map_kind:"OBJECT"}}, "100", true),
  /APP_RESUME_INCONSISTENCIES_MAPPING_UNPROVEN/);
assert.throws(() => check({...absent,
  resume_inconsistency_keys:["100"], resume_inconsistency_count:1,
  inconsistency_shape:{map_kind:"OBJECT"}}, "100", true),
  /APP_TARGET_RESUME_INCONSISTENCIES_PRESENT/);

// Cover inputs are not necessarily marked "required" by HH. Our accepted
// letter IS required by the product, even when the server flag is null.
const coverStart = source.indexOf("async function bindCover(");
const coverEnd = source.indexOf("\nasync function proveCover(", coverStart);
assert.ok(coverStart >= 0 && coverEnd > coverStart);

async function coverCase({initialControls = 0, afterToggleControls = 1,
                          toggleCount = 1, stateRequired = null,
                          nativeValueSticks = true, expectedError = null,
                          popupRoute = false, fieldArrivesAfter = null,
                          remountAfterSet = false}) {
  let togglesClicked = 0;
  let sleepCalls = 0;
  let controls = Array.from({length: initialControls},
    () => ({value: "", nativeValueSticks}));
  const harness = {
    window: {location: {pathname: popupRoute ?
      "/vacancy/134674373" : "/applicant/vacancy_response"}},
    exactCoverControls: () => controls,
    document: {querySelectorAll: (selector) => {
      if (popupRoute && selector === '[role="dialog"], [aria-modal="true"]') return [{}];
      assert.equal(selector, '[data-qa="vacancy-response-letter-toggle"]');
      return Array.from({length: toggleCount}, () => ({
        disabled: false,
        click: () => {
          togglesClicked++;
          controls = Array.from({length: afterToggleControls},
            () => ({value: "", nativeValueSticks}));
        },
      }));
    }},
    visible: () => true,
    sleep: async () => {
      sleepCalls++;
      if (popupRoute && fieldArrivesAfter === sleepCalls) {
        controls = [{value: "", nativeValueSticks}];
      }
    },
    setNativeTextValue: (control, value) => {
      if (control.nativeValueSticks) control.value = value;
      if (remountAfterSet) controls = [{value: "", nativeValueSticks}];
    },
    sha256Ref: async () => "sha256:test",
  };
  const bind = vm.runInNewContext(
    source.slice(source.indexOf("function commonCoverOwner("),
      source.indexOf("\nfunction exactCoverControls(")) + "\n" +
    source.slice(coverStart, coverEnd) + "\nbindCover", harness);
  if (expectedError) {
    await assert.rejects(bind({response_letter_required: stateRequired},
      "APPROVED_COVER", true), new RegExp(expectedError));
  } else {
    const result = await bind({response_letter_required: stateRequired},
      "APPROVED_COVER", true);
    assert.equal(result.state, "BOUND_EXACT");
    assert.equal(result.sha256, "sha256:test");
  }
  if (!popupRoute && initialControls === 0 && toggleCount === 1) {
    assert.equal(togglesClicked, 1);
  } else {
    assert.equal(togglesClicked, 0);
  }
}
(async () => {
  await coverCase({stateRequired: null});
  await coverCase({stateRequired: false});
  await coverCase({stateRequired: true});
  await coverCase({initialControls: 1, toggleCount: 0});
  await coverCase({toggleCount: 0, expectedError:"ITEM_BLOCKED_REQUIRED_COVER_TOGGLE_UNPROVEN"});
  await coverCase({afterToggleControls: 0, expectedError:"ITEM_BLOCKED_REQUIRED_COVER_FIELD_NOT_FOUND"});
  await coverCase({afterToggleControls: 2, expectedError:"ITEM_BLOCKED_REQUIRED_COVER_FIELD_AMBIGUOUS"});
  await coverCase({initialControls: 1, nativeValueSticks: false,
    expectedError:"ITEM_BLOCKED_REQUIRED_COVER_VALUE_NOT_STABLE"});
  // Live 2026-10-12 popup DOM has ONE exact textarea and ZERO toggle.
  // Bound waiting must not click a toggle even if one is artificially present.
  await coverCase({popupRoute:true, initialControls:1, toggleCount:0});
  await coverCase({popupRoute:true, initialControls:0, toggleCount:1,
    fieldArrivesAfter:3});
  await coverCase({popupRoute:true, initialControls:0, toggleCount:1,
    expectedError:"ITEM_BLOCKED_REQUIRED_COVER_FIELD_NOT_FOUND"});
  await coverCase({popupRoute:true, initialControls:2, toggleCount:0,
    expectedError:"ITEM_BLOCKED_REQUIRED_COVER_FIELD_AMBIGUOUS"});
  await coverCase({popupRoute:true, initialControls:1, toggleCount:0,
    remountAfterSet:true,
    expectedError:"ITEM_BLOCKED_REQUIRED_COVER_VALUE_NOT_STABLE"});
  console.log("PASS: P7 popup required cover controls, remount and null HH flag; no submit");
})().catch(error => { console.error(error); process.exitCode = 1; });


// The chooser's "Резюме для отклика" title can disappear after the
// exact resume is selected. Prove the letter form by its fixed textarea
// AND the exact popup submit control inside the same visible dialog.
const exactPopupStart = source.indexOf("function exactPopupCoverControls(");
const exactPopupEnd = source.indexOf("\nfunction setNativeTextValue(", exactPopupStart);
assert.ok(exactPopupStart >= 0 && exactPopupEnd > exactPopupStart);
const popupFieldSelector =
  'textarea[data-qa="vacancy-response-popup-form-letter-input"]';
const popupSubmitSelector =
  'button[data-qa="vacancy-response-submit-popup"]';
const popupDialogSelector = '[role="dialog"], [aria-modal="true"]';
function coverDialogCase(mode, expectedError = null, expectedCount = 1, allowDisabled = false) {
  const field = {tagName:"TEXTAREA", shown:true, value:""};
  const submit = {tagName:"BUTTON", shown:mode !== "hidden-disabled", disabled:mode.includes("disabled"), getClientRects: () => mode === "hidden-disabled" ? [] : [{}], click() {
    throw Error("SUBMIT_MUST_NOT_CLICK");
  }};
  const secondField = {tagName:"TEXTAREA", shown:true, value:""};
  const dialog = {
    contains(node) {return node === field || node === submit;},
  };
  const other = {contains() {return false;}};
  const outer = {contains(node) {return node === field || node === submit ||
    node === dialog;}};
  const fields = mode === "absent" ? [] :
    mode === "duplicate-fields" ? [field,secondField] : [field];
  const submits = mode === "no-submit" ? [] : [submit];
  const dialogs = mode === "no-dialog" ? [] :
    mode === "independent-modal" ? [dialog,other] :
    mode === "nested" ? [dialog,outer] :
    mode === "unrelated-nested-dialog" ? [outer,{contains() {return false;}}] :
    mode === "separate-controls" ? [{contains(node) {return node === field;} },
       {contains(node) {return node === submit;}}] :
    [dialog];
  let selections = 0;
  const scoped = vm.runInNewContext(source.slice(exactPopupStart,
      exactPopupEnd) + "\nexactCoverControls", {
    window: {location:{pathname:"/vacancy/134674373"}, getComputedStyle: () => ({display:"block",visibility:"visible",opacity:"1"})},
    document:{querySelectorAll(selector) {
      selections++;
      if (selector === popupFieldSelector) return fields;
      if (selector === popupSubmitSelector) return submits;
      if (selector === popupDialogSelector) return dialogs;
      if (selector === '[data-qa="resume-title"]' || selector === '[data-qa="resume-detail"]') return [];
      throw Error("UNEXPECTED_SELECTOR_" + selector);
    }},
    visible: node => node.shown !== false && node.disabled !== true,
  });
  if (expectedError) {
    assert.throws(() => scoped(allowDisabled), new RegExp(expectedError));
  } else {
    assert.equal(scoped(allowDisabled).length, expectedCount);
  }
  assert.ok(selections > 0);
}
coverDialogCase("disabled", "APP_POPUP_COVER_SUBMIT_CONTROL_UNPROVEN");
coverDialogCase("disabled", null, 1, true);
coverDialogCase("hidden-disabled", "APP_POPUP_COVER_SUBMIT_CONTROL_UNPROVEN", 1, true);
coverDialogCase("selected-title-gone");
coverDialogCase("nested");
coverDialogCase("absent", null, 0);
coverDialogCase("duplicate-fields", "ITEM_BLOCKED_REQUIRED_COVER_FIELD_AMBIGUOUS");
coverDialogCase("no-submit", "APP_POPUP_COVER_SUBMIT_CONTROL_UNPROVEN");
coverDialogCase("no-dialog", "APP_POPUP_COVER_INLINE_OWNER_UNPROVEN");
coverDialogCase("independent-modal", "APP_POPUP_COVER_DIALOG_UNPROVEN");
coverDialogCase("unrelated-nested-dialog", "APP_POPUP_COVER_DIALOG_UNPROVEN");
coverDialogCase("separate-controls", "APP_POPUP_COVER_DIALOG_UNPROVEN");
console.log("PASS: P7 selected cover dialog exact field + submit, title-independent; no submit");

// A React remount may hide the accepted cover after the independent witness.
// Only a MISSING control may be restored; never overwrite changed text or
// weaken the exact selected-resume state proof.
const popupSubmitStart = source.indexOf("async function preparePopupSubmit(");
const popupSubmitEnd = source.indexOf("\nasync function prepareSubmit(", popupSubmitStart);
assert.ok(popupSubmitStart >= 0 && popupSubmitEnd > popupSubmitStart);
async function popupCoverReproofCase({firstError = "ITEM_BLOCKED_REQUIRED_COVER_REPROOF_CONTROL_MISSING",
                                      selectionDrift = false,
                                      selectionDriftAfterRebind = false,
                                      expect = "PASS", expectedBindCount = 1}) {
  const raw = "a".repeat(40);
  const targetFp = "sha256:" + "a".repeat(64);
  const coverFp = "sha256:" + "b".repeat(64);
  const selectedRef = "sha256:" + "c".repeat(64);
  let proofCalls = 0, bindCalls = 0, submitClicks = 0, observedCount = 0;
  const control = {getAttribute: () => "vacancy-response-submit-popup",
    click: () => { submitClicks++; }};
  const environment = {
    Error,
    SUBMISSION_ID: /^SUB-[0-9]{4,}$/,
    RESUME_ID: /^[a-z0-9]{40}$/,
    TARGET_FINGERPRINT: /^sha256:[a-f0-9]{64}$/,
    requireVacancyPageRoute: () => {},
    requireAcceptedTargetFingerprint: () => {},
    sha256Ref: async (text) => text === raw ? targetFp : coverFp,
    visibleResumePopup: () => [{}],
    exactPopupCoverControls: () => [{value:"APPROVED_COVER"}],
    document: {querySelectorAll: () => []},
    visible: () => true,
    parseInitialApplicationState: () => ({response_letter_required:null}),
    requireExactTarget: async () => ({raw_id: raw}),
    statefulBridgeRequest: async () => {
      observedCount++;
      return {selected_count:1,
        selected_target: !(selectionDrift ||
          (selectionDriftAfterRebind && observedCount > 1)),
        selected_state_ref:selectedRef};
    },
    proveCover: async () => {
      proofCalls++;
      if (proofCalls === 1 && firstError) throw new Error(firstError);
      return {state:"BOUND_EXACT", sha256:coverFp};
    },
    bindCover: async (_state, text, required) => {
      bindCalls++;
      assert.equal(text, "APPROVED_COVER");
      assert.equal(required, true);
      return {state:"BOUND_EXACT", sha256:coverFp};
    },
    exactSubmitControls: () => [control],
  };
  const prepare = vm.runInNewContext(
    source.slice(popupSubmitStart, popupSubmitEnd) + "\npreparePopupSubmit", environment);
  const args = {vacancyId:"134674373", targetFingerprint:targetFp,
    submissionId:"SUB-0023", rawResumeId:raw, selectedStateRef:selectedRef,
    coverRequired:true, coverText:"APPROVED_COVER",
    nullInconsistencyWitness:true};
  if (expect === "PASS") {
    assert.equal(await prepare(args), control);
  } else {
    await assert.rejects(prepare(args), new RegExp(expect));
  }
  assert.equal(bindCalls, expectedBindCount);
  assert.equal(submitClicks, 0);
}
(async () => {
  await popupCoverReproofCase({});
  await popupCoverReproofCase({firstError:null, expectedBindCount:0});
  await popupCoverReproofCase({
    firstError:"ITEM_BLOCKED_REQUIRED_COVER_REPROOF_VALUE_DRIFT",
    expect:"ITEM_BLOCKED_REQUIRED_COVER_REPROOF_VALUE_DRIFT",
    expectedBindCount:0,
  });
  await popupCoverReproofCase({
    selectionDrift:true,
    expect:"APP_POPUP_SELECTED_STATE_DRIFT",
    expectedBindCount:0,
  });
  await popupCoverReproofCase({
    selectionDriftAfterRebind:true,
    expect:"APP_POPUP_SELECTED_STATE_CHANGED_AFTER_COVER_REBIND",
    expectedBindCount:1,
  });
  console.log("PASS: P7 cover remount recovery is no-submit and does not overwrite changed text");
})().catch(error => {console.error(error);process.exitCode=1;});

// Privacy-bound DOM cover topology: no textarea values, labels or IDs returned.
const topoStart = source.indexOf("function safePopupCoverTopology()");
const topoEnd = source.indexOf("\nasync function inspectPopupCoverStructure(", topoStart);
assert.ok(topoStart >= 0 && topoEnd > topoStart);
const fakeNode = (tagName, qa, inDialog = true, shown = true) => ({
  tagName, shown, disabled:false, value:"PRIVATE_COVER_TEXT",
  getAttribute: key => key === "data-qa" ? qa : null,
  closest: selector => selector.includes("header") ? null :
    (inDialog ? {tagName:"DIV"} : null),
});
const knownToggle = fakeNode("BUTTON", "vacancy-response-letter-toggle");
const alternative = fakeNode("BUTTON", "vacancy-response-letter-control");
const dynamic = fakeNode("BUTTON", "resume-card-link-1234567890123456");
const textarea = fakeNode("TEXTAREA", "vacancy-response-letter-textarea");
const topologyContext = {
  document: {
    querySelectorAll(selector) {
      if (selector === 'textarea[data-qa="vacancy-response-popup-form-letter-input"]') return [];
      if (selector === '[data-qa="vacancy-response-letter-toggle"]') return [];
      if (selector === "textarea") return [textarea];
      if (selector === 'input[type="text"]') return [];
      if (selector === '[role="dialog"],[aria-modal="true"]') return [knownToggle];
      if (selector.startsWith("button")) return [alternative, dynamic, textarea];
      throw Error("unexpected selector " + selector);
    }
  },
  visible: node => node.shown,
  exactCoverControls: () => [],
};
const topology = vm.runInNewContext(
  source.slice(topoStart, topoEnd) + "\nsafePopupCoverTopology",
  topologyContext)();
assert.equal(topology.exact_letter_toggle_visible, 0);
assert.equal(topology.visible_textarea_count, 1);
assert.ok(topology.controls.some(row =>
  row.qa === "vacancy-response-letter-control"));
assert.ok(!topology.controls.some(row =>
  row.qa === "resume-card-link-1234567890123456"));
assert.ok(!JSON.stringify(topology).includes("PRIVATE_COVER_TEXT"));
console.log("PASS: P7 popup cover DOM topology contains only anonymous selectors/counts");

// Validate the separate authenticated HH response-page witness without Chrome.
// The worker must refuse NULL/nonzero/hidden/used/missing-target evidence.
const wakeSource = fs.readFileSync(path.join(__dirname, "..",
  "browser_extension", "phase15_native", "application_wake.js"), "utf8");
const witnessStart = wakeSource.indexOf(
  "async function freshExactHHZeroInconsistencyWitness(");
const witnessEnd = wakeSource.indexOf("\nasync function bindPopupCommand(", witnessStart);
assert.ok(witnessStart >= 0 && witnessEnd > witnessStart);
async function witnessCase(override, shouldPass) {
  const calls = [];
  const target = "a".repeat(40);
  const state = {
    already_applied: false, response_impossible: false,
    response_allowed: true, resume_inconsistency_count: 0,
    complete_resume_ids: [target], hidden_complete_resume_ids: [],
    used_complete_resume_ids: [], ...override,
  };
  const environment = {
    VACANCY_ID: /^[0-9]{6,15}$/, RESUME_ID: /^[a-f0-9]{40}$/,
    tabsCreate: async () => { calls.push("create"); return {id: 1}; },
    waitForApplicationTab: async () => { calls.push("wait"); },
    inspectContent: async () => {
      calls.push("inspect"); return {action:"inspected",state:"FORM_INSPECTED",
        vacancy_id:"134674373",server_state:state};
    },
    tabsRemove: async () => { calls.push("remove"); },
  };
  const fn = vm.runInNewContext(
    wakeSource.slice(witnessStart, witnessEnd) +
      "\nfreshExactHHZeroInconsistencyWitness", environment);
  if (shouldPass) assert.equal(await fn("134674373", target), true);
  else await assert.rejects(fn("134674373", target),
    /APP_ZERO_WITNESS_EXACT_HH_STATE_UNPROVEN/);
  assert.equal(calls.at(-1), "remove", "witness closes ephemeral tab");
}
(async () => {
  await witnessCase({}, true);
  await witnessCase({resume_inconsistency_count:null}, false);
  await witnessCase({resume_inconsistency_count:1}, false);
  await witnessCase({already_applied:true}, false);
  await witnessCase({used_complete_resume_ids:["b".repeat(40)]}, false);
  await witnessCase({hidden_complete_resume_ids:["a".repeat(40)]}, false);
  await witnessCase({complete_resume_ids:[]}, false);
  console.log("PASS: P7 exact resume inconsistency scoping, private-free shape, cross-surface witness; no HH submit");
})().catch(error => { console.error(error); process.exitCode = 1; });


// HH can mount its exact resume chooser after the first 700 ms. Poll only
// observed non-submit controls; never choose among ambiguous elements.
// Error suffixes are bounded anonymous counts, not DOM contents or IDs.
const chooserWaitStart = source.indexOf("function visibleVacancyResumeDetailControls()");
const chooserWaitEnd = source.indexOf("\nasync function inspectVacancyPopupReadOnly(", chooserWaitStart);
assert.ok(chooserWaitStart >= 0 && chooserWaitEnd > chooserWaitStart);
async function chooserWaitCase(mode, expectedError = null, expectedClicks = 0) {
  let ticks = 0, clicks = 0, modalCount = mode === "present" ? 1 : 0;
  class FakeButton {}
  const make = (submit = false) => Object.assign(new FakeButton(), {
    type: submit ? "submit" : "button",
    closest: () => null,
    click: () => { clicks++; if (mode === "click") modalCount = 1; },
  });
  let controls = mode === "click" ? [make()] :
    mode === "duplicate" ? [make(), make()] :
    mode === "submit-only" ? [make(true)] :
    mode === "no-modal-after-click" ? [make()] : [];
  if (mode === "duplicate-modal") modalCount = 2;
  if (mode === "duplicate-then-one") modalCount = 2;
  let inspected = 0;
  const fn = vm.runInNewContext(source.slice(chooserWaitStart, chooserWaitEnd) +
      "\nawaitExactVacancyResumePopup", {
    document: {querySelectorAll: selector => {
      if (selector === '[data-qa="resume-detail"]') return controls;
      assert.equal(selector, '[role="dialog"], [aria-modal="true"]');
      return Array.from({length: modalCount}, () => ({}));
    }},
    HTMLButtonElement: FakeButton,
    visible: () => true,
    visibleResumePopup: () => Array.from({length: modalCount}, () => ({})),
    popupModalAmbiguityCode: () => "APP_POPUP_MODAL_NOT_UNIQUE_OBSERVE_C2_R2_N0",
    requireVacancyPageRoute: vacancyId => {
      assert.equal(vacancyId, "134674373");
      inspected++;
    },
    sleep: async () => {
      ticks++;
      if (mode === "late-chooser" && ticks === 3) {
        controls = [make()];
      }
      if (mode === "late-popup" && ticks === 3) modalCount = 1;
      if (mode === "duplicate-then-one" && ticks === 3) modalCount = 1;
      if (mode === "late-chooser" && clicks === 1) modalCount = 1;
    },
  });
  const promise = fn("134674373");
  if (expectedError) await assert.rejects(promise, new RegExp(expectedError));
  else await promise;
  assert.equal(clicks, expectedClicks, "only a unique non-submit chooser may be clicked");
  assert.ok(inspected >= 1, "page route is revalidated");
}
(async () => {
  await chooserWaitCase("present", null, 0);
  await chooserWaitCase("click", null, 1);
  await chooserWaitCase("late-popup", null, 0);
  await chooserWaitCase("late-chooser", null, 1);
  await chooserWaitCase("missing", "APP_POPUP_CHOOSER_NOT_UNIQUE_C0", 0);
  await chooserWaitCase("submit-only", "APP_POPUP_CHOOSER_NOT_UNIQUE_C0", 0);
  await chooserWaitCase("duplicate", "APP_POPUP_CHOOSER_NOT_UNIQUE_C2", 0);
  await chooserWaitCase("duplicate-modal", "APP_POPUP_MODAL_NOT_UNIQUE", 0);
  await chooserWaitCase("duplicate-then-one", null, 0);
  await chooserWaitCase("no-modal-after-click", "APP_POPUP_MODAL_NOT_READY", 1);
  console.log("PASS: P7 popup chooser bounded wait and anonymous fail-closed diagnostics; no submit");
})().catch(error => { console.error(error); process.exitCode = 1; });



// Distinguish one physical nested popup from truly independent overlays.
// Elide only structural wrappers with no application controls of their own.
const modalStart = source.indexOf("function rawVisibleResumePopups()");
const modalEnd = source.indexOf("\nfunction popupDomStructureDiagnostic(", modalStart);
assert.ok(modalStart >= 0 && modalEnd > modalStart);
function modalCase({nested = false, extraOutside = false, hasCards = true,
                    expectedCount, expectedCode, expectedRaw}) {
  const card = {};
  const cover = {};
  const submit = {};
  const extra = {};
  const meaningfulSelector = 'label[data-qa="cell"], ' +
    'textarea[data-qa="vacancy-response-popup-form-letter-input"], ' +
    '[data-qa="vacancy-response-submit-popup"], ' +
    '[data-qa="vacancy-response-submit"], ' +
    '[data-qa="vacancy-response-submit-button"], ' +
    'button[type="submit"], input[type="submit"], [data-qa="resume-detail"], ' +
    'div[data-qa="magritte-select-option-list"][role="listbox"]';
  function makeNode(owned) {
    const node = {
      textContent: "Резюме для отклика",
      owned,
      contains(other) {return this === other || this.owned.includes(other);},
      querySelectorAll(selector) {
        if (selector === 'label[data-qa="cell"]') return hasCards ? [card] : [];
        if (selector === 'div[data-qa="magritte-select-option-list"][role="listbox"]') return [];
        assert.equal(selector, meaningfulSelector);
        return this.owned;
      },
    };
    return node;
  }
  const inner = makeNode([card,cover,submit]);
  const outer = makeNode(nested ?
    [inner, card, cover, submit, ...(extraOutside ? [extra] : [])] :
    [card,cover,submit]);
  let selectors = 0;
  const api = vm.runInNewContext(source.slice(modalStart,modalEnd) +
      "\n({rawVisibleResumePopups, visibleResumePopup, popupModalAmbiguityCode})", {
    document: {querySelectorAll(selector) {
      assert.equal(selector, '[role="dialog"], [aria-modal="true"]');
      selectors++;
      return [outer,inner];
    }},
    visible: () => true,
  });
  assert.equal(api.rawVisibleResumePopups().length, expectedRaw);
  const chosen = api.visibleResumePopup();
  assert.equal(chosen.length, expectedCount);
  if (expectedCount === 1) assert.equal(chosen[0], inner);
  if (expectedCode) assert.equal(api.popupModalAmbiguityCode(), expectedCode);
  assert.ok(selectors > 0);
  assert.ok(!JSON.stringify(chosen.map(_ => "count")).includes("PRIVATE"));
}
modalCase({nested:true,expectedRaw:2,expectedCount:1});
modalCase({nested:true,extraOutside:true,expectedRaw:2,expectedCount:2,
  expectedCode:"APP_POPUP_MODAL_NOT_UNIQUE_OBSERVE_C2_R2_N1"});
modalCase({nested:true,hasCards:false,expectedRaw:2,expectedCount:2,
  expectedCode:"APP_POPUP_MODAL_NOT_UNIQUE_OBSERVE_C2_R2_N1"});
modalCase({nested:false,expectedRaw:2,expectedCount:2,
  expectedCode:"APP_POPUP_MODAL_NOT_UNIQUE_OBSERVE_C2_R2_N0"});
console.log("PASS: P7 nested popup wrapper proof vs independent modal refusal; no submit");



// Re-prove the SAME stable modal at INSPECT / COVER / PREPARE after awaits.
// This helper never clicks or chooses between two independent overlays.
const stableStart = source.indexOf("async function awaitStableVacancyResumePopup(");
const stableEnd = source.indexOf("\nasync function inspectVacancyPopupReadOnly(", stableStart);
assert.ok(stableStart >= 0 && stableEnd > stableStart);
async function stablePopupCase(mode, expectedError, expectedWaits) {
  const first = {isConnected: true};
  const second = {isConnected: true};
  let ticks = 0, inspected = 0;
  const popup = vm.runInNewContext(source.slice(stableStart, stableEnd) +
      "\nawaitStableVacancyResumePopup", {
    requireVacancyPageRoute: vacancyId => {
      assert.equal(vacancyId, "134674373");
      inspected++;
    },
    visibleResumePopup: () => {
      if (mode === "two") return [first, second];
      if (mode === "zero") return [];
      if (mode === "late") return ticks < 4 ? [] : [first];
      if (mode === "remount") return ticks < 1 ? [first] : [second];
      if (mode === "unstable") return [ticks % 2 === 0 ? first : second];
      return [first];
    },
    sleep: async () => {ticks++;},
    popupModalAmbiguityCode: stage => {
      assert.equal(stage, "PREPARE");
      return "APP_POPUP_MODAL_NOT_UNIQUE_PREPARE_C2_R2_N0";
    },
  });
  if (expectedError) {
    await assert.rejects(popup("134674373", "PREPARE"), new RegExp(expectedError));
  } else {
    assert.equal(await popup("134674373", "PREPARE"),
      mode === "remount" ? second : first);
  }
  assert.equal(ticks, expectedWaits);
  assert.ok(inspected > 0);
}
(async () => {
  await stablePopupCase("stable", null, 1);
  await stablePopupCase("late", null, 5);
  await stablePopupCase("remount", null, 2);
  await stablePopupCase("two", "APP_POPUP_MODAL_NOT_UNIQUE_PREPARE_C2_R2_N0", 10);
  await stablePopupCase("zero", "APP_POPUP_MODAL_NOT_UNIQUE_PREPARE_C2_R2_N0", 10);
  await stablePopupCase("unstable", "APP_POPUP_MODAL_UNSTABLE_PREPARE", 10);
  console.log("PASS: P7 all-stage stable popup proof; ambiguous and remount fail-closed, no send");
})().catch(error => {console.error(error); process.exitCode = 1;});



// Regression: no binding stage may regress to the old unqualified modal
// error. Independent popup resolution is re-proven across each async seam.
assert.ok(!source.includes('new Error("APP_POPUP_MODAL_NOT_UNIQUE")'),
  "every modal ambiguity must carry stage and anonymous counts");
assert.ok(source.includes('APP_POPUP_COVER_DIALOG_UNPROVEN'));
assert.ok(source.includes('APP_POPUP_PRESUBMIT_DIALOG_UNPROVEN'));
assert.ok(source.includes('APP_POPUP_PRESUBMIT_COVER_MISSING'));
for (const stage of ["INSPECT", "COVER", "PREPARE"]) {
  assert.ok(source.includes('message.vacancyId, "' + stage + '"') ||
    source.includes('expectedVacancyId, "' + stage + '"'),
  "missing popup reproof for " + stage);
}
console.log("PASS: P7 no generic modal error remains across no-submit bind stages");



// Full no-submit popup transition with production cover binding/reproof.
// The Magritte resume title is deliberately absent AFTER the card click.
const prepareStart = source.indexOf("async function prepareVacancyPopup(");
const prepareEnd = source.indexOf("\nasync function inspectForm(", prepareStart);
const nativeTextStart = source.indexOf("function setNativeTextValue(");
const nativeBindEnd = source.indexOf("\nfunction exactSubmitControls(", nativeTextStart);
assert.ok(prepareStart > 0 && prepareEnd > prepareStart);
assert.ok(nativeTextStart > 0 && nativeBindEnd > nativeTextStart);
async function selectedCoverTransition(mode, expectedError = null) {
  const rawId = "a".repeat(40);
  const targetFp = "sha256:" + "a".repeat(64);
  const coverFp = "sha256:" + "b".repeat(64);
  const selectedRef = "sha256:" + "c".repeat(64);
  const coverValue = "APPROVED_COVER";
  const title = "Менеджер IT-проектов";
  let phase = "CHOOSER", submitClicks = 0, cardClicks = 0, observeCalls = 0, selectCalls = 0;
  let letter = {value:"",shown:true};
  const submit = {shown:true, click() {submitClicks++;},
    getAttribute: () => "vacancy-response-submit-popup"};
  const titleNode = {textContent:title};
  class CardInput {}
  const cardInput = new CardInput();
  const cell = {
    querySelectorAll(sel) {
      if (sel === '[data-qa="resume-title"]') return [titleNode];
      if (sel === '[data-qa="radio-container"]') return [{children:[cardInput],querySelectorAll:()=>[{}]}];
      throw Error("Unexpected card selector " + sel);
    },
    click() {cardClicks++;phase = "LETTER";},
  };
  const dialog = {
    contains(node) {return node === letter || node === submit;},
    querySelectorAll(sel) {
      if (sel === 'label[data-qa="cell"]') return [cell];
      if (sel === "button[type='button']") return [];
      assert.equal(sel, 'div[data-qa="magritte-select-option-list"][role="listbox"]');
      return [];
    },
  };
  const extra = {contains() {return false;}};
  const environment = {
    HTMLInputElement: CardInput,
    requireVacancyPageRoute: id => assert.equal(id,"134674373"),
    requireAcceptedTargetFingerprint: fp => assert.equal(fp,targetFp),
    inspectVacancyPopupReadOnly: async () => ({
      state:"VACANCY_POPUP_CHOOSER_OBSERVED",
      observation_scope:"HH_MAGRITTE_RESUME_CARDS", resume_option_count:1,
    }),
    parseInitialApplicationState: () => ({
      already_applied:false, entries:[{raw_id:rawId}],
    }),
    sha256Ref: async text => text === rawId ? targetFp : coverFp,
    awaitStableVacancyResumePopup: async () => dialog,
    visible: node => node.shown !== false,
    visibleResumePopup: () => phase === "CHOOSER" ? [dialog] : [],
    statefulBridgeRequest: async action => {
      if (action === "select") {
        selectCalls++;
        if (mode !== "select-fails") phase = "LETTER";
        if (mode !== "select-fails") return {selected_count:1,selected_target:true,
          selected_state_ref:selectedRef,target_control_count:1,target_control_state:"exact"};
        throw new Error("APP_PREPARE_SELECTION_CONTROL_UNSAFE");
      }
      if (phase === "LETTER") observeCalls++;
      if (["wrong-then-select", "select-fails"].includes(mode) && selectCalls === 0) return {
        selected_count:1,selected_target:false,selected_state_ref:selectedRef,
        target_control_count:1,target_control_state:"exact"};
      return {selected_count:1,
        selected_target:mode !== "selection-drift" || observeCalls !== 2,
        selected_state_ref:mode === "state-drift" && observeCalls === 2 ?
          "sha256:" + "d".repeat(64) : selectedRef};
    },
    document: {querySelectorAll(sel) {
      if (sel === 'textarea[data-qa="vacancy-response-popup-form-letter-input"]') {
        if (phase !== "LETTER" || mode === "missing-cover") return [];
        if (mode === "duplicate-cover") return [letter, {value:"",shown:true}];
        return [letter];
      }
      if (sel === 'button[data-qa="vacancy-response-submit-popup"]') {
        return phase === "LETTER" && mode !== "missing-submit" ? [submit] : [];
      }
      if (sel === '[role="dialog"], [aria-modal="true"]') {
        return mode === "second-dialog" ? [dialog, extra] : [dialog];
      }
      throw Error("Unexpected no-submit selector: " + sel);
    }},
    window: {location:{pathname:"/vacancy/134674373"}, getComputedStyle: () => ({display:"block",visibility:"visible",opacity:"1"})},
    setNativeTextValue: (element,text) => {
      element.value = text;
      if (mode === "remount-empty") letter = {value:"",shown:true};
    },
    sleep: async () => {},
    exactSubmitControls: () => [submit],
  };
  const combined = source.slice(exactPopupStart,exactPopupEnd) + "\n" +
    source.slice(source.indexOf("function boundedResumeCards("), source.indexOf("\nfunction visibleResumePopup(", source.indexOf("function boundedResumeCards("))) + "\n" +
    source.slice(coverStart, source.indexOf("\nfunction exactSubmitControls(",coverStart)) +
    "\n" + source.slice(prepareStart,prepareEnd) +
    "\nprepareVacancyPopup";
  const prepare = vm.runInNewContext(combined, environment);
  const args = {vacancyId:"134674373",targetFingerprint:targetFp,
    expectedTitle:title,coverText:coverValue,coverRequired:true};
  if (expectedError) {
    await assert.rejects(prepare(args), new RegExp(expectedError));
  } else {
    const proof = await prepare(args);
    assert.equal(proof.state, "POPUP_PREPARED_EXACT");
    assert.equal(proof.cover_sha256, coverFp);
    assert.equal(proof.selected_state_ref, selectedRef);
    assert.equal(proof.submit_control_count, 1);
    assert.equal(proof.application_submits, 0);
  }
  assert.equal(cardClicks, ["wrong-then-select", "select-fails"].includes(mode) ? 0 : 1);
  assert.equal(submitClicks, 0);
}
(async () => {
  await selectedCoverTransition("ok");
  await selectedCoverTransition("wrong-then-select");
  await selectedCoverTransition("select-fails", "APP_PREPARE_SELECTION_CONTROL_UNSAFE");
  await selectedCoverTransition("missing-cover", "ITEM_BLOCKED_REQUIRED_COVER_FIELD_NOT_FOUND");
  await selectedCoverTransition("duplicate-cover", "ITEM_BLOCKED_REQUIRED_COVER_FIELD_AMBIGUOUS");
  await selectedCoverTransition("missing-submit", "APP_POPUP_COVER_SUBMIT_CONTROL_UNPROVEN");
  await selectedCoverTransition("second-dialog", "APP_POPUP_COVER_DIALOG_UNPROVEN");
  await selectedCoverTransition("remount-empty", "ITEM_BLOCKED_REQUIRED_COVER_VALUE_NOT_STABLE");
  await selectedCoverTransition("selection-drift", "APP_POPUP_PREPARATION_UNPROVEN");
  await selectedCoverTransition("state-drift", "APP_POPUP_PREPARATION_UNPROVEN");
  console.log("PASS: P7 no-submit chooser-to-cover end-to-end mock, exact title-less field and drift");
})().catch(error => {console.error(error);process.exitCode=1;});
