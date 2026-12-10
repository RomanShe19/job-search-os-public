"use strict";

const I119_TARGET_SHA256 = "4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62";
const I119_RESUME_EDITOR = /^\/resume\/edit\/([A-Za-z0-9_-]{8,128})\/keySkills\/?$/;
const I119_COURSE_EDITOR = /^\/profile\/edit\/additionalEducation\/([0-9]{1,12})\/?$/;
const I119_ERROR = /^I119_[A-Z0-9_:.-]{1,120}$/;

const I119_SKILLS_BEFORE = [
  "Delivery Management",
  "внедрение IT-решений",
  "управление сроками, рисками и зависимостями",
  "сбор и анализ требований",
  "постановка задач команде разработки",
  "go-live",
  "Stakeholder Management",
  "клиентский onboarding",
  "Kanban",
  "Bitrix24",
  "Jira",
  "YouTrack",
  "REST API",
  "SQL",
  "системные интеграции",
  "Docker",
  "Python",
  "Telegram-боты",
  "RAG",
  "AI-ассистенты",
  "Mindbox",
  "iiko",
  "R-Keeper",
  "POS-системы",
  "платёжные шлюзы",
];
const I119_SKILLS_ADD = [
  "принципы системных интеграций",
  "PostgreSQL",
  "aiogram",
  "Telethon",
];
const I119_SKILLS_AFTER = I119_SKILLS_BEFORE
  .filter((value) => value !== "системные интеграции")
  .concat(I119_SKILLS_ADD);

const I119_ALLOWED_COURSES = new Map([
  [
    "Корпоративные тренинги по работе с клиентами",
    { organization: "Мята Lounge", year: "2021" },
  ],
  [
    "Корпоративные тренинги по продажам",
    { organization: "Электронный Город", year: "2015" },
  ],
]);

function i119Sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function i119Sha256(value) {
  const bytes = new TextEncoder().encode(value);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (x) => x.toString(16).padStart(2, "0")).join("");
}

function i119Visible(node) {
  if (!(node instanceof HTMLElement) || node.hidden || node.disabled) return false;
  const style = window.getComputedStyle(node);
  const rect = node.getBoundingClientRect();
  return style.display !== "none" && style.visibility !== "hidden" &&
    Number.parseFloat(style.opacity || "1") !== 0 && rect.width > 0 && rect.height > 0;
}

function i119SafeError(error) {
  const value = error instanceof Error ? error.message : "";
  return I119_ERROR.test(value) ? value : "I119_CONTENT_REJECTED";
}

function i119ExactSingle(selector, code) {
  const nodes = Array.from(document.querySelectorAll(selector)).filter(i119Visible);
  if (nodes.length !== 1) throw new Error(code);
  return nodes[0];
}

function i119RequireHH() {
  const u = new URL(window.location.href);
  if (u.protocol !== "https:" || u.hostname.toLowerCase() !== "hh.ru") {
    throw new Error("I119_ROUTE_OUTSIDE_HH");
  }
  return u;
}

async function i119RequireTargetResume(resumeId) {
  if (typeof resumeId !== "string" || await i119Sha256(resumeId) !== I119_TARGET_SHA256) {
    throw new Error("I119_TARGET_RESUME_MISMATCH");
  }
}

function i119SkillWrappers() {
  return Array.from(document.querySelectorAll('[data-qa^="chips-trigger-chip-"]'))
    .filter((node) => node instanceof HTMLElement && i119Visible(node));
}

function i119SkillNames() {
  return i119SkillWrappers().map((node) => (node.textContent || "").replace(/\s+/g, " ").trim());
}

function i119RequireExactSet(actual, expected, code) {
  if (actual.length !== expected.length) throw new Error(code);
  const left = [...actual].sort();
  const right = [...expected].sort();
  if (left.some((value, index) => value !== right[index])) throw new Error(code);
}

function i119TextControls() {
  return Array.from(document.querySelectorAll("input, textarea")).filter((node) => {
    if (!i119Visible(node)) return false;
    if (node instanceof HTMLTextAreaElement) return true;
    if (!(node instanceof HTMLInputElement)) return false;
    return ["text", "search", ""].includes((node.type || "").toLowerCase());
  });
}

