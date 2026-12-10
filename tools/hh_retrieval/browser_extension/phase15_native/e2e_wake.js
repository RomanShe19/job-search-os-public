"use strict";

const LOOPBACK_BASE = "http://127.0.0.1:9233";
const CONTRACT_HEADER = "X-JobSearchOS-Phase15";
const CONTRACT_VALUE = "browser-native-v1";
const EXPECTED_VERSION = "0.2.4";
const E2E_WORKER_CONTRACT = "resume-e2e-write-page-v1";
const MAX_COMMANDS_PER_WAKE = 3;
const RESUME_EDITOR_PATH = /^\/resume\/edit\/[A-Za-z0-9_-]{8,128}\/(position|about|keySkills)\/?$/;
const ALLOWED_SURFACES = new Set(["position", "about", "keySkills"]);
const E2E_ERROR_CODE = /^E2E_[A-Z0-9_:.-]{1,120}$/;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function safeErrorCode(error) {
  const value = error instanceof Error ? error.message : "";
  return E2E_ERROR_CODE.test(value) ? value : "E2E_EXTENSION_WRITE_FAILED";
}

async function loopbackFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set(CONTRACT_HEADER, CONTRACT_VALUE);
  const response = await fetch(`${LOOPBACK_BASE}${path}`, {
    ...options,
    headers,
    cache: "no-store",
  });
  if (!response.ok) {
    throw new Error(`E2E_LOOPBACK_STATUS_${response.status}`);
  }
  return response.json();
}

async function reportReady() {
  const payload = {
    extension_id: chrome.runtime.id,
    version: chrome.runtime.getManifest().version,
  };
  await loopbackFetch("/e2e-page-ready", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  await loopbackFetch("/e2e-worker-ready", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...payload, contract: E2E_WORKER_CONTRACT }),
  });
}

function requireAllowedEditorUrl(value, surface) {
  if (typeof value !== "string" || !ALLOWED_SURFACES.has(surface)) {
    throw new Error("E2E_WRITE_COMMAND_MALFORMED");
  }
  const target = new URL(value);
  const match = RESUME_EDITOR_PATH.exec(target.pathname);
  if (
    target.protocol !== "https:" ||
    target.hostname.toLowerCase() !== "hh.ru" ||
    (target.port !== "" && target.port !== "443") ||
    target.search !== "" ||
    target.hash !== "" ||
    target.username !== "" ||
    target.password !== "" ||
    !match ||
    match[1] !== surface
  ) {
    throw new Error("E2E_WRITE_TARGET_OUTSIDE_BOUNDARY");
  }
  return target.href;
}

function tabsCreate(properties) {
  return new Promise((resolve, reject) => {
    chrome.tabs.create(properties, (tab) => {
      const error = chrome.runtime.lastError;
      if (error) {
        reject(new Error("E2E_TAB_CREATE_FAILED"));
        return;
      }
      resolve(tab);
    });
  });
}

function tabsGet(tabId) {
  return new Promise((resolve, reject) => {
    chrome.tabs.get(tabId, (tab) => {
      const error = chrome.runtime.lastError;
      if (error) {
        reject(new Error("E2E_TAB_GET_FAILED"));
        return;
      }
      resolve(tab);
    });
  });
}

function tabsRemove(tabId) {
  return new Promise((resolve) => {
    chrome.tabs.remove(tabId, () => {
      void chrome.runtime.lastError;
      resolve();
    });
  });
}

function tabsSendMessage(tabId, message) {
  return new Promise((resolve, reject) => {
    chrome.tabs.sendMessage(tabId, message, (response) => {
      const error = chrome.runtime.lastError;
      if (error) {
        reject(new Error("E2E_CONTENT_MESSAGE_TRANSPORT_FAILED"));
        return;
      }
      resolve(response);
    });
  });
}

