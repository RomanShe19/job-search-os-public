"use strict";

const LOOPBACK_BASE = "http://127.0.0.1:9233";
const CONTRACT_HEADER = "X-JobSearchOS-Phase15";
const CONTRACT_VALUE = "browser-native-v1";
const M23_RUNTIME_VERSION = "0.2.4";
const M23_WAKE_PAGE = "m23_wake.html";
const M23_WORKER_CONTRACT = "m23-get-only-worker-v1";
const M49_DIRECT_CONTRACT = "m49-direct-worker-v1";
const M49_SEMANTIC_SUBJECT = "31fabaa0eff85a49fc769d3afe6c6941cacdc39f";
const M49_SESSION_ID = /^m49-[A-Za-z0-9_-]{16,96}$/;
const M49_MAX_REPLAY_IDS = 8;
const GET_ONLY_MAX_HTML_BYTES = 16 * 1024 * 1024;
const GET_ONLY_RESUME_ID = /^[A-Za-z0-9_-]{8,128}$/;
const GET_ONLY_ITEM_ID = /^[A-Za-z0-9_-]{1,128}$/;
const GET_ONLY_RESUME_PATH = /^\/resume\/[A-Za-z0-9_-]{8,128}\/?$/;
const GET_ONLY_RESUME_EDITOR_PATH = /^\/resume\/edit\/[A-Za-z0-9_-]{8,128}\/(?:position|keySkills|about|certificate\/[0-9]{1,6})\/?$/;
const GET_ONLY_PROFILE_EDITOR_PATH = /^\/profile\/edit\/(?:experience|primaryEducation|additionalEducation)\/[A-Za-z0-9_-]{1,128}\/?$/;
const GET_ONLY_RESUME_CREATE_PATH = "/applicant/resumes/new";
const M23_MAX_COMMANDS_PER_WAKE = 16;
const HH_FILTER = {
  urls: ["https://hh.ru/*", "https://*.hh.ru/*"],
  types: ["main_frame"],
};
const lastStatusByTab = new Map();
const ownedWorkTabs = new Set();
const m49AcceptedSessionIds = [];
let m23SessionBusy = false;
let m49ActiveSessionId = null;

class M23CaptureError extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

chrome.webRequest.onCompleted.addListener((details) => {
  if (details.tabId < 0) {
    return;
  }
  lastStatusByTab.set(details.tabId, {
    url: details.url,
    statusCode: details.statusCode,
  });
}, HH_FILTER);

chrome.tabs.onRemoved.addListener((tabId) => {
  lastStatusByTab.delete(tabId);
  ownedWorkTabs.delete(tabId);
});

function sameDocumentUrl(left, right) {
  try {
    const a = new URL(left);
    const b = new URL(right);
    a.hash = "";
    b.hash = "";
    return a.href === b.href;
  } catch (_error) {
    return false;
  }
}

function allowedProfileEditorQuery(target) {
  if (!GET_ONLY_PROFILE_EDITOR_PATH.test(target.pathname)) {
    return false;
  }
  const entries = Array.from(target.searchParams.entries());
  return (
    entries.length === 1 &&
    entries[0][0] === "resumeFrom" &&
    GET_ONLY_RESUME_ID.test(entries[0][1])
  );
}

function allowedResumeCreateQuery(target) {
  if (target.pathname !== GET_ONLY_RESUME_CREATE_PATH) {
    return false;
  }
  const entries = Array.from(target.searchParams.entries());
  if (entries.length !== 2) {
    return false;
  }
  const params = new Map(entries);
  return (
    params.size === 2 &&
    params.get("hhtmFrom") === "resume_profile_front" &&
    params.get("hhtmFromLabel") === "create_resume_header"
  );
}

function requireAllowedHHGetUrl(value) {
  const target = new URL(value);
  const allowedPort = target.port === "" || target.port === "443";
  const noQueryPath =
    target.pathname === "/applicant/profile/me" ||
    GET_ONLY_RESUME_PATH.test(target.pathname) ||
    GET_ONLY_RESUME_EDITOR_PATH.test(target.pathname);
  const profileEditor = allowedProfileEditorQuery(target);
  const resumeCreate = allowedResumeCreateQuery(target);
  const draftQuery = Array.from(target.searchParams.entries());
  const resumeDraft = target.pathname === "/profile/resume" && draftQuery.length === 1 && draftQuery[0][0] === "resume" && GET_ONLY_RESUME_ID.test(draftQuery[0][1]);
  const allowedPathAndQuery =
    (noQueryPath && target.search === "") || profileEditor || resumeCreate || resumeDraft;
  if (
    target.protocol !== "https:" ||
    target.hostname.toLowerCase() !== "hh.ru" ||
    !allowedPort ||
    !allowedPathAndQuery ||
    target.hash !== "" ||
    target.username !== "" ||
    target.password !== ""
  ) {
    throw new Error("GET-only capture target is outside the accepted HH resume boundary");
  }
  if (profileEditor) {
    const match = GET_ONLY_PROFILE_EDITOR_PATH.exec(target.pathname);
    if (!match || !GET_ONLY_ITEM_ID.test(target.pathname.split("/").filter(Boolean).at(-1))) {
      throw new Error("GET-only profile editor target is invalid");
    }
  }
  return target.href;
}