function i119SkillInput() {
  const root = i119ExactSingle('[data-qa="resume-editor-skills-input"]', "I119_SKILL_ROOT_AMBIGUOUS");
  const scoped = Array.from(root.querySelectorAll("input, textarea")).filter(i119Visible);
  const pool = scoped.length ? scoped : i119TextControls();
  const ranked = pool.map((node) => {
    const identity = [
      node.getAttribute("name"),
      node.getAttribute("data-qa"),
      node.getAttribute("aria-label"),
      node.getAttribute("placeholder"),
      node.getAttribute("id"),
    ].filter(Boolean).join(" ").toLowerCase();
    let score = 0;
    for (const token of ["keyskill", "key-skill", "skill", "навык"]) {
      if (identity.includes(token)) score += 5;
    }
    if (node.closest('[data-qa="resume-editor-skills-input"]')) score += 20;
    return { node, score };
  }).sort((a, b) => b.score - a.score);
  if (!ranked.length) throw new Error("I119_SKILL_INPUT_NOT_FOUND");
  const best = ranked.filter((x) => x.score === ranked[0].score);
  if (best.length !== 1) throw new Error("I119_SKILL_INPUT_AMBIGUOUS");
  return best[0].node;
}

function i119SetNativeValue(control, value) {
  const prototype = control instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype
    : HTMLInputElement.prototype;
  const descriptor = Object.getOwnPropertyDescriptor(prototype, "value");
  if (!descriptor || typeof descriptor.set !== "function") {
    throw new Error("I119_NATIVE_VALUE_SETTER_MISSING");
  }
  descriptor.set.call(control, value);
  control.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: value }));
  control.dispatchEvent(new Event("change", { bubbles: true }));
}

async function i119AppendSkill(value) {
  const control = i119SkillInput();
  i119SetNativeValue(control, value);
  for (const type of ["keydown", "keypress", "keyup"]) {
    control.dispatchEvent(new KeyboardEvent(type, {
      key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true,
    }));
  }
  control.dispatchEvent(new Event("blur", { bubbles: true }));
  for (let attempt = 0; attempt < 20; attempt += 1) {
    await i119Sleep(100);
    if (i119SkillNames().includes(value)) return;
  }
  throw new Error("I119_SKILL_APPEND_NOT_REFLECTED");
}

async function i119ReconcileSkills() {
  const u = i119RequireHH();
  const match = I119_RESUME_EDITOR.exec(u.pathname);
  if (!match || u.search || u.hash) throw new Error("I119_SKILL_ROUTE_INVALID");
  await i119RequireTargetResume(match[1]);

  const before = i119SkillNames();
  i119RequireExactSet(before, I119_SKILLS_BEFORE, "I119_SKILL_PRECONDITION_MISMATCH");
  if (before.filter((x) => x === "системные интеграции").length !== 1) {
    throw new Error("I119_OLD_SKILL_CARDINALITY_INVALID");
  }
  for (const value of I119_SKILLS_ADD) {
    if (before.includes(value)) throw new Error("I119_NEW_SKILL_ALREADY_PRESENT");
  }

  const oldWrapper = i119SkillWrappers().filter(
    (node) => (node.textContent || "").replace(/\s+/g, " ").trim() === "системные интеграции"
  );
  if (oldWrapper.length !== 1) throw new Error("I119_OLD_SKILL_WRAPPER_AMBIGUOUS");
  const deleteButtons = Array.from(
    oldWrapper[0].querySelectorAll('[data-qa="chip-delete-action"]')
  ).filter(i119Visible);
  if (deleteButtons.length !== 1) throw new Error("I119_OLD_SKILL_DELETE_AMBIGUOUS");
  deleteButtons[0].click();

  for (let attempt = 0; attempt < 20; attempt += 1) {
    await i119Sleep(100);
    if (!i119SkillNames().includes("системные интеграции")) break;
    if (attempt === 19) throw new Error("I119_OLD_SKILL_DELETE_NOT_REFLECTED");
  }
  for (const value of I119_SKILLS_ADD) await i119AppendSkill(value);

  i119RequireExactSet(i119SkillNames(), I119_SKILLS_AFTER, "I119_SKILL_POSTEDIT_MISMATCH");
  const save = i119ExactSingle('[data-qa="resume-partial-edit-save"]', "I119_SKILL_SAVE_AMBIGUOUS");
  save.click();
  await i119Sleep(2500);
  return { state: "ISSUED", mutation: "skills" };
}

function i119InputValue(qa, code) {
  const node = i119ExactSingle('[data-qa="' + qa + '"]', code);
  if (!(node instanceof HTMLInputElement)) throw new Error(code);
  return node.value.trim();
}

