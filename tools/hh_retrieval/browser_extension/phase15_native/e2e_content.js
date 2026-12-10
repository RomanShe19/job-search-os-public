"use strict";

const E2E_EDITOR_PATH = /^\/resume\/edit\/([A-Za-z0-9_-]{8,128})\/(position|about|keySkills)\/?$/;
const E2E_SURFACES = new Set(["position", "about", "keySkills"]);
const E2E_TARGET_RESUME_ID_SHA256 =
  "c87b2ad980e520e36e9d4eca3b3aa67bb5c513428b25fecf707bd9f935253c34";
const E2E_ERROR_CODE = /^E2E_[A-Z0-9_:.-]{1,120}$/;

function e2eSameRoute(left, right) {
  try {
    const a = new URL(left);
    const b = new URL(right);
    return (
      a.protocol === b.protocol &&
      a.hostname === b.hostname &&
      a.pathname.replace(/\/$/, "") === b.pathname.replace(/\/$/, "") &&
      a.search === b.search &&
      !a.hash &&
      !b.hash
    );
  } catch (_error) {
    return false;
  }
}

async function e2eSha256Hex(value) {
  const bytes = new TextEncoder().encode(value);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (item) => item.toString(16).padStart(2, "0")).join("");
}

function e2eVisible(element) {
  if (!(element instanceof HTMLElement) || element.hidden || element.disabled) {
    return false;
  }
  const style = window.getComputedStyle(element);
  const rect = element.getBoundingClientRect();
  return (
    style.display !== "none" &&
    style.visibility !== "hidden" &&
    Number.parseFloat(style.opacity || "1") !== 0 &&
    rect.width > 0 &&
    rect.height > 0
  );
}

function e2eIdentity(element) {
  const parts = [
    element.getAttribute("name"),
    element.getAttribute("data-qa"),
    element.getAttribute("aria-label"),
    element.getAttribute("placeholder"),
    element.getAttribute("id"),
  ];
  return parts
    .filter((value) => typeof value === "string")
    .join(" ")
    .toLowerCase();
}

function e2eStructuralFingerprint(element) {
  return [
    element.tagName.toLowerCase(),
    (element.getAttribute("type") || "").toLowerCase(),
    element.getAttribute("name") || "",
    element.getAttribute("data-qa") || "",
  ].join(":");
}

function e2eTextControls() {
  return Array.from(document.querySelectorAll("input, textarea")).filter((element) => {
    if (!e2eVisible(element)) {
      return false;
    }
    if (element instanceof HTMLTextAreaElement) {
      return true;
    }
    if (!(element instanceof HTMLInputElement)) {
      return false;
    }
    return ["text", "search", ""].includes((element.type || "").toLowerCase());
  });
}

function e2eScoreControl(element, surface) {
  const identity = e2eIdentity(element);
  let score = 0;
  const weightedTokens =
    surface === "position"
      ? [["resume-title", 12], ["title", 8], ["profession", 6], ["position", 2]]
      : surface === "about"
        ? [["about", 10], ["summary", 8], ["description", 4]]
        : [["keyskill", 10], ["key-skill", 10], ["skill", 4]];
  for (const [token, weight] of weightedTokens) {
    if (identity.includes(token)) {
      score += weight;
    }
  }
  if (surface === "about" && element instanceof HTMLTextAreaElement) {
    score += 3;
  }
  if (element.getAttribute("data-qa")) {
    score += 1;
  }
  return score;
}

function e2eSelectControl(surface) {
  const controls = e2eTextControls();
  const ranked = controls
    .map((element) => ({ element, score: e2eScoreControl(element, surface) }))
    .sort((left, right) => right.score - left.score);
  if (!ranked.length) {
    throw new Error("E2E_CONTROL_NOT_FOUND");
  }
  const bestScore = ranked[0].score;
  const best = ranked.filter((item) => item.score === bestScore);
  if (bestScore <= 0) {
    if (surface === "about") {
      const textareas = controls.filter((item) => item instanceof HTMLTextAreaElement);
      if (textareas.length === 1) {
        return textareas[0];
      }
    }
    if (controls.length === 1) {
      return controls[0];
    }
    throw new Error("E2E_CONTROL_IDENTITY_UNPROVEN");
  }
  if (best.length !== 1) {
    throw new Error("E2E_CONTROL_AMBIGUOUS");
  }
  return best[0].element;
}

function e2eSetNativeValue(control, value) {
  const prototype =
    control instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : HTMLInputElement.prototype;
  const descriptor = Object.getOwnPropertyDescriptor(prototype, "value");
  if (!descriptor || typeof descriptor.set !== "function") {
    throw new Error("E2E_NATIVE_VALUE_SETTER_MISSING");
  }
  descriptor.set.call(control, value);
  control.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: value }));
  control.dispatchEvent(new Event("change", { bubbles: true }));
}