function requireM49GetMethod(method) {
  if (method !== "GET") {
    throw new M23CaptureError("M49_HH_NON_GET_REJECTED");
  }
  return method;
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
    throw new Error(`loopback status ${response.status}`);
  }
  return response.json();
}

async function readResponseTextBounded(response) {
  const declaredLength = response.headers.get("content-length");
  if (declaredLength !== null) {
    const parsedLength = Number.parseInt(declaredLength, 10);
    if (Number.isFinite(parsedLength) && parsedLength > GET_ONLY_MAX_HTML_BYTES) {
      throw new M23CaptureError("M23_EXTENSION_RESPONSE_TOO_LARGE");
    }
  }
  const decoder = new TextDecoder("utf-8", { fatal: true });
  if (!response.body) {
    const body = await response.arrayBuffer();
    if (body.byteLength > GET_ONLY_MAX_HTML_BYTES) {
      throw new M23CaptureError("M23_EXTENSION_RESPONSE_TOO_LARGE");
    }
    try {
      return decoder.decode(body);
    } catch (_error) {
      throw new M23CaptureError("M23_EXTENSION_RESPONSE_ENCODING_INVALID");
    }
  }
  const reader = response.body.getReader();
  const parts = [];
  let totalBytes = 0;
  while (true) {
    const result = await reader.read();
    if (result.done) {
      break;
    }
    const chunk = result.value;
    if (!(chunk instanceof Uint8Array)) {
      throw new M23CaptureError("M23_EXTENSION_RESPONSE_READ_FAILED");
    }
    totalBytes += chunk.byteLength;
    if (totalBytes > GET_ONLY_MAX_HTML_BYTES) {
      try {
        await reader.cancel();
      } catch (_error) {
      }
      throw new M23CaptureError("M23_EXTENSION_RESPONSE_TOO_LARGE");
    }
    try {
      parts.push(decoder.decode(chunk, { stream: true }));
    } catch (_error) {
      throw new M23CaptureError("M23_EXTENSION_RESPONSE_ENCODING_INVALID");
    }
  }
  try {
    parts.push(decoder.decode());
  } catch (_error) {
    throw new M23CaptureError("M23_EXTENSION_RESPONSE_ENCODING_INVALID");
  }
  return parts.join("");
}

async function reportM49HHObservation(command, response) {
  if (m49ActiveSessionId === null) {
    return;
  }
  await loopbackFetch("/m49-hh-observation", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: m49ActiveSessionId,
      request_id: command.request_id,
      method: "GET",
      status_code: response.status,
    }),
  });
}

async function submitGetOnlyCapture(command) {
  if (!command || !Number.isInteger(command.request_id) || typeof command.url !== "string") {
    throw new Error("GET-only capture command is malformed");
  }
  const url = requireAllowedHHGetUrl(command.url);
  requireM49GetMethod("GET");
  let response;
  try {
    response = await fetch(url, {
      method: "GET",
      credentials: "include",
      redirect: "follow",
      cache: "no-store",
      referrerPolicy: "no-referrer",
      headers: { Accept: "text/html,application/xhtml+xml" },
    });
  } catch (_error) {
    throw new M23CaptureError("M23_EXTENSION_HH_FETCH_FAILED");
  }
  let html;
  try {
    html = await readResponseTextBounded(response);
  } catch (error) {
    if (error instanceof M23CaptureError) {
      throw error;
    }
    throw new M23CaptureError("M23_EXTENSION_RESPONSE_READ_FAILED");
  }
  try {
    await reportM49HHObservation(command, response);
    return await loopbackFetch("/capture", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        request_id: command.request_id,
        final_url: response.url,
        status_code: response.status,
        html,
      }),
    });
  } catch (_error) {
    throw new M23CaptureError("M23_EXTENSION_CAPTURE_DELIVERY_REJECTED");
  }
}

async function reportGetOnlyFailure(requestId, errorCode) {
  return loopbackFetch("/m23-error", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ request_id: requestId, error_code: errorCode }),
  });
}

async function runM23GetOnlySession() {
  if (m23SessionBusy) {
    return;
  }
  m23SessionBusy = true;
  try {
    await loopbackFetch("/m23-worker-ready", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        extension_id: chrome.runtime.id,
        version: M23_RUNTIME_VERSION,
        contract: M23_WORKER_CONTRACT,
      }),
    });
    for (let index = 0; index < M23_MAX_COMMANDS_PER_WAKE; index += 1) {
      const command = await loopbackFetch("/get-only-command");
      if (!command || command.action === "wait") {
        return;
      }
      if (command.action !== "fetch_get") {
        throw new M23CaptureError("M23_EXTENSION_COMMAND_INVALID");
      }
      try {
        await submitGetOnlyCapture(command);
      } catch (error) {
        const errorCode = error instanceof M23CaptureError ? error.code : "M23_EXTENSION_RESPONSE_READ_FAILED";
        await reportGetOnlyFailure(command.request_id, errorCode);
        return;
      }
    }
  } catch (_error) {
  } finally {
    m23SessionBusy = false;
  }
}