function i119ResumeCheckboxState() {
  const visuals = Array.from(
    document.querySelectorAll('input[type="checkbox"][aria-label]')
  ).filter((node) => node instanceof HTMLInputElement && !node.disabled);
  const state = new Map();
  const drivers = new Map();
  for (const visual of visuals) {
    const label = (visual.getAttribute("aria-label") || "").trim();
    const card = visual.closest('label[data-interactive="true"]');
    if (!label || state.has(label) || !(card instanceof HTMLLabelElement)) {
      throw new Error("I119_RESUME_CHECKBOX_IDENTITY_AMBIGUOUS");
    }
    const directInputs = Array.from(card.children).filter(
      (node) => node instanceof HTMLInputElement && node.type === "checkbox" && !node.disabled
    );
    if (directInputs.length !== 1) {
      throw new Error("I119_RESUME_CHECKBOX_DRIVER_AMBIGUOUS");
    }
    const driver = directInputs[0];
    state.set(label, driver.checked);
    drivers.set(label, driver);
  }
  return { drivers, state };
}

async function i119DetachCourseTarget(expected) {
  const u = i119RequireHH();
  const match = I119_COURSE_EDITOR.exec(u.pathname);
  if (!match || u.hash) throw new Error("I119_COURSE_ROUTE_INVALID");
  const resumeFrom = u.searchParams.get("resumeFrom");
  if (!resumeFrom || u.searchParams.size !== 1) throw new Error("I119_COURSE_QUERY_INVALID");
  await i119RequireTargetResume(resumeFrom);

  if (!expected || typeof expected.name !== "string" || typeof expected.organization !== "string" ||
      typeof expected.year !== "string") {
    throw new Error("I119_COURSE_EXPECTATION_INVALID");
  }
  const allowed = I119_ALLOWED_COURSES.get(expected.name);
  if (!allowed || allowed.organization !== expected.organization || allowed.year !== expected.year) {
    throw new Error("I119_COURSE_NOT_ALLOWLISTED");
  }

  const actualName = i119InputValue(
    "profile-education-additional-name",
    "I119_COURSE_NAME_CONTROL_INVALID"
  );
  const actualOrg = i119InputValue(
    "profile-education-additional-organization",
    "I119_COURSE_ORG_CONTROL_INVALID"
  );
  const actualYear = i119InputValue(
    "profile-education-year-input",
    "I119_COURSE_YEAR_CONTROL_INVALID"
  );
  if (actualName !== expected.name || actualOrg !== expected.organization || actualYear !== expected.year) {
    throw new Error("I119_COURSE_PRECONDITION_MISMATCH");
  }

  const before = i119ResumeCheckboxState();
  if (before.state.size !== 5) throw new Error("I119_COURSE_MEMBERSHIP_CARDINALITY_UNEXPECTED");
  if (!before.state.has("Delivery Manager") || before.state.get("Delivery Manager") !== true) {
    throw new Error("I119_TARGET_MEMBERSHIP_NOT_CHECKED");
  }
  if (Array.from(before.state.values()).some((value) => value !== true)) {
    throw new Error("I119_COURSE_MEMBERSHIP_PRECONDITION_MISMATCH");
  }
  const targetDriver = before.drivers.get("Delivery Manager");
  if (!(targetDriver instanceof HTMLInputElement)) {
    throw new Error("I119_TARGET_CHECKBOX_AMBIGUOUS");
  }

  targetDriver.click();
  await i119Sleep(250);
  const after = i119ResumeCheckboxState();
  if (after.state.get("Delivery Manager") !== false) {
    throw new Error("I119_TARGET_CHECKBOX_DID_NOT_CLEAR");
  }
  for (const [label, checked] of before.state.entries()) {
    if (label === "Delivery Manager") continue;
    if (after.state.get(label) !== checked) {
      throw new Error("I119_NON_TARGET_MEMBERSHIP_CHANGED");
    }
  }

  const save = i119ExactSingle(
    '[data-qa="profile-layout-save-button"]',
    "I119_COURSE_SAVE_AMBIGUOUS"
  );
  save.click();
  await i119Sleep(300);
  return { state: "ISSUED", mutation: "course_target_detach", item_id: match[1] };
}

async function i119Handle(message, sender) {
  if (sender.id !== chrome.runtime.id) throw new Error("I119_SENDER_INVALID");
  if (!message || message.type !== "jsos-issue119-mutate") throw new Error("I119_MESSAGE_INVALID");
  if (message.action === "reconcile_skills") return i119ReconcileSkills();
  if (message.action === "detach_course_target") return i119DetachCourseTarget(message.expected);
  throw new Error("I119_ACTION_INVALID");
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || message.type !== "jsos-issue119-mutate") return false;
  i119Handle(message, sender)
    .then((result) => sendResponse({ action: "issued", ...result }))
    .catch((error) => sendResponse({ action: "rejected", error_code: i119SafeError(error) }));
  return true;
});