async function waitForLoadedTab(tabId, expectedUrl) {
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    const tab = await tabsGet(tabId);
    if (tab.status === "complete" && typeof tab.url === "string") {
      const actual = new URL(tab.url);
      const expected = new URL(expectedUrl);
      const sameRoute =
        actual.protocol === expected.protocol &&
        actual.hostname === expected.hostname &&
        actual.pathname.replace(/\/$/, "") === expected.pathname.replace(/\/$/, "") &&
        actual.search === expected.search;
      if (sameRoute) {
        return tab;
      }
      if (actual.hostname !== "hh.ru") {
        throw new Error("E2E_EDITOR_NAVIGATION_OUTSIDE_HH");
      }
      if (actual.pathname.startsWith("/account/")) {
        throw new Error("E2E_EDITOR_NAVIGATION_ACCOUNT_CHALLENGE");
      }
    }
    await sleep(250);
  }
  throw new Error("E2E_EDITOR_ROUTE_TIMEOUT");
}

async function sendWriteCommandWithRetry(tabId, payload) {
  let lastError = null;
  for (let attempt = 0; attempt < 20; attempt += 1) {
    try {
      const response = await tabsSendMessage(tabId, payload);
      if (response && response.action === "issued") {
        return response;
      }
      if (response && response.action === "rejected") {
        const code = E2E_ERROR_CODE.test(response.error_code || "")
          ? response.error_code
          : "E2E_CONTENT_SCRIPT_REJECTED";
        throw new Error(code);
      }
      throw new Error("E2E_CONTENT_RESPONSE_INVALID");
    } catch (error) {
      lastError = error;
      const code = safeErrorCode(error);
      if (code !== "E2E_CONTENT_MESSAGE_TRANSPORT_FAILED") {
        throw error;
      }
      await sleep(250);
    }
  }
  throw lastError || new Error("E2E_CONTENT_MESSAGE_TIMEOUT");
}

async function executeWriteCommand(command) {
  if (
    !command ||
    !Number.isInteger(command.request_id) ||
    typeof command.surface !== "string" ||
    typeof command.value !== "string" ||
    typeof command.mode !== "string"
  ) {
    throw new Error("E2E_WRITE_COMMAND_MALFORMED");
  }
  const url = requireAllowedEditorUrl(command.url, command.surface);
  if (command.value.length < 1 || command.value.length > 10000) {
    throw new Error("E2E_WRITE_VALUE_OUTSIDE_BOUNDARY");
  }
  if (
    (command.surface === "keySkills" && command.mode !== "append_skill") ||
    (command.surface !== "keySkills" && command.mode !== "replace")
  ) {
    throw new Error("E2E_WRITE_MODE_OUTSIDE_BOUNDARY");
  }

  let tabId = -1;
  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) {
      throw new Error("E2E_TAB_CREATE_FAILED");
    }
    tabId = tab.id;
    await waitForLoadedTab(tabId, url);
    const result = await sendWriteCommandWithRetry(tabId, {
      type: "resume-e2e-write-editor",
      requestId: command.request_id,
      expectedUrl: url,
      surface: command.surface,
      mode: command.mode,
      value: command.value,
    });
    await sleep(5000);
    return {
      action: "issued",
      surface: command.surface,
      control_fingerprint: result.control_fingerprint || null,
      submit_fingerprint: result.submit_fingerprint || null,
    };
  } finally {
    if (tabId >= 0) {
      await tabsRemove(tabId);
    }
  }
}

async function reportResult(requestId, payload) {
  await loopbackFetch("/e2e-result", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ request_id: requestId, ...payload }),
  });
}

async function runSession() {
  if (chrome.runtime.getManifest().version !== EXPECTED_VERSION) {
    return;
  }
  await reportReady();
  for (let index = 0; index < MAX_COMMANDS_PER_WAKE; index += 1) {
    const command = await loopbackFetch("/e2e-command");
    if (!command || command.action === "wait") {
      return;
    }
    if (command.action !== "write_editor") {
      throw new Error("E2E_COMMAND_ACTION_INVALID");
    }
    try {
      const result = await executeWriteCommand(command);
      await reportResult(command.request_id, { state: "ISSUED", ...result });
    } catch (error) {
      await reportResult(command.request_id, {
        state: "FAILED",
        surface: command.surface,
        error_code: safeErrorCode(error),
      });
      return;
    }
  }
}

void runSession().catch(() => {
  // The local E2E controller remains fail-closed and reports only bounded error codes.
});