function rememberM49SessionId(sessionId) {
  m49AcceptedSessionIds.push(sessionId);
  while (m49AcceptedSessionIds.length > M49_MAX_REPLAY_IDS) {
    m49AcceptedSessionIds.shift();
  }
}

function validateM49DirectCommand(command) {
  return Boolean(
    command &&
      command.action === "start_get_only" &&
      command.contract === M49_DIRECT_CONTRACT &&
      command.semantic_subject === M49_SEMANTIC_SUBJECT &&
      typeof command.session_id === "string" &&
      M49_SESSION_ID.test(command.session_id),
  );
}

async function reportM49DirectStart(command, status, reason) {
  try {
    await loopbackFetch("/m49-direct-start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: command && typeof command.session_id === "string" ? command.session_id : null,
        contract: M49_DIRECT_CONTRACT,
        semantic_subject: M49_SEMANTIC_SUBJECT,
        extension_id: chrome.runtime.id,
        version: M23_RUNTIME_VERSION,
        status,
        reason,
      }),
    });
    return true;
  } catch (_error) {
    return false;
  }
}

function handleM49DirectCommand(command) {
  if (!validateM49DirectCommand(command)) {
    void reportM49DirectStart(command, "rejected", "invalid_command");
    return false;
  }
  if (m49AcceptedSessionIds.includes(command.session_id)) {
    void reportM49DirectStart(command, "rejected", "replay");
    return false;
  }
  if (m23SessionBusy || m49ActiveSessionId !== null) {
    void reportM49DirectStart(command, "rejected", "busy");
    return false;
  }
  rememberM49SessionId(command.session_id);
  m49ActiveSessionId = command.session_id;
  void reportM49DirectStart(command, "accepted", "direct_f0_poll")
    .then((acknowledged) => (acknowledged ? runM23GetOnlySession() : undefined))
    .finally(() => {
      m49ActiveSessionId = null;
    });
  return true;
}

function closeAcceptedOwnedTab(tabId) {
  if (tabId < 0 || !ownedWorkTabs.has(tabId)) {
    return;
  }
  ownedWorkTabs.delete(tabId);
  lastStatusByTab.delete(tabId);
  try {
    chrome.tabs.remove(tabId, () => {
      void chrome.runtime.lastError;
    });
  } catch (_error) {
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || typeof message.type !== "string") {
    return false;
  }

  if (message.type === "m23-wake") {
    const expectedWakeUrl = chrome.runtime.getURL(M23_WAKE_PAGE);
    if (
      sender.id !== chrome.runtime.id ||
      sender.url !== expectedWakeUrl ||
      message.version !== M23_RUNTIME_VERSION
    ) {
      sendResponse({ action: "rejected", version: M23_RUNTIME_VERSION });
      return false;
    }
    runM23GetOnlySession()
      .then(() => sendResponse({ action: "completed", version: M23_RUNTIME_VERSION }))
      .catch(() => sendResponse({ action: "retry", version: M23_RUNTIME_VERSION }));
    return true;
  }

  if (message.type === "phase15-poll") {
    const currentUrl = typeof message.currentUrl === "string" ? message.currentUrl : "";
    const tabId = sender.tab && Number.isInteger(sender.tab.id) ? sender.tab.id : -1;
    loopbackFetch(`/command?current_url=${encodeURIComponent(currentUrl)}`)
      .then((response) => {
        if (response && response.action === "start_get_only") {
          handleM49DirectCommand(response);
          sendResponse({ action: "wait" });
          return;
        }
        if (response && response.action === "navigate" && tabId >= 0) {
          ownedWorkTabs.add(tabId);
        }
        sendResponse(response);
      })
      .catch(() => sendResponse({ action: "wait" }));
    return true;
  }

  if (message.type === "phase15-capture") {
    const tabId = sender.tab && Number.isInteger(sender.tab.id) ? sender.tab.id : -1;
    const observed = lastStatusByTab.get(tabId);
    let statusCode = Number.isInteger(message.statusCode) ? message.statusCode : null;
    if (observed && sameDocumentUrl(observed.url, message.finalUrl)) {
      statusCode = observed.statusCode;
    }
    const payload = {
      request_id: message.requestId,
      final_url: message.finalUrl,
      status_code: statusCode,
      html: message.html,
    };
    loopbackFetch("/capture", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
      .then((response) => {
        sendResponse(response);
        if (response && response.action === "accepted") {
          closeAcceptedOwnedTab(tabId);
        }
      })
      .catch(() => sendResponse({ action: "retry" }));
    return true;
  }

  return false;
});
