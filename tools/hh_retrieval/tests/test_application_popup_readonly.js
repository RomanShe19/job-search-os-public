"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const source = fs.readFileSync(path.resolve(
  __dirname, "../browser_extension/phase15_native/application_content.js"
), "utf8");
const start = source.indexOf("function requireVacancyPageRoute(");
const end = source.indexOf("async function inspectForm(", start);
assert.ok(start > 0 && end > start, "read-only popup code must be present");
const snippet = source.slice(start, end);

function harness({
  url = "https://hh.ru/vacancy/136978941",
  openerCount = 1, selected = 1, recommendedCount = 0, differentVacancyCount = 0,
  portalRadios = false, radioCount = 3, unrelatedRadios = 0,
  magritteCards = 0, magritteSelected = 1, malformedMagritte = false,
} = {}) {
  class HTMLButtonElement {}
  class HTMLInputElement {
    constructor(index) {
      this.checked = index < selected;
      this.type = "radio";
      this.visible = true;
      this.isResume = true;
      this.label = {visible: true, textContent: "Resume " + index};
      this.tagName = "INPUT";
      this.classList = ["magritte-radio"];
      this.children = [];
      this.hasAttribute = () => false;
    }
    closest(selector) {
      if (selector.includes('vacancy-serp__') || selector.includes('aria-hidden')) return null;
      if (selector.includes('data-qa*="resume"') && !this.isResume) return null;
      return this.label;
    }
    getAttribute(name) {return null;}
  }
  const counts = {opener: 0, recommended: 0, wrongVacancy: 0, chooser: 0, submit: 0};
  let responseVisible = false;
  let expanded = false;
  const mainOpeners = Array.from({length: openerCount}, () => ({
    visible: true, textContent: "Откликнуться", type: "button", disabled: false,
    closest: () => null,
    getAttribute: (name) => name === "data-qa" ? "vacancy-response-link" : null,
    click: () => {counts.opener++; responseVisible = true;},
  }));
  const recommended = Array.from({length: recommendedCount}, () => ({
    visible: true, textContent: "Откликнуться", type: "button", disabled: false,
    closest: () => ({recommendation: true}),
    getAttribute: (name) => name === "data-qa" ? "vacancy-serp__vacancy_response" : null,
    click: () => {counts.recommended++;},
  }));
  const differentVacancies = Array.from({length: differentVacancyCount}, () => ({
    visible: true, textContent: "Откликнуться", type: "button", disabled: false,
    closest: () => null,
    getAttribute: (name) => name === "data-qa" ? "vacancy-response-link" :
      name === "href" ? "/applicant/vacancy_response?vacancyId=136177180" : null,
    click: () => {counts.wrongVacancy++;},
  }));
  // Recommended listings and wrong-vacancy links appear ahead of the real CTA.
  const openers = [...recommended, ...differentVacancies, ...mainOpeners];
  const chooser = {
    visible: true, type: "button",
    closest: () => null,
    click: () => {counts.chooser++; expanded = true;},
  };
  const radios = Array.from({length: radioCount}, (_, index) => new HTMLInputElement(index));
  const irrelevant = Array.from({length: unrelatedRadios}, (_, index) => {
    const radio = new HTMLInputElement(radioCount + index);
    radio.isResume = false;
    return radio;
  });
  const resumeCells = Array.from({length: magritteCards}, (_, index) => {
    const input = new HTMLInputElement(index);
    input.checked = index < magritteSelected;
    input.tagName = "INPUT";
    const title = {textContent: "Resume Magritte " + index};
    const icon = {};
    const radioContainer = {children: malformedMagritte ? [] : [input], querySelectorAll: () => [icon]};
    const cell = {visible: true, tagName: "DIV", textContent: title.textContent,
      querySelectorAll: selector => selector === '[data-qa="radio-container"]' ? [radioContainer] : selector === '[data-qa="resume-title"]' ? [title] : []};
    const wrapper = {tagName: "DIV", children: [cell], querySelectorAll: selector => selector === 'div[data-qa="cell"]' ? [cell] : []};
    const option = {visible: true, tagName: "LABEL", children: [wrapper], getAttribute: name => name === "role" ? "option" : null,
      querySelectorAll: selector => selector === 'div[data-qa="cell"]' ? [cell] : [], click() {}};
    option.control = input;
    cell.parentElement = wrapper; wrapper.parentElement = option;
    return option;
  });
  const diagnosticNode = {
    visible: true, tagName: "DIV", classList: ["magritte-card"],
    children: [], hasAttribute: name => name === "data-qa",
    getAttribute: name => name === "data-qa" ? "resume-card-selector" :
      name === "id" ? "sensitive-resume-id" : null,
    textContent: "sensitive user resume title",
  };
  const dynamicNode = {
    visible: true, tagName: "DIV", classList: [], children: [],
    hasAttribute: name => name === "data-qa",
    getAttribute: name => name === "data-qa" ?
      "resume-card-link-abc1234567890" : null,
    textContent: "should never be exported",
  };
  const dialog = {
    visible: true,
    textContent: "Резюме для отклика",
    children: magritteCards ? [{tagName: "DIV", getAttribute: name => name === "data-qa" ? "magritte-select-option-list" : null,
      get role() { return "listbox"; }, children: resumeCells}] : [],
    querySelector: selector => selector === 'label[data-qa="cell"]' ? resumeCells[0] || null : null,
    querySelectorAll: selector => selector === "*" ? [diagnosticNode, dynamicNode] :
      selector === 'label[data-qa="cell"]' ? [] :
      selector === 'div[data-qa="magritte-select-option-list"][role="listbox"]' ? (magritteCards ? [dialog.children[0]] : []) :
      selector === 'input[type="radio"], [role="radio"]' ? (portalRadios || magritteCards ? [] : radios) : [],
  };
  const document = {
    body: {innerText: "Руководитель проектов", querySelectorAll: () => []},
    querySelectorAll(selector) {
      if (selector === '[data-qa="vacancy-title-archived-text"]') return [];
      if (selector === '[data-qa="vacancy-response-link"]') return [];
      if (selector === 'a, button, [role="button"]') return openers;
      if (selector === '[data-qa="resume-detail"]') return responseVisible ? [chooser] : [];
      if (selector === '[role="dialog"], [aria-modal="true"]') return expanded ? [dialog] : [];
      if (selector === 'input[type="radio"], [role="radio"]')
        return portalRadios && expanded ? [...radios, ...irrelevant] : [];
      throw new Error("Unknown selector " + selector);
    },
  };
  const context = {
    window: {location: {href: url}},
    document, URL, HTMLButtonElement, HTMLInputElement,
    VACANCY_ID: /^[1-9][0-9]{5,15}$/,
    visible: element => element.visible !== false,
    sleep: async () => {},
  };
  const inspect = vm.runInNewContext(snippet + "\ninspectVacancyPopupReadOnly", context);
  return {inspect, counts};
}