function e2eSubmitScore(element) {
  const identity = e2eIdentity(element);
  const text = (element.textContent || element.getAttribute("value") || "").trim().toLowerCase();
  let score = 0;
  for (const token of ["save", "submit", "сохран"]) {
    if (identity.includes(token)) {
      score += 5;
    }
    if (text.includes(token)) {
      score += 5;
    }
  }
  if ((element.getAttribute("type") || "").toLowerCase() === "submit") {
    score += 2;
  }
  if (element.getAttribute("data-qa")) {
    score += 1;
  }
  return score;
}

function e2eSelectSubmitter(control) {
  const localRoot = control.form || control.closest("form");
  const roots = localRoot instanceof HTMLFormElement ? [localRoot, document] : [document];
  for (const root of roots) {
    const candidates = Array.from(
      root.querySelectorAll('button, input[type="submit"], input[type="button"]'),
    ).filter((element) => e2eVisible(element));
    const ranked = candidates
      .map((element) => ({ element, score: e2eSubmitScore(element) }))
      .filter((item) => item.score > 0)
      .sort((left, right) => right.score - left.score);
    if (!ranked.length) {
      continue;
    }
    const bestScore = ranked[0].score;
    const best = ranked.filter((item) => item.score === bestScore);
    if (best.length === 1) {
      return best[0].element;
    }
  }
  return null;
}

function e2eSubmitEditor(control) {
  const submitter = e2eSelectSubmitter(control);
  if (submitter instanceof HTMLElement) {
    setTimeout(() => submitter.click(), 100);
    return e2eStructuralFingerprint(submitter);
  }
  const form = control.form || control.closest("form");
  if (form instanceof HTMLFormElement && typeof form.requestSubmit === "function") {
    setTimeout(() => form.requestSubmit(), 100);
    return "form:requestSubmit";
  }
  throw new Error("E2E_SUBMIT_CONTROL_NOT_FOUND");
}

function e2eAppendSkill(control, value) {
  e2eSetNativeValue(control, value);
  for (const type of ["keydown", "keypress", "keyup"]) {
    control.dispatchEvent(
      new KeyboardEvent(type, {
        key: "Enter",
        code: "Enter",
        keyCode: 13,
        which: 13,
        bubbles: true,
        cancelable: true,
      }),
    );
  }
  control.dispatchEvent(new Event("blur", { bubbles: true }));
}

function e2eSafeErrorCode(error) {
  const value = error instanceof Error ? error.message : "";
  return E2E_ERROR_CODE.test(value) ? value : "E2E_CONTENT_SCRIPT_REJECTED";
}

async function e2eHandleWrite(message, sender) {
  if (sender.id !== chrome.runtime.id) {
    throw new Error("E2E_SENDER_INVALID");
  }
  if (
    typeof message.expectedUrl !== "string" ||
    typeof message.surface !== "string" ||
    !E2E_SURFACES.has(message.surface) ||
    typeof message.value !== "string" ||
    typeof message.mode !== "string" ||
    !e2eSameRoute(window.location.href, message.expectedUrl)
  ) {
    throw new Error("E2E_MESSAGE_INVALID");
  }
  const parsed = new URL(window.location.href);
  const match = E2E_EDITOR_PATH.exec(parsed.pathname);
  if (!match || match[2] !== message.surface || parsed.hostname !== "hh.ru") {
    throw new Error("E2E_ROUTE_INVALID");
  }
  const resumeFingerprint = await e2eSha256Hex(match[1]);
  if (resumeFingerprint !== E2E_TARGET_RESUME_ID_SHA256) {
    throw new Error("E2E_TARGET_RESUME_MISMATCH");
  }
  const control = e2eSelectControl(message.surface);
  if (message.surface === "keySkills") {
    if (message.mode !== "append_skill") {
      throw new Error("E2E_KEY_SKILL_MODE_INVALID");
    }
    e2eAppendSkill(control, message.value);
  } else {
    if (message.mode !== "replace") {
      throw new Error("E2E_REPLACE_MODE_INVALID");
    }
    e2eSetNativeValue(control, message.value);
  }
  const submitFingerprint = e2eSubmitEditor(control);
  return {
    action: "issued",
    control_fingerprint: e2eStructuralFingerprint(control),
    submit_fingerprint: submitFingerprint,
  };
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || message.type !== "resume-e2e-write-editor") {
    return false;
  }
  e2eHandleWrite(message, sender)
    .then((result) => sendResponse(result))
    .catch((error) => sendResponse({ action: "rejected", error_code: e2eSafeErrorCode(error) }));
  return true;
});