(async () => {
  const ok = harness();
  const report = await ok.inspect("136978941");
  assert.equal(report.state, "VACANCY_POPUP_CHOOSER_OBSERVED");
  assert.equal(report.resume_option_count, 3);
  assert.equal(report.observation_scope, "POPUP_DIALOG");
  assert.equal(report.selected_radio_count, 1);
  assert.equal(report.exact_resume_id_verified, false);
  assert.equal(report.application_submits, 0);
  assert.deepEqual(ok.counts, {opener: 1, recommended: 0, wrongVacancy: 0,
    chooser: 1, submit: 0});
  assert.deepEqual(Array.from(report.resume_labels), ["Resume 0", "Resume 1", "Resume 2"]);

  const wrong = harness({url: "https://hh.ru/vacancy/1000000"});
  await assert.rejects(wrong.inspect("136978941"), /APP_POPUP_VACANCY_ROUTE_INVALID/);
  assert.equal(wrong.counts.opener, 0);
  assert.equal(wrong.counts.chooser, 0);

  const multiple = harness({openerCount: 2, recommendedCount: 12, differentVacancyCount: 1});
  const multipleReport = await multiple.inspect("136978941");
  assert.equal(multipleReport.resume_option_count, 3);
  assert.deepEqual(multiple.counts, {
    opener: 1, recommended: 0, wrongVacancy: 0, chooser: 1, submit: 0,
  });
  const missing = harness({openerCount: 0, recommendedCount: 12, differentVacancyCount: 1});
  const missingReport = await missing.inspect("136978941");
  assert.equal(missingReport.state, "VACANCY_POPUP_DOM_UNVERIFIED");
  assert.equal(missingReport.exact_resume_id_verified, false);
  assert.equal(missing.counts.recommended, 0);
  assert.equal(missing.counts.wrongVacancy, 0);
  assert.equal(missing.counts.submit, 0);

  const magritte = harness({magritteCards: 16, radioCount: 0});
  const magritteResult = await magritte.inspect("136978941");
  assert.equal(magritteResult.state, "VACANCY_POPUP_CHOOSER_OBSERVED");
  assert.equal(magritteResult.resume_option_count, 16);
  assert.equal(magritteResult.selected_radio_count, 1);
  assert.equal(magritteResult.observation_scope, "HH_MAGRITTE_RESUME_CARDS");
  assert.equal(magritteResult.exact_resume_id_verified, false);
  assert.equal(magritteResult.application_submits, 0);
  assert.equal(magritte.counts.submit, 0);
  assert.equal(magritte.counts.chooser, 1);
  assert.equal(magritteResult.resume_labels[0], "Resume Magritte 0");
  assert.equal(magritteResult.resume_labels[15], "Resume Magritte 15");

  const magritteUnselected = harness({magritteCards: 16, magritteSelected: 0, radioCount: 0});
  await assert.rejects(magritteUnselected.inspect("136978941"),
    /APP_POPUP_MAGRITTE_SELECTION_UNPROVEN_0/);
  assert.equal(magritteUnselected.counts.submit, 0);

  const magritteMalformed = harness({magritteCards: 16, radioCount: 0, malformedMagritte: true});
  const malformed = await magritteMalformed.inspect("136978941");
  assert.equal(malformed.state, "VACANCY_POPUP_DOM_UNVERIFIED");
  assert.equal(magritteMalformed.counts.submit, 0);

  const portal = harness({portalRadios: true, radioCount: 16, unrelatedRadios: 30});
  const portalResult = await portal.inspect("136978941");
  assert.equal(portalResult.resume_option_count, 16);
  assert.equal(portalResult.selected_radio_count, 1);
  assert.equal(portalResult.observation_scope, "RESUME_SCOPED_PORTAL");
  assert.equal(portalResult.exact_resume_id_verified, false);
  assert.equal(portal.counts.submit, 0);

  const noRadios = harness({portalRadios: true, radioCount: 0});
  const diagnosis = await noRadios.inspect("136978941");
  assert.equal(diagnosis.state, "VACANCY_POPUP_DOM_UNVERIFIED");
  assert.equal(diagnosis.resume_option_count, 0);
  assert.equal(diagnosis.observation_scope, "DOM_UNVERIFIED");
  assert.equal(diagnosis.dom_diagnostic.dialog_node_count, 2);
  assert.equal(diagnosis.dom_diagnostic.qa_counts["resume-card-selector"], 1);
  assert.ok(!JSON.stringify(diagnosis.dom_diagnostic).includes("abc1234567890"));
  assert.equal(diagnosis.application_submits, 0);
  assert.ok(!JSON.stringify(diagnosis.dom_diagnostic).includes("sensitive"));
  assert.equal(noRadios.counts.submit, 0);

  const tooMany = harness({portalRadios: true, radioCount: 21});
  const tooManyResult = await tooMany.inspect("136978941");
  assert.equal(tooManyResult.state, "VACANCY_POPUP_DOM_UNVERIFIED");
  assert.equal(tooManyResult.exact_resume_id_verified, false);
  assert.equal(tooMany.counts.submit, 0);

  const unselected = harness({selected: 0});
  await assert.rejects(unselected.inspect("136978941"), /APP_POPUP_SELECTION_NOT_UNIQUE/);
  assert.equal(unselected.counts.submit, 0);

  console.log("PASS: popup read-only observer, same-vacancy CTA only, recommendations ignored, no submit");
})().catch(error => {console.error(error); process.exitCode = 1;});
