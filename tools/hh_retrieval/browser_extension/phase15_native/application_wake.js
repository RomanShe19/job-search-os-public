"use strict";

const LOOPBACK_BASE = "http://127.0.0.1:9234";
const CONTRACT_HEADER = "X-JobSearchOS-Phase15";
const CONTRACT_VALUE = "browser-native-v1";
const EXPECTED_VERSION = "0.2.4";
const APP_CONTRACT = "hh-application-surface-v2";
const APP_ERROR_CODE = /^(?:APP|ITEM)_[A-Z0-9_:.-]{1,120}$/;
const TARGET_FINGERPRINT = /^sha256:[0-9a-f]{64}$/;
const LEGACY_SENT_NONCANONICAL_FINGERPRINT =
  "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62";
const FORBIDDEN_E2E_FINGERPRINT =
  "sha256:c87b2ad980e520e36e9d4eca3b3aa67bb5c513428b25fecf707bd9f935253c34";
const VACANCY_ID = /^[1-9][0-9]{5,15}$/;
const SUBMISSION_ID = /^SUB-\d{4,}$/;
const RESUME_ID = /^[A-Za-z0-9_-]{8,128}$/;

let activeBinding = null;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function safeCode(error) {
  const value = error instanceof Error ? error.message : "";
  return APP_ERROR_CODE.test(value) ? value : "APP_EXTENSION_FAILED";
}

function requireAcceptedTargetFingerprint(value) {
  if (typeof value !== "string" || !TARGET_FINGERPRINT.test(value)) {
    throw new Error("APP_TARGET_FINGERPRINT_INVALID");
  }
  if (value === FORBIDDEN_E2E_FINGERPRINT) {
    throw new Error("APP_FORBIDDEN_RESUME_TARGET");
  }
  if (value === LEGACY_SENT_NONCANONICAL_FINGERPRINT) {
    throw new Error("APP_LEGACY_SENT_RESUME_BLOCKED");
  }
}

async function loopbackFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set(CONTRACT_HEADER, CONTRACT_VALUE);
  const response = await fetch(LOOPBACK_BASE + path, {
    ...options,
    headers,
    cache: "no-store",
  });
  if (!response.ok) throw new Error("APP_LOOPBACK_STATUS_" + response.status);
  return response.json();
}

async function reportReady() {
  await loopbackFetch("/application-page-ready", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      extension_id: chrome.runtime.id,
      version: chrome.runtime.getManifest().version,
      contract: APP_CONTRACT,
    }),
  });
}

function requireApplicationUrl(value, vacancyId) {
  const target = new URL(value);
  if (
    target.protocol !== "https:" ||
    target.hostname.toLowerCase() !== "hh.ru" ||
    target.pathname.replace(/\/$/, "") !== "/applicant/vacancy_response" ||
    target.searchParams.get("vacancyId") !== vacancyId ||
    target.searchParams.size !== 1 ||
    !VACANCY_ID.test(vacancyId)
  ) {
    throw new Error("APP_TARGET_OUTSIDE_BOUNDARY");
  }
  return target.href;
}

function requireVacancyPopupUrl(value, vacancyId) {
  const target = new URL(value);
  if (target.origin !== "https://hh.ru" ||
      target.pathname !== "/vacancy/" + vacancyId ||
      target.search || target.hash ||
      !VACANCY_ID.test(vacancyId)) {
    throw new Error("APP_POPUP_TARGET_OUTSIDE_BOUNDARY");
  }
  return target.href;
}

function requireResumeCreateUrl(value, allowDraft = false) {
  const draft = new URL(value);
  if (allowDraft && draft.origin === "https://hh.ru" && draft.pathname === "/profile/resume" && draft.searchParams.size === 1 && /^[A-Za-z0-9_-]{8,128}$/.test(draft.searchParams.get("resume") || "") && !draft.hash && !draft.username && !draft.password) return draft.href;
  const target = new URL(value);
  if (
    target.protocol !== "https:" ||
    target.hostname.toLowerCase() !== "hh.ru" ||
    target.pathname.replace(/\/$/, "") !== "/applicant/resumes/new" ||
    target.searchParams.get("hhtmFrom") !== "resume_profile_front" ||
    target.searchParams.get("hhtmFromLabel") !== "create_resume_header" ||
    target.searchParams.size !== 2 ||
    target.hash !== "" ||
    target.username !== "" ||
    target.password !== ""
  ) {
    throw new Error("APP_RESUME_CREATE_TARGET_OUTSIDE_BOUNDARY");
  }
  return target.href;
}

function acceptedResumeCreateFinalUrl(value) {
  const target = new URL(value);
  const path = target.pathname.replace(/\/$/, "");
  return (
    target.protocol === "https:" &&
    target.hostname.toLowerCase() === "hh.ru" &&
    (path === "/applicant/resumes/new" ||
      path === "/profile/resume/professional_role") &&
    target.hash === "" &&
    target.username === "" &&
    target.password === ""
  );
}

function tabsCreate(properties) {
  return new Promise((resolve, reject) => {
    chrome.tabs.create(properties, (tab) => {
      const error = chrome.runtime.lastError;
      if (error) return reject(new Error("APP_TAB_CREATE_FAILED"));
      resolve(tab);
    });
  });
}

function tabsGet(tabId) {
  return new Promise((resolve, reject) => {
    chrome.tabs.get(tabId, (tab) => {
      const error = chrome.runtime.lastError;
      if (error) return reject(new Error("APP_TAB_GET_FAILED"));
      resolve(tab);
    });
  });
}

function tabsUpdate(tabId, properties) {
  return new Promise((resolve, reject) => {
    chrome.tabs.update(tabId, properties, (tab) => {
      const error = chrome.runtime.lastError;
      if (error) return reject(new Error("APP_TAB_UPDATE_FAILED"));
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

function tabsSendMessage(tabId, payload) {
  return new Promise((resolve, reject) => {
    chrome.tabs.sendMessage(tabId, payload, (response) => {
      const error = chrome.runtime.lastError;
      if (error) return reject(new Error("APP_CONTENT_MESSAGE_TRANSPORT_FAILED"));
      resolve(response);
    });
  });
}

async function tabsSendMessageBounded(
  tabId,
  payload,
  timeoutMs,
  timeoutCode
) {
  return await Promise.race([
    tabsSendMessage(tabId, payload),
    sleep(timeoutMs).then(() => {
      throw new Error(timeoutCode);
    }),
  ]);
}

async function activateFocusedResumeControl(tabId) {
  const response = await tabsSendMessageBounded(
    tabId,
    { type: "jsos-resume-create-activate-focused-control" },
    3000,
    "APP_RESUME_CREATE_FOCUSED_ACTIVATION_TIMEOUT"
  );
  if (!response || response.action !== "resume_create_focused_control_activated") {
    throw new Error(response && APP_ERROR_CODE.test(response.error_code || "")
      ? response.error_code : "APP_RESUME_CREATE_FOCUSED_ACTIVATION_UNPROVEN");
  }
}

async function waitForApplicationTab(tabId, expectedUrl, readiness = null) {
  const expected = new URL(expectedUrl);
  const deadline = Date.now() + 45000;
  let lastTabState = "APP_TAB_STATE_UNAVAILABLE";
  while (Date.now() < deadline) {
    const tab = await tabsGet(tabId);
    lastTabState = "APP_TAB_URL_UNAVAILABLE";
    if (tab.status === "complete" && typeof tab.url === "string") {
      const actual = new URL(tab.url);
      const sameHost = actual.hostname.toLowerCase() === "hh.ru";
      const samePath = actual.pathname.replace(/\/$/, "") === expected.pathname.replace(/\/$/, "");
      const sameVacancy = actual.searchParams.get("vacancyId") === expected.searchParams.get("vacancyId");
      lastTabState = "APP_TAB_COMPLETE_HOST_" + (sameHost ? "YES" : "NO") +
        "_PATH_" + (samePath ? "YES" : "NO") + "_VACANCY_" + (sameVacancy ? "YES" : "NO");
      if (!sameHost) throw new Error("APP_NAVIGATION_OUTSIDE_HH");
      if (actual.pathname.startsWith("/account/login") || actual.pathname.startsWith("/account/captcha")) {
        throw new Error("APP_SESSION_CHALLENGE");
      }
      if (samePath && sameVacancy) return;
    } else {
      lastTabState = tab.status === "loading" ? "APP_TAB_LOADING" : "APP_TAB_STATUS_OTHER";
      if (readiness !== null && tab.status === "loading" && typeof tab.url === "string" &&
          new URL(tab.url).href === expected.href) {
        const remaining = deadline - Date.now();
        if (remaining <= 0) break;
        try {
          const response = await tabsSendMessageBounded(tabId, {
            type: "jsos-application-prepare-document-ready", vacancyId: readiness.vacancyId,
          }, Math.min(1000, remaining), "APP_DOCUMENT_READINESS_PING_TIMEOUT");
          if (response?.action === "rejected") throw new Error(
            APP_ERROR_CODE.test(response.error_code || "") ? response.error_code : "APP_DOCUMENT_READINESS_REJECTED");
          if (response?.action === "document_readiness" && response.ready === true) return;
          if (response?.action !== "document_readiness" || response.ready !== false) {
            throw new Error("APP_DOCUMENT_READINESS_UNPROVEN");
          }
        } catch (error) {
          const code = safeCode(error);
          if (code !== "APP_DOCUMENT_READINESS_PING_TIMEOUT" &&
              code !== "APP_CONTENT_MESSAGE_TRANSPORT_FAILED") throw error;
        }
      }
    }
    await sleep(Math.min(250, Math.max(0, deadline - Date.now())));
  }
  throw new Error("APP_FORM_ROUTE_TIMEOUT_" + lastTabState);
}

async function waitForResumeCreateTab(tabId, expectedUrl) {
  requireResumeCreateUrl(expectedUrl, true);
  const deadline = Date.now() + 20000;
  let lastCompleteUrl = null;
  while (Date.now() < deadline) {
    const tab = await tabsGet(tabId);
    if (tab.status === "complete" && typeof tab.url === "string") {
      const actual = new URL(tab.url);
      if (actual.hostname.toLowerCase() !== "hh.ru") {
        throw new Error("APP_NAVIGATION_OUTSIDE_HH");
      }
      if (
        actual.pathname.startsWith("/account/login") ||
        actual.pathname.startsWith("/account/captcha")
      ) {
        throw new Error("APP_SESSION_CHALLENGE");
      }
      lastCompleteUrl = actual;
      if (acceptedResumeCreateFinalUrl(tab.url)) {
        return { ready: true };
      }
    }
    await sleep(250);
  }
  if (lastCompleteUrl !== null) {
    return {
      ready: false,
      route: lastCompleteUrl.pathname,
      navigation_query_keys: [
        ...new Set([...lastCompleteUrl.searchParams.keys()]),
      ].sort(),
    };
  }
  throw new Error("APP_RESUME_CREATE_ROUTE_TIMEOUT");
}

function observeNonGetRequests(tabId) {
  const requests = [];
  const events = [];
  const seen = new Set();
  let createStatus = null;
  const completed = (details) => {
    if (details.tabId === tabId && details.method === "POST" && new URL(details.url).pathname === "/profile/shards/resume/create") createStatus = details.statusCode;
  };

  const listener = (details) => {
    if (
      details.tabId !== tabId ||
      typeof details.method !== "string" ||
      !["POST", "PUT", "PATCH", "DELETE"].includes(details.method)
    ) {
      return;
    }
    try {
      const target = new URL(details.url);
      if (!target.hostname.toLowerCase().endsWith("hh.ru")) return;
      const item = {
        method: details.method,
        path: target.pathname,
        query_keys: [...new Set([...target.searchParams.keys()])].sort(),
      };
      if (events.length < 200) events.push(item);
      const identity = JSON.stringify(item);
      if (seen.has(identity)) return;
      seen.add(identity);
      requests.push(item);
    } catch (_error) {
      // Ignore malformed/unrelated request metadata.
    }
  };

  chrome.webRequest.onBeforeRequest.addListener(listener, {
    urls: ["https://hh.ru/*", "https://*.hh.ru/*"],
  });

  chrome.webRequest.onHeadersReceived.addListener(completed, {urls: ["https://hh.ru/profile/shards/resume/create*"]});
  return {
    requests,
    createStatus() { return createStatus; },
    snapshot() {
      return events.slice();
    },
    stop() {
      if (chrome.webRequest.onHeadersReceived.hasListener(completed)) chrome.webRequest.onHeadersReceived.removeListener(completed);
      if (chrome.webRequest.onBeforeRequest.hasListener(listener)) {
        chrome.webRequest.onBeforeRequest.removeListener(listener);
      }
    },
  };
}

async function inspectResumeCreateContent(tabId) {
  let lastError = null;
  for (let attempt = 0; attempt < 20; attempt += 1) {
    try {
      const response = await tabsSendMessage(tabId, {
        type: "jsos-resume-create-inspect",
      });
      if (response && response.action === "resume_create_inspected") return response;
      if (response && response.action === "rejected") {
        throw new Error(
          APP_ERROR_CODE.test(response.error_code || "")
            ? response.error_code
            : "APP_CONTENT_REJECTED"
        );
      }
      throw new Error("APP_CONTENT_RESPONSE_INVALID");
    } catch (error) {
      lastError = error;
      if (safeCode(error) !== "APP_CONTENT_MESSAGE_TRANSPORT_FAILED") throw error;
      await sleep(250);
    }
  }
  throw lastError || new Error("APP_CONTENT_MESSAGE_TIMEOUT");
}

async function inspectContent(tabId, vacancyId) {
  let lastError = null;
  for (let attempt = 0; attempt < 20; attempt += 1) {
    try {
      const response = await tabsSendMessage(tabId, {
        type: "jsos-application-inspect-form",
        vacancyId,
      });
      if (response && response.action === "inspected") return response;
      if (response && response.action === "rejected") {
        throw new Error(
          APP_ERROR_CODE.test(response.error_code || "")
            ? response.error_code
            : "APP_CONTENT_REJECTED"
        );
      }
      throw new Error("APP_CONTENT_RESPONSE_INVALID");
    } catch (error) {
      lastError = error;
      if (safeCode(error) !== "APP_CONTENT_MESSAGE_TRANSPORT_FAILED") throw error;
      await sleep(250);
    }
  }
  throw lastError || new Error("APP_CONTENT_MESSAGE_TIMEOUT");
}

function validateCommandIdentity(command) {
  if (
    !command ||
    !Number.isInteger(command.request_id) ||
    typeof command.url !== "string" ||
    typeof command.vacancy_id !== "string"
  ) {
    throw new Error("APP_COMMAND_MALFORMED");
  }
  return requireApplicationUrl(command.url, command.vacancy_id);
}

async function inspectCommand(command) {
  const url = validateCommandIdentity(command);
  let tabId = -1;
  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;
    await waitForApplicationTab(tabId, url);
    return await inspectContent(tabId, command.vacancy_id);
  } finally {
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function inspectVacancyPopupCommand(command) {
  const url = requireVacancyPopupUrl(command.url, command.vacancy_id);
  let tabId = -1;
  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;
    await waitForApplicationTab(tabId, url);
    const reply = await tabsSendMessageBounded(
      tabId,
      { type: "jsos-application-inspect-vacancy-popup", vacancyId: command.vacancy_id },
      15000,
      "APP_POPUP_INSPECTION_TIMEOUT"
    );
    if (reply?.action === "rejected") throw new Error(
      APP_ERROR_CODE.test(reply.error_code || "") ? reply.error_code : "APP_POPUP_CONTENT_REJECTED"
    );
    if (reply?.action !== "vacancy_popup_observed") throw new Error("APP_POPUP_RESULT_INVALID");
    return reply;
  } finally {
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function inspectPopupCoverStructureCommand(command) {
  const url = requireVacancyPopupUrl(command.url, command.vacancy_id);
  requireAcceptedTargetFingerprint(command.target_fingerprint);
  if (!Array.isArray(command.role_queries) || command.role_queries.length !== 1 ||
      typeof command.role_queries[0] !== "string" ||
      !command.role_queries[0].trim() || command.role_queries[0].length > 120) {
    throw new Error("APP_COVER_STRUCTURE_SCOPE_INVALID");
  }
  let tabId = -1;
  try {
    const tab = await tabsCreate({url, active: false});
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;
    await waitForApplicationTab(tabId, url);
    const reply = await tabsSendMessageBounded(tabId, {
      type: "jsos-application-inspect-popup-cover-structure",
      vacancyId: command.vacancy_id,
      targetFingerprint: command.target_fingerprint,
      expectedTitle: command.role_queries[0],
    }, 20000, "APP_COVER_STRUCTURE_INSPECTION_TIMEOUT");
    if (reply?.action === "rejected") throw new Error(
      APP_ERROR_CODE.test(reply.error_code || "")
        ? reply.error_code : "APP_COVER_STRUCTURE_CONTENT_REJECTED");
    if (reply?.action !== "vacancy_popup_observed" ||
        !reply.cover_probe || reply.application_submits !== 0) {
      throw new Error("APP_COVER_STRUCTURE_RESULT_INVALID");
    }
    return reply;
  } finally {
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function prepareVacancyPopupCommand(command) {
  const url = requireVacancyPopupUrl(command.url, command.vacancy_id);
  if (!/^sha256:[0-9a-f]{64}$/.test(command.target_fingerprint || "") ||
      !Array.isArray(command.role_queries) || command.role_queries.length !== 1 ||
      typeof command.role_queries[0] !== "string" || !command.role_queries[0].trim() ||
      command.role_queries[0].length > 120 || command.cover_required !== true ||
      typeof command.cover_text !== "string" || !command.cover_text.trim()) {
    throw new Error("APP_POPUP_PREPARE_AUTHORITY_INVALID");
  }
  let tabId = -1;
  try {
    const tab = await tabsCreate({url, active: false});
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;
    await waitForApplicationTab(tabId, url, {vacancyId: command.vacancy_id});
    const reply = await tabsSendMessageBounded(tabId, {
      type: "jsos-application-prepare-vacancy-popup", vacancyId: command.vacancy_id,
      targetFingerprint: command.target_fingerprint, expectedTitle: command.role_queries[0],
      coverText: command.cover_text, coverRequired: true,
    }, 25000, "APP_POPUP_PREPARATION_TIMEOUT");
    if (reply?.action === "rejected") {
      const error = new Error(APP_ERROR_CODE.test(reply.error_code || "")
        ? reply.error_code : "APP_POPUP_CONTENT_REJECTED");
      if (error.message === "APP_POPUP_MODAL_NOT_READY" &&
          reply.diagnostic && typeof reply.diagnostic === "object" &&
          !Array.isArray(reply.diagnostic)) error.diagnostic = reply.diagnostic;
      throw error;
    }
    if (reply?.action !== "vacancy_popup_prepared") throw new Error("APP_POPUP_PREPARATION_UNPROVEN");
    return reply;
  } finally {
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function inspectIssue130CopyMenuCommand(command) {
  if (command.url !== "https://hh.ru/applicant/profile/me") throw new Error("APP_CLONE_SOURCE_ROUTE_INVALID");
  const tab = await tabsCreate({url:command.url, active:false});
  try {
    await waitForApplicationTab(tab.id, command.url);
    await sleep(500);
    const result = await tabsSendMessageBounded(tab.id, {type:command.action === "commit_issue130_canonical_copy" ? "jsos-issue130-canonical-copy" : "jsos-issue130-source-copy-menu"}, 10000, "APP_CLONE_SOURCE_MENU_TIMEOUT");
    if (result && result.action === "rejected") throw new Error(result.error_code);
    return result;
  } finally { await tabsRemove(tab.id); }
}

async function commitIssue130Opp0119ForkCopyCommand(command) {
  if (command.url !== "https://hh.ru/applicant/profile/me") throw new Error("APP_OPP0119_FORK_SOURCE_ROUTE_INVALID");
  const tab = await tabsCreate({url:command.url, active:false});
  try {
    await waitForApplicationTab(tab.id, command.url);
    await sleep(500);
    const result = await tabsSendMessageBounded(tab.id, {type:"jsos-issue130-opp0119-fork-copy"}, 10000, "APP_OPP0119_FORK_COPY_TIMEOUT");
    if (result && result.action === "rejected") throw new Error(result.error_code);
    return result;
  } finally { await tabsRemove(tab.id); }
}

async function writeIssue130CanonicalTitleCommand(command) {
  const url=new URL(command.url);
  if(url.origin !== "https://hh.ru" || !/^\/resume\/edit\/[A-Za-z0-9_-]{8,128}\/position$/.test(url.pathname) || url.search || !Array.isArray(command.role_queries) || command.role_queries.length !== 1 || command.role_queries[0] !== "Delivery Manager — master") throw new Error("APP_CANONICAL_TITLE_AUTHORITY_INVALID");
  const tab=await tabsCreate({url:command.url, active:false});
  try {
    await waitForApplicationTab(tab.id, command.url); await sleep(500);
    const result=await tabsSendMessageBounded(tab.id,{type:"jsos-issue130-canonical-title", title:command.role_queries[0]},10000,"APP_CANONICAL_TITLE_TIMEOUT");
    if(result && result.action === "rejected") throw new Error(result.error_code);
    return result;
  } finally {await tabsRemove(tab.id);}
}

async function writeIssue130Opp0119TitleCommand(command) {
  const exactTitle = "Руководитель ит-проектов (реферальная программа)";
  const url=new URL(command.url);
  if(
    url.origin !== "https://hh.ru" ||
    !/^\/resume\/edit\/[A-Za-z0-9_-]{8,128}\/position$/.test(url.pathname) ||
    url.search ||
    !/^sha256:[a-f0-9]{64}$/.test(command.target_fingerprint || "") ||
    !Array.isArray(command.role_queries) ||
    command.role_queries.length !== 1 ||
    command.role_queries[0] !== exactTitle
  ) throw new Error("APP_OPP0119_TITLE_AUTHORITY_INVALID");
  const tab=await tabsCreate({url:command.url, active:false});
  try {
    await waitForApplicationTab(tab.id, command.url); await sleep(500);
    const result=await tabsSendMessageBounded(tab.id,{type:"jsos-issue130-opp0119-title", title:command.role_queries[0], targetFingerprint:command.target_fingerprint},10000,"APP_OPP0119_TITLE_TIMEOUT");
    if(result && result.action === "rejected") throw new Error(result.error_code);
    return result;
  } finally {await tabsRemove(tab.id);}
}

async function writeBatchExactTitleCommand(command) {
  const url = new URL(command.url);
  if (url.origin !== "https://hh.ru" ||
      !/^\/resume\/edit\/[A-Za-z0-9_-]{8,128}\/position$/.test(url.pathname) ||
      url.search || url.hash ||
      !/^sha256:[a-f0-9]{64}$/.test(command.target_fingerprint || "") ||
      !Array.isArray(command.role_queries) || command.role_queries.length !== 1 ||
      typeof command.role_queries[0] !== "string" ||
      !command.role_queries[0].trim() || command.role_queries[0].length > 120 ||
      command.role_queries[0] !== command.role_queries[0].replaceAll("\u00a0", " ").trim())
    throw new Error("APP_BATCH_TITLE_AUTHORITY_INVALID");
  const tab = await tabsCreate({url:command.url,active:false});
  try {
    await waitForApplicationTab(tab.id,command.url); await sleep(500);
    const result=await tabsSendMessageBounded(tab.id,{
      type:"jsos-batch-exact-title",title:command.role_queries[0],
      targetFingerprint:command.target_fingerprint
    },10000,"APP_BATCH_TITLE_TIMEOUT");
    if (result && result.action === "rejected") throw new Error(result.error_code);
    return result;
  } finally { await tabsRemove(tab.id); }
}

async function inspectSemanticUnusedDraftDeleteCommand(command) {
  if (command.url !== "https://hh.ru/applicant/profile/me" ||
      !/^sha256:[a-f0-9]{64}$/.test(command.target_fingerprint || "") ||
      !Array.isArray(command.role_queries) || command.role_queries.length !== 2 ||
      !["INSPECT", "OPEN_DIALOG", "CONFIRM_DELETE"].includes(command.role_queries[0]) ||
      typeof command.role_queries[1] !== "string" ||
      !command.role_queries[1].trim()) {
    throw new Error("APP_SEMANTIC_DRAFT_SCOPE_INVALID");
  }
  const tab = await tabsCreate({url:command.url,active:false});
  try {
    await waitForApplicationTab(tab.id,command.url);
    await sleep(500);
    const result = await tabsSendMessageBounded(tab.id,{
      type:"jsos-semantic-unused-draft-delete-inspect",
      targetFingerprint:command.target_fingerprint,
      expectedTitle:command.role_queries[1],
      mode:command.role_queries[0]
    },12000,"APP_SEMANTIC_DRAFT_INSPECT_TIMEOUT");
    if (result && result.action === "rejected") throw new Error(result.error_code);
    return result;
  } finally { await tabsRemove(tab.id); }
}

async function advanceBatchVerifiedForkCommand(command) {
  const url = requireResumeCreateUrl(command.url, true);
  if (!/^sha256:[a-f0-9]{64}$/.test(command.target_fingerprint || "") ||
      !Array.isArray(command.role_queries) || command.role_queries.length !== 2 ||
      !["BATCH_INSPECT_FORK", "BATCH_ADVANCE_FORK"].includes(command.role_queries[0]) ||
      typeof command.role_queries[1] !== "string" || !command.role_queries[1].trim() ||
      command.role_queries[1] !== command.role_queries[1].replaceAll("\u00a0", " ").trim())
    throw new Error("APP_BATCH_DRAFT_AUTHORITY_INVALID");
  const tab = await tabsCreate({url, active:false});
  try {
    await waitForResumeCreateTab(tab.id,url); await sleep(500);
    const result=await tabsSendMessageBounded(tab.id,{
      type:"jsos-batch-verified-draft",
      operation:command.role_queries[0],
      targetFingerprint:command.target_fingerprint,
      expectedTitle:command.role_queries[1]
    },20000,"APP_BATCH_DRAFT_TIMEOUT");
    if (result && result.action === "rejected") throw new Error(result.error_code);
    return result;
  } finally {await tabsRemove(tab.id);}
}

async function advanceIssue130VerifiedDraftCommand(command) {
  const url = requireResumeCreateUrl(command.url, true);
  const tab = await tabsCreate({url, active:false});
  try {
    await waitForResumeCreateTab(tab.id, url);
    await sleep(500);
    const result = await tabsSendMessageBounded(tab.id, {type:"jsos-issue130-verified-draft", operation:command.role_queries[0]}, 20000, "APP_CANONICAL_DRAFT_TIMEOUT");
    if (result && result.action === "rejected") throw new Error(result.error_code);
    return result;
  } finally { await tabsRemove(tab.id); }
}

async function inspectResumeCreateCommand(command) {
  if (
    !command ||
    !Number.isInteger(command.request_id) ||
    typeof command.url !== "string"
  ) {
    throw new Error("APP_COMMAND_MALFORMED");
  }
  const url = requireResumeCreateUrl(command.url, true);
  let tabId = -1;
  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;
    const navigation = await waitForResumeCreateTab(tabId, url);
    if (!navigation.ready) {
      return {
        action: "resume_create_navigation_observed",
        state: "RESUME_CREATE_NAVIGATION_OBSERVED",
        route: navigation.route,
        navigation_query_keys: navigation.navigation_query_keys,
      };
    }
    return await inspectResumeCreateContent(tabId);
  } finally {
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function inspectResumeCreateRoleChooserCommand(command) {
  if (
    !command ||
    !Number.isInteger(command.request_id) ||
    typeof command.url !== "string"
  ) {
    throw new Error("APP_COMMAND_MALFORMED");
  }
  const url = requireResumeCreateUrl(command.url, true);
  let tabId = -1;
  let observer = null;
  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;

    const navigation = await waitForResumeCreateTab(tabId, url);
    if (!navigation.ready) {
      return {
        action: "resume_create_navigation_observed",
        state: "RESUME_CREATE_NAVIGATION_OBSERVED",
        route: navigation.route,
        navigation_query_keys: navigation.navigation_query_keys,
      };
    }

    const initial = await inspectResumeCreateContent(tabId);
    if (
      initial.route !== "/profile/resume/professional_role" ||
      !Array.isArray(initial.interactive_controls) ||
      initial.interactive_controls.filter(
        (item) =>
          item &&
          item.data_qa === "resume-profile-card-select-job" &&
          item.role === "button"
      ).length !== 1
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_CHOOSER_PRECONDITION_MISMATCH");
    }

    observer = observeNonGetRequests(tabId);
    const response = await tabsSendMessage(tabId, {
      type: "jsos-resume-create-open-professional-role",
    });
    await sleep(250);

    if (response && response.action === "rejected") {
      throw new Error(
        APP_ERROR_CODE.test(response.error_code || "")
          ? response.error_code
          : "APP_CONTENT_REJECTED"
      );
    }
    if (
      !response ||
      response.action !== "resume_create_role_chooser_inspected" ||
      response.state !== "RESUME_CREATE_ROLE_CHOOSER_INSPECTED"
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_CHOOSER_RESULT_INVALID");
    }

    return {
      ...response,
      non_get_requests: observer.requests,
    };
  } finally {
    if (observer !== null) observer.stop();
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function inspectResumeCreateRoleQueriesCommand(command) {
  if (
    !command ||
    !Number.isInteger(command.request_id) ||
    typeof command.url !== "string" ||
    !Array.isArray(command.role_queries)
  ) {
    throw new Error("APP_COMMAND_MALFORMED");
  }
  const url = requireResumeCreateUrl(command.url);
  const queries = command.role_queries;
  if (
    queries.length < 1 ||
    queries.length > 3 ||
    new Set(queries).size !== queries.length ||
    queries.some(
      (value) =>
        typeof value !== "string" ||
        !value.trim() ||
        value.length > 120
    )
  ) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERIES_INVALID");
  }

  let tabId = -1;
  let observer = null;
  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;

    const navigation = await waitForResumeCreateTab(tabId, url);
    if (!navigation.ready) {
      return {
        action: "resume_create_navigation_observed",
        state: "RESUME_CREATE_NAVIGATION_OBSERVED",
        route: navigation.route,
        navigation_query_keys: navigation.navigation_query_keys,
      };
    }

    const initial = await inspectResumeCreateContent(tabId);
    if (
      initial.route !== "/profile/resume/professional_role" ||
      !Array.isArray(initial.interactive_controls) ||
      initial.interactive_controls.filter(
        (item) =>
          item &&
          item.data_qa === "resume-profile-card-select-job" &&
          item.role === "button"
      ).length !== 1
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_QUERY_PRECONDITION_MISMATCH");
    }

    observer = observeNonGetRequests(tabId);
    const response = await tabsSendMessage(tabId, {
      type: "jsos-resume-create-probe-role-queries",
      queries,
    });
    await sleep(250);

    if (response && response.action === "rejected") {
      throw new Error(
        APP_ERROR_CODE.test(response.error_code || "")
          ? response.error_code
          : "APP_CONTENT_REJECTED"
      );
    }
    if (
      !response ||
      response.action !== "resume_create_role_queries_inspected" ||
      response.state !== "RESUME_CREATE_ROLE_QUERIES_INSPECTED"
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_QUERIES_RESULT_INVALID");
    }

    return {
      ...response,
      non_get_requests: observer.requests,
    };
  } finally {
    if (observer !== null) observer.stop();
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function inspectResumeCreateRoleSelectionPreviewCommand(command) {
  if (
    !command ||
    !Number.isInteger(command.request_id) ||
    typeof command.url !== "string" ||
    !Array.isArray(command.role_queries) ||
    command.role_queries.length !== 1 ||
    typeof command.role_queries[0] !== "string" ||
    !command.role_queries[0].trim() ||
    command.role_queries[0].length > 120
  ) {
    throw new Error("APP_COMMAND_MALFORMED");
  }

  const query = command.role_queries[0];
  const url = requireResumeCreateUrl(command.url);
  let tabId = -1;
  let observer = null;

  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;

    const navigation = await waitForResumeCreateTab(tabId, url);
    if (!navigation.ready) {
      return {
        action: "resume_create_navigation_observed",
        state: "RESUME_CREATE_NAVIGATION_OBSERVED",
        route: navigation.route,
        navigation_query_keys: navigation.navigation_query_keys,
      };
    }

    const initial = await inspectResumeCreateContent(tabId);
    if (
      initial.route !== "/profile/resume/professional_role" ||
      !Array.isArray(initial.interactive_controls) ||
      initial.interactive_controls.filter(
        (item) =>
          item &&
          item.data_qa === "resume-profile-card-select-job" &&
          item.role === "button"
      ).length !== 1
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_SELECTION_PRECONDITION_MISMATCH");
    }

    observer = observeNonGetRequests(tabId);

    const openResponse = await tabsSendMessageBounded(
      tabId,
      { type: "jsos-resume-create-open-professional-role" },
      6000,
      "APP_RESUME_CREATE_ROLE_CHOOSER_CONTENT_TIMEOUT"
    );
    await sleep(150);
    if (openResponse && openResponse.action === "rejected") {
      throw new Error(
        APP_ERROR_CODE.test(openResponse.error_code || "")
          ? openResponse.error_code
          : "APP_CONTENT_REJECTED"
      );
    }
    if (
      !openResponse ||
      openResponse.action !== "resume_create_role_chooser_inspected" ||
      openResponse.state !== "RESUME_CREATE_ROLE_CHOOSER_INSPECTED"
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_CHOOSER_RESULT_INVALID");
    }
    const openEvents = observer.snapshot();

    const queryDispatchResponse = await tabsSendMessageBounded(
      tabId,
      {
        type: "jsos-resume-create-dispatch-role-query",
        query,
      },
      3000,
      "APP_RESUME_CREATE_ROLE_QUERY_DISPATCH_TIMEOUT"
    );
    if (queryDispatchResponse && queryDispatchResponse.action === "rejected") {
      throw new Error(
        APP_ERROR_CODE.test(queryDispatchResponse.error_code || "")
          ? queryDispatchResponse.error_code
          : "APP_CONTENT_REJECTED"
      );
    }
    if (
      !queryDispatchResponse ||
      queryDispatchResponse.action !== "resume_create_role_query_dispatched" ||
      queryDispatchResponse.state !== "RESUME_CREATE_ROLE_QUERY_READY" ||
      queryDispatchResponse.query !== query
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_QUERY_DISPATCH_UNPROVEN");
    }

    await sleep(1500);

    const queryResponse = await tabsSendMessageBounded(
      tabId,
      {
        type: "jsos-resume-create-inspect-role-query",
        query,
      },
      3000,
      "APP_RESUME_CREATE_ROLE_QUERY_VERIFY_TIMEOUT"
    );
    if (queryResponse && queryResponse.action === "rejected") {
      throw new Error(
        APP_ERROR_CODE.test(queryResponse.error_code || "")
          ? queryResponse.error_code
          : "APP_CONTENT_REJECTED"
      );
    }
    if (
      !queryResponse ||
      queryResponse.action !== "resume_create_role_query_verified" ||
      queryResponse.state !== "RESUME_CREATE_ROLE_QUERY_VERIFIED" ||
      queryResponse.query !== query
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_QUERY_RESULT_INVALID");
    }

    const queryEvents = observer.snapshot();
    const queryPhaseRequests = queryEvents.slice(openEvents.length);

    if (queryResponse.exact_match_count !== 1) {
      return {
        action: "resume_create_role_selection_match_unproven",
        state: "RESUME_CREATE_ROLE_SELECTION_MATCH_UNPROVEN",
        route: queryResponse.route,
        query,
        exact_label_count: Number.isInteger(queryResponse.exact_label_count)
          ? queryResponse.exact_label_count
          : -1,
        exact_match_count: Number.isInteger(queryResponse.exact_match_count)
          ? queryResponse.exact_match_count
          : -1,
        all_data_qa_tokens: Array.isArray(queryResponse.all_data_qa_tokens)
          ? queryResponse.all_data_qa_tokens
          : [],
        interactive_controls: Array.isArray(queryResponse.interactive_controls)
          ? queryResponse.interactive_controls
          : [],
        candidate_radio_data_qa: Array.isArray(
          queryResponse.candidate_radio_data_qa
        )
          ? queryResponse.candidate_radio_data_qa
          : [],
        open_non_get_requests: openEvents,
        query_non_get_requests: queryPhaseRequests,
        selection_non_get_requests: [],
        network_observation_mode: "PHASED_PREVIEW",
      };
    }

    const dispatchResponse = await tabsSendMessageBounded(
      tabId,
      {
        type: "jsos-resume-create-dispatch-exact-role-selection",
        query,
      },
      3000,
      "APP_RESUME_CREATE_ROLE_SELECTION_DISPATCH_TIMEOUT"
    );
    if (dispatchResponse && dispatchResponse.action === "rejected") {
      throw new Error(
        APP_ERROR_CODE.test(dispatchResponse.error_code || "")
          ? dispatchResponse.error_code
          : "APP_CONTENT_REJECTED"
      );
    }
    if (
      !dispatchResponse ||
      dispatchResponse.action !== "resume_create_role_selection_dispatched" ||
      dispatchResponse.state !== "RESUME_CREATE_ROLE_SELECTION_READY" ||
      dispatchResponse.query !== query ||
      dispatchResponse.exact_match_count !== 1
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_SELECTION_DISPATCH_UNPROVEN");
    }

    await sleep(500);

    const verifyResponse = await tabsSendMessageBounded(
      tabId,
      {
        type: "jsos-resume-create-verify-exact-role-selection",
        query,
      },
      3000,
      "APP_RESUME_CREATE_ROLE_SELECTION_VERIFY_TIMEOUT"
    );
    if (verifyResponse && verifyResponse.action === "rejected") {
      throw new Error(
        APP_ERROR_CODE.test(verifyResponse.error_code || "")
          ? verifyResponse.error_code
          : "APP_CONTENT_REJECTED"
      );
    }
    if (
      !verifyResponse ||
      verifyResponse.action !== "resume_create_role_selection_verified" ||
      verifyResponse.state !== "RESUME_CREATE_ROLE_SELECTION_VERIFIED" ||
      verifyResponse.query !== query ||
      verifyResponse.selected_text !== query ||
      verifyResponse.selected_radio_checked !== true ||
      verifyResponse.next_screen_present !== true
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_SELECTION_UNPROVEN");
    }

    const selectionEvents = observer.snapshot();
    const selectionPhaseRequests = selectionEvents.slice(queryEvents.length);

    return {
      action: "resume_create_role_selection_previewed",
      state: "RESUME_CREATE_ROLE_SELECTION_PREVIEWED",
      route: verifyResponse.route,
      query,
      exact_label_count: verifyResponse.exact_label_count,
      exact_match_count: verifyResponse.exact_match_count,
      selected_text: verifyResponse.selected_text,
      selected_radio_data_qa: verifyResponse.selected_radio_data_qa,
      selected_radio_checked: verifyResponse.selected_radio_checked,
      next_screen_present: verifyResponse.next_screen_present,
      next_screen_disabled: verifyResponse.next_screen_disabled,
      next_control_tag: verifyResponse.next_control_tag,
      next_control_type: verifyResponse.next_control_type,
      next_control_text: verifyResponse.next_control_text,
      next_control_form_present: verifyResponse.next_control_form_present,
      next_control_form_method: verifyResponse.next_control_form_method,
      next_control_form_action_path: verifyResponse.next_control_form_action_path,
      next_control_form_data_qa: verifyResponse.next_control_form_data_qa,
      open_non_get_requests: openEvents,
      query_non_get_requests: queryPhaseRequests,
      selection_non_get_requests: selectionPhaseRequests,
      network_observation_mode: "PHASED_PREVIEW",
    };
  } finally {
    if (observer !== null) observer.stop();
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function inspectResumeWizardPageWithRetry(tabId, previousRoute) {
  let lastError = null;
  for (let attempt = 0; attempt < 12; attempt += 1) {
    try {
      const response = await tabsSendMessageBounded(
        tabId,
        { type: "jsos-resume-create-inspect-wizard-page" },
        1500,
        "APP_RESUME_CREATE_WIZARD_INSPECT_TIMEOUT"
      );
      if (response && response.action === "rejected") {
        throw new Error(
          APP_ERROR_CODE.test(response.error_code || "")
            ? response.error_code
            : "APP_CONTENT_REJECTED"
        );
      }
      if (
        response &&
        response.action === "resume_wizard_page_inspected" &&
        response.state === "RESUME_WIZARD_PAGE_INSPECTED" &&
        typeof response.route === "string"
      ) {
        const screenTokens = Array.isArray(response.all_data_qa_tokens)
          ? response.all_data_qa_tokens.filter(
              (token) =>
                typeof token === "string" &&
                token.includes("resume-profile-screen")
            )
          : [];
        const advanced =
          response.route !== previousRoute ||
          (
            screenTokens.length > 0 &&
            screenTokens.every(
              (token) => !token.includes("resume-profile-screen_professional_role")
            )
          );
        if (advanced) return response;
      }
    } catch (error) {
      lastError = error;
    }
    await sleep(250);
  }
  if (lastError instanceof Error && APP_ERROR_CODE.test(lastError.message)) {
    throw lastError;
  }
  throw new Error("APP_RESUME_CREATE_WIZARD_ADVANCE_TIMEOUT");
}

async function commitResumeCreateRoleCommand(command) {
  if (
    !command ||
    !Number.isInteger(command.request_id) ||
    typeof command.url !== "string" ||
    !Array.isArray(command.role_queries) ||
    command.role_queries.length !== 1 ||
    typeof command.role_queries[0] !== "string" ||
    !command.role_queries[0].trim() ||
    command.role_queries[0].length > 120
  ) {
    throw new Error("APP_COMMAND_MALFORMED");
  }

  const query = command.role_queries[0];
  const url = requireResumeCreateUrl(command.url);
  let tabId = -1;
  let observer = null;

  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;

    const navigation = await waitForResumeCreateTab(tabId, url);
    if (!navigation.ready) {
      return {
        action: "resume_create_navigation_observed",
        state: "RESUME_CREATE_NAVIGATION_OBSERVED",
        route: navigation.route,
        navigation_query_keys: navigation.navigation_query_keys,
      };
    }

    const initial = await inspectResumeCreateContent(tabId);
    if (
      initial.route !== "/profile/resume/professional_role" ||
      !Array.isArray(initial.interactive_controls) ||
      initial.interactive_controls.filter(
        (item) =>
          item &&
          item.data_qa === "resume-profile-card-select-job" &&
          item.role === "button"
      ).length !== 1
    ) {
      throw new Error("APP_RESUME_CREATE_ROLE_COMMIT_PRECONDITION_MISMATCH");
    }

    observer = observeNonGetRequests(tabId);

    const openResponse = await tabsSendMessageBounded(
      tabId,
      { type: "jsos-resume-create-open-professional-role" },
      6000,
      "APP_RESUME_CREATE_ROLE_CHOOSER_CONTENT_TIMEOUT"
    );
    if (
      !openResponse ||
      openResponse.action !== "resume_create_role_chooser_inspected" ||
      openResponse.state !== "RESUME_CREATE_ROLE_CHOOSER_INSPECTED"
    ) {
      throw new Error(
        openResponse && openResponse.action === "rejected"
          ? APP_ERROR_CODE.test(openResponse.error_code || "")
            ? openResponse.error_code
            : "APP_CONTENT_REJECTED"
          : "APP_RESUME_CREATE_ROLE_CHOOSER_RESULT_INVALID"
      );
    }
    await sleep(150);
    const openEvents = observer.snapshot();

    const queryDispatchResponse = await tabsSendMessageBounded(
      tabId,
      { type: "jsos-resume-create-dispatch-role-query", query },
      3000,
      "APP_RESUME_CREATE_ROLE_QUERY_DISPATCH_TIMEOUT"
    );
    if (
      !queryDispatchResponse ||
      queryDispatchResponse.action !== "resume_create_role_query_dispatched" ||
      queryDispatchResponse.state !== "RESUME_CREATE_ROLE_QUERY_READY" ||
      queryDispatchResponse.query !== query
    ) {
      throw new Error(
        queryDispatchResponse && queryDispatchResponse.action === "rejected"
          ? APP_ERROR_CODE.test(queryDispatchResponse.error_code || "")
            ? queryDispatchResponse.error_code
            : "APP_CONTENT_REJECTED"
          : "APP_RESUME_CREATE_ROLE_QUERY_DISPATCH_UNPROVEN"
      );
    }

    await sleep(1500);

    const queryResponse = await tabsSendMessageBounded(
      tabId,
      { type: "jsos-resume-create-inspect-role-query", query },
      3000,
      "APP_RESUME_CREATE_ROLE_QUERY_VERIFY_TIMEOUT"
    );
    if (
      !queryResponse ||
      queryResponse.action !== "resume_create_role_query_verified" ||
      queryResponse.state !== "RESUME_CREATE_ROLE_QUERY_VERIFIED" ||
      queryResponse.query !== query ||
      queryResponse.exact_match_count !== 1
    ) {
      throw new Error(
        queryResponse && queryResponse.action === "rejected"
          ? APP_ERROR_CODE.test(queryResponse.error_code || "")
            ? queryResponse.error_code
            : "APP_CONTENT_REJECTED"
          : "APP_RESUME_CREATE_ROLE_QUERY_EXACT_MATCH_UNPROVEN"
      );
    }
    const queryEvents = observer.snapshot();
    const queryPhaseRequests = queryEvents.slice(openEvents.length);

    const traceStart = await tabsSendMessageBounded(
      tabId,
      { type: "jsos-resume-create-start-role-commit-trace", query },
      3000,
      "APP_RESUME_CREATE_ROLE_TRACE_START_TIMEOUT"
    );
    if (
      !traceStart ||
      traceStart.action !== "resume_create_role_trace_started" ||
      traceStart.state !== "RESUME_CREATE_ROLE_TRACE_STARTED" ||
      traceStart.query !== query
    ) {
      throw new Error(
        traceStart && traceStart.action === "rejected"
          ? APP_ERROR_CODE.test(traceStart.error_code || "")
            ? traceStart.error_code
            : "APP_CONTENT_REJECTED"
          : "APP_RESUME_CREATE_ROLE_TRACE_START_UNPROVEN"
      );
    }

    const roleFocus = await tabsSendMessageBounded(
      tabId,
      { type: "jsos-resume-create-focus-exact-role-radio", query },
      3000,
      "APP_RESUME_CREATE_ROLE_RADIO_FOCUS_TIMEOUT"
    );
    if (
      !roleFocus ||
      roleFocus.action !== "resume_create_role_radio_focused" ||
      roleFocus.state !== "RESUME_CREATE_ROLE_RADIO_FOCUSED" ||
      roleFocus.query !== query ||
      roleFocus.exact_match_count !== 1 ||
      roleFocus.selected_radio_focused !== true
    ) {
      throw new Error(
        roleFocus && roleFocus.action === "rejected"
          ? APP_ERROR_CODE.test(roleFocus.error_code || "")
            ? roleFocus.error_code
            : "APP_CONTENT_REJECTED"
          : "APP_RESUME_CREATE_ROLE_RADIO_FOCUS_UNPROVEN"
      );
    }

    await activateFocusedResumeControl(tabId);
    await sleep(500);

    const selectionVerify = await tabsSendMessageBounded(
      tabId,
      { type: "jsos-resume-create-verify-exact-role-selection", query },
      3000,
      "APP_RESUME_CREATE_ROLE_SELECTION_VERIFY_TIMEOUT"
    );
    if (
      !selectionVerify ||
      selectionVerify.action !== "resume_create_role_selection_verified" ||
      selectionVerify.state !== "RESUME_CREATE_ROLE_SELECTION_VERIFIED" ||
      selectionVerify.query !== query ||
      selectionVerify.selected_text !== query ||
      selectionVerify.selected_radio_checked !== true ||
      selectionVerify.next_screen_present !== true ||
      selectionVerify.next_screen_disabled === true
    ) {
      throw new Error(
        selectionVerify && selectionVerify.action === "rejected"
          ? APP_ERROR_CODE.test(selectionVerify.error_code || "")
            ? selectionVerify.error_code
            : "APP_CONTENT_REJECTED"
          : "APP_RESUME_CREATE_ROLE_SELECTION_UNPROVEN"
      );
    }
    const selectionEvents = observer.snapshot();
    const selectionPhaseRequests = selectionEvents.slice(queryEvents.length);

    const nextFocus = await tabsSendMessageBounded(
      tabId,
      { type: "jsos-resume-create-focus-next-control", query },
      3000,
      "APP_RESUME_CREATE_ROLE_NEXT_FOCUS_TIMEOUT"
    );
    if (
      !nextFocus ||
      nextFocus.action !== "resume_create_role_next_focused" ||
      nextFocus.state !== "RESUME_CREATE_ROLE_NEXT_FOCUSED" ||
      nextFocus.query !== query ||
      nextFocus.selected_text !== query ||
      nextFocus.selected_radio_checked !== true ||
      nextFocus.next_screen_disabled === true ||
      nextFocus.next_control_data_qa !== "resume-profile-next-screen" ||
      nextFocus.next_control_focused !== true
    ) {
      throw new Error(
        nextFocus && nextFocus.action === "rejected"
          ? APP_ERROR_CODE.test(nextFocus.error_code || "")
            ? nextFocus.error_code
            : "APP_CONTENT_REJECTED"
          : "APP_RESUME_CREATE_ROLE_NEXT_FOCUS_UNPROVEN"
      );
    }

    await activateFocusedResumeControl(tabId);

    await sleep(500);
    const roleSurface = await tabsSendMessageBounded(tabId, {type: "jsos-resume-create-inspect-wizard-page"}, 3000, "APP_RESUME_CREATE_WIZARD_INSPECT_TIMEOUT");
    if (roleSurface && Array.isArray(roleSurface.all_data_qa_tokens) && roleSurface.all_data_qa_tokens.includes("category-modal-submit")) {
      const taxonomy = await tabsSendMessageBounded(tabId, {type: "jsos-resume-create-probe-role-category-search"}, 32000, "APP_RESUME_CREATE_ROLE_CATEGORY_SEARCH_TIMEOUT");
      const proven = taxonomy && Array.isArray(taxonomy.query_results) && taxonomy.query_results.some((sample) =>
        Array.isArray(sample.interactive_controls) && sample.interactive_controls.some((control) =>
          control.data_qa === "tree-selector-item tree-selector-item-107 tree-selector-child-category-11" && control.text === "Руководитель проектов"));
      if (!proven) throw new Error("APP_RESUME_CREATE_CATEGORY_TAXONOMY_UNPROVEN");
      const categoryCommit = await tabsSendMessageBounded(tabId, {type: "jsos-resume-create-commit-exact-project-category", query}, 10000, "APP_RESUME_CREATE_CATEGORY_COMMIT_TIMEOUT");
      if (!categoryCommit || categoryCommit.action !== "resume_create_exact_category_committed") {
        throw new Error(categoryCommit && APP_ERROR_CODE.test(categoryCommit.error_code || "") ? categoryCommit.error_code : "APP_RESUME_CREATE_CATEGORY_COMMIT_UNPROVEN");
      }
    }

    let nextPage = null;
    let advanceErrorCode = null;
    try {
      nextPage = await inspectResumeWizardPageWithRetry(
        tabId,
        "/profile/resume/professional_role"
      );
    } catch (error) {
      advanceErrorCode = safeCode(error);
    }
    await sleep(300);
    const commitEvents = observer.snapshot();
    const commitPhaseRequests = commitEvents.slice(selectionEvents.length);

    if (nextPage === null) {
      if (Number.isInteger(observer.createStatus())) advanceErrorCode = "APP_RESUME_CREATE_HTTP_" + observer.createStatus();
      let traceStop = null;
      try {
        traceStop = await tabsSendMessageBounded(
          tabId,
          { type: "jsos-resume-create-stop-role-commit-trace" },
          3000,
          "APP_RESUME_CREATE_ROLE_TRACE_STOP_TIMEOUT"
        );
      } catch (error) {
        traceStop = {
          action: "trace_stop_failed",
          error_code: safeCode(error),
        };
      }

      let currentSurface = null;
      try {
        currentSurface = await tabsSendMessageBounded(
          tabId,
          { type: "jsos-resume-create-inspect-wizard-page" },
          3000,
          "APP_RESUME_CREATE_WIZARD_INSPECT_TIMEOUT"
        );
      } catch (_error) {
        currentSurface = null;
      }

      let categoryProbe = null;
      const currentQa =
        currentSurface &&
        currentSurface.action === "resume_wizard_page_inspected" &&
        Array.isArray(currentSurface.all_data_qa_tokens)
          ? currentSurface.all_data_qa_tokens
          : [];
      if (
        currentQa.includes("category-modal-submit") &&
        currentQa.includes("tree-selector-search-input")
      ) {
        try {
          const probe = await tabsSendMessageBounded(
            tabId,
            { type: "jsos-resume-create-probe-role-category-search" },
            32000,
            "APP_RESUME_CREATE_ROLE_CATEGORY_SEARCH_TIMEOUT"
          );
          if (
            probe &&
            probe.action === "resume_create_role_category_searched" &&
            probe.state === "RESUME_CREATE_ROLE_CATEGORY_SEARCHED" &&
            Array.isArray(probe.query_results)
          ) {
            categoryProbe = probe;
          } else if (probe && APP_ERROR_CODE.test(probe.error_code || "")) {
            categoryProbe = { state: probe.error_code };
          }
        } catch (_error) {
          categoryProbe = { state: safeCode(_error) };
        }
      }

      const diagnosticEvents = observer.snapshot();
      const diagnosticPhaseRequests = diagnosticEvents.slice(
        selectionEvents.length
      );

      return {
        action: "resume_create_role_commit_no_advance",
        state: "RESUME_CREATE_ROLE_COMMIT_NO_ADVANCE",
        query,
        selected_text: query,
        selected_radio_data_qa: selectionVerify.selected_radio_data_qa,
        previous_route: "/profile/resume/professional_role",
        advance_error_code:
          APP_ERROR_CODE.test(advanceErrorCode || "")
            ? advanceErrorCode
            : "APP_RESUME_CREATE_WIZARD_ADVANCE_TIMEOUT",
        event_trace:
          traceStop &&
          traceStop.action === "resume_create_role_trace_stopped" &&
          Array.isArray(traceStop.events)
            ? traceStop.events
            : [],
        trace_role_checked:
          traceStop &&
          traceStop.action === "resume_create_role_trace_stopped"
            ? traceStop.role_checked
            : null,
        trace_next_disabled:
          traceStop &&
          traceStop.action === "resume_create_role_trace_stopped"
            ? traceStop.next_disabled
            : null,
        category_probe_state:
          categoryProbe
            ? categoryProbe.state
            : null,
        category_query_results:
          categoryProbe && Array.isArray(categoryProbe.query_results)
            ? categoryProbe.query_results
            : [],
        current_network_diagnostic: currentSurface && Array.isArray(currentSurface.network_diagnostic) ? currentSurface.network_diagnostic : [],
        current_headings: currentSurface && Array.isArray(currentSurface.headings) ? currentSurface.headings : [],
        current_route:
          currentSurface &&
          currentSurface.action === "resume_wizard_page_inspected"
            ? currentSurface.route
            : null,
        current_all_data_qa_tokens:
          currentSurface &&
          currentSurface.action === "resume_wizard_page_inspected" &&
          Array.isArray(currentSurface.all_data_qa_tokens)
            ? currentSurface.all_data_qa_tokens
            : [],
        current_interactive_controls:
          currentSurface &&
          currentSurface.action === "resume_wizard_page_inspected" &&
          Array.isArray(currentSurface.interactive_controls)
            ? currentSurface.interactive_controls
            : [],
        open_non_get_requests: openEvents,
        query_non_get_requests: queryPhaseRequests,
        selection_non_get_requests: selectionPhaseRequests,
        commit_non_get_requests: diagnosticPhaseRequests,
      };
    }

    return {
      action: "resume_create_role_committed",
      state: "RESUME_CREATE_ROLE_COMMITTED",
      query,
      selected_text: query,
      selected_radio_data_qa: selectionVerify.selected_radio_data_qa,
      previous_route: "/profile/resume/professional_role",
      next_route: nextPage.route,
      next_navigation_query_keys: Array.isArray(nextPage.navigation_query_keys)
        ? nextPage.navigation_query_keys
        : [],
      next_headings: Array.isArray(nextPage.headings)
        ? nextPage.headings
        : [],
      next_all_data_qa_tokens: Array.isArray(nextPage.all_data_qa_tokens)
        ? nextPage.all_data_qa_tokens
        : [],
      next_interactive_controls: Array.isArray(nextPage.interactive_controls)
        ? nextPage.interactive_controls
        : [],
      open_non_get_requests: openEvents,
      query_non_get_requests: queryPhaseRequests,
      selection_non_get_requests: selectionPhaseRequests,
      commit_non_get_requests: commitPhaseRequests,
    };
  } finally {
    if (observer !== null) observer.stop();
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

function validateBindCommand(command) {
  const url = validateCommandIdentity(command);
  requireAcceptedTargetFingerprint(command.target_fingerprint);
  if (!SUBMISSION_ID.test(command.submission_id || "")) {
    throw new Error("APP_SUBMISSION_ID_INVALID");
  }
  if (typeof command.cover_required !== "boolean") {
    throw new Error("APP_COVER_REQUIRED_INVALID");
  }
  if (
    command.cover_text !== undefined &&
    (typeof command.cover_text !== "string" || !command.cover_text.trim())
  ) {
    throw new Error("APP_COVER_PAYLOAD_INVALID");
  }
  if (command.cover_required && command.cover_text === undefined) {
    throw new Error("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE");
  }
  return url;
}

async function freshExactHHZeroInconsistencyWitness(vacancyId, rawResumeId) {
  // A separate authenticated GET-only HH response surface is the only
  // acceptable witness when the vacancy popup omits this SSR field.
  // No submit control or form is activated; close the ephemeral tab.
  if (!VACANCY_ID.test(vacancyId) || !RESUME_ID.test(rawResumeId)) {
    throw new Error("APP_ZERO_WITNESS_TARGET_INVALID");
  }
  const url = "https://hh.ru/applicant/vacancy_response?vacancyId=" + vacancyId;
  let tabId = -1;
  try {
    const tab = await tabsCreate({url, active: false});
    if (!tab || !Number.isInteger(tab.id)) {
      throw new Error("APP_ZERO_WITNESS_TAB_CREATE_FAILED");
    }
    tabId = tab.id;
    await waitForApplicationTab(tabId, url);
    const inspected = await inspectContent(tabId, vacancyId);
    const state = inspected?.server_state;
    const complete = state?.complete_resume_ids;
    const hidden = state?.hidden_complete_resume_ids;
    const used = state?.used_complete_resume_ids;
    if (inspected?.action !== "inspected" ||
        inspected?.state !== "FORM_INSPECTED" ||
        inspected?.vacancy_id !== vacancyId ||
        !state || state.already_applied !== false ||
        state.response_impossible !== false ||
        state.response_allowed !== true ||
        state.resume_inconsistency_count !== 0 ||
        !Array.isArray(complete) ||
        complete.filter(id => id === rawResumeId).length !== 1 ||
        !Array.isArray(hidden) || hidden.includes(rawResumeId) ||
        !Array.isArray(used) || used.length !== 0) {
      throw new Error("APP_ZERO_WITNESS_EXACT_HH_STATE_UNPROVEN");
    }
    // The result is used inside the worker immediately, never returned to
    // Python or persisted as an override of the HH server state.
    return true;
  } finally {
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function bindPopupCommand(command) {
  if (activeBinding !== null) throw new Error("APP_BINDING_SESSION_ALREADY_ACTIVE");
  const url = requireVacancyPopupUrl(command.url, command.vacancy_id);
  requireAcceptedTargetFingerprint(command.target_fingerprint);
  if (!SUBMISSION_ID.test(command.submission_id || "") ||
      !Array.isArray(command.role_queries) || command.role_queries.length !== 1 ||
      typeof command.role_queries[0] !== "string" ||
      !command.role_queries[0].trim() ||
      command.role_queries[0].length > 120 ||
      command.cover_required !== true ||
      typeof command.cover_text !== "string" ||
      !command.cover_text.trim()) {
    throw new Error("APP_POPUP_BIND_ARGUMENT_INVALID");
  }
  let tabId = -1;
  try {
    const tab = await tabsCreate({url, active: false});
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;
    await waitForApplicationTab(tabId, url);
    const response = await tabsSendMessageBounded(tabId, {
      type: "jsos-application-prepare-vacancy-popup",
      vacancyId: command.vacancy_id,
      targetFingerprint: command.target_fingerprint,
      expectedTitle: command.role_queries[0],
      coverText: command.cover_text, coverRequired: true,
    }, 25000, "APP_POPUP_BIND_TIMEOUT");
    if (response?.action === "rejected") throw new Error(
      APP_ERROR_CODE.test(response.error_code || "")
        ? response.error_code : "APP_POPUP_CONTENT_REJECTED");
    if (response?.action !== "vacancy_popup_prepared" ||
        response.state !== "POPUP_PREPARED_EXACT" ||
        response.vacancy_id !== command.vacancy_id ||
        response.target_fingerprint !== command.target_fingerprint ||
        response.cover_bound_exact !== true ||
        response.exact_resume_id_verified !== true ||
        response.submit_control_count !== 1 ||
        response.application_submits !== 0 ||
        typeof response.selected_resume_id !== "string" ||
        !RESUME_ID.test(response.selected_resume_id) ||
        typeof response.selected_state_ref !== "string" ||
        !TARGET_FINGERPRINT.test(response.selected_state_ref)) {
      throw new Error("APP_POPUP_BINDING_UNPROVEN");
    }
    // This cross-surface witness ties zero inconsistencies to the exact
    // selected HH resume, not to a generic account-level flag. The popup
    // itself is still required to prove selected React state and cover.
    const zeroWitness = await freshExactHHZeroInconsistencyWitness(
      command.vacancy_id, response.selected_resume_id);
    // Exercise the IDENTICAL pre-submit state gate once before the host
    // writes the exclusive durable intent. Never click on this path.
    await sleep(500);
    const preflight = await tabsSendMessageBounded(tabId, {
      type: "jsos-application-verify-popup-submit-no-click",
      vacancyId: command.vacancy_id,
      targetFingerprint: command.target_fingerprint,
      submissionId: command.submission_id,
      rawResumeId: response.selected_resume_id,
      selectedStateRef: response.selected_state_ref,
      nullInconsistencyWitness: zeroWitness,
      coverText: command.cover_text,
      coverRequired: true,
    }, 15000, "APP_POPUP_NO_CLICK_PREFLIGHT_TIMEOUT");
    if (preflight?.action === "rejected") throw new Error(
      APP_ERROR_CODE.test(preflight.error_code || "")
        ? preflight.error_code : "APP_POPUP_NO_CLICK_PREFLIGHT_REJECTED");
    if (preflight?.action !== "popup_submit_preflight_verified" ||
        preflight.state !== "EXACT_NO_CLICK" ||
        preflight.application_submits !== 0) {
      throw new Error("APP_POPUP_NO_CLICK_PREFLIGHT_UNPROVEN");
    }
    const pageToken = crypto.randomUUID().replace(/-/g, "");
    activeBinding = {
      tabId, url, vacancyId: command.vacancy_id,
      targetFingerprint: command.target_fingerprint,
      submissionId: command.submission_id,
      rawResumeId: response.selected_resume_id,
      selectedStateRef: response.selected_state_ref,
      pageToken,
      coverText: command.cover_text, coverRequired: true,
      popup: true, dispatched: false,
    };
    tabId = -1;
    return {...response, submission_id: command.submission_id, page_token: pageToken};
  } finally {
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

async function bindCommand(command) {
  if (activeBinding !== null) throw new Error("APP_BINDING_SESSION_ALREADY_ACTIVE");
  const url = validateBindCommand(command);
  let tabId = -1;
  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) throw new Error("APP_TAB_CREATE_FAILED");
    tabId = tab.id;
    await waitForApplicationTab(tabId, url);

    // Read-only readiness closes the content-script injection race before any form mutation.
    await inspectContent(tabId, command.vacancy_id);

    const response = await tabsSendMessage(tabId, {
      type: "jsos-application-bind-target",
      vacancyId: command.vacancy_id,
      targetFingerprint: command.target_fingerprint,
      submissionId: command.submission_id,
      coverText: command.cover_text === undefined ? null : command.cover_text,
      coverRequired: command.cover_required,
    });
    if (response && response.action === "rejected") {
      throw new Error(
        APP_ERROR_CODE.test(response.error_code || "")
          ? response.error_code
          : "APP_CONTENT_REJECTED"
      );
    }
    if (!response || response.action !== "bound" || response.state !== "TARGET_BOUND_EXACT") {
      throw new Error("APP_TARGET_BINDING_UNPROVEN");
    }
    if (
      response.target_fingerprint !== command.target_fingerprint ||
      typeof response.bound_resume_id !== "string" ||
      !RESUME_ID.test(response.bound_resume_id)
    ) {
      throw new Error("APP_TARGET_BINDING_UNPROVEN");
    }

    const pageToken = crypto.randomUUID().replace(/-/g, "");
    activeBinding = {
      tabId,
      url,
      vacancyId: command.vacancy_id,
      targetFingerprint: command.target_fingerprint,
      submissionId: command.submission_id,
      rawResumeId: response.bound_resume_id,
      pageToken,
      coverText: command.cover_text === undefined ? null : command.cover_text,
      coverRequired: command.cover_required,
      dispatched: false,
    };
    tabId = -1;
    return { ...response, page_token: pageToken };
  } finally {
    if (tabId >= 0) await tabsRemove(tabId);
  }
}

function validateSubmitCommand(command, binding) {
  const url = binding?.popup
    ? requireVacancyPopupUrl(command.url, command.vacancy_id)
    : validateCommandIdentity(command);
  if (
    !binding ||
    binding.url !== url ||
    binding.vacancyId !== command.vacancy_id ||
    binding.targetFingerprint !== command.target_fingerprint ||
    binding.submissionId !== command.submission_id ||
    binding.rawResumeId !== command.raw_resume_id ||
    binding.pageToken !== command.page_token ||
    binding.coverRequired !== command.cover_required
  ) {
    throw new Error("APP_SUBMIT_BINDING_DRIFT");
  }
  if (binding.dispatched) throw new Error("APP_SUBMISSION_ALREADY_DISPATCHED");
  if (typeof command.snapshot_reference !== "string") {
    throw new Error("APP_SNAPSHOT_REFERENCE_INVALID");
  }
  const coverText = command.cover_text === undefined ? null : command.cover_text;
  if (coverText !== binding.coverText) throw new Error("APP_SUBMIT_COVER_DRIFT");
  return url;
}

async function freshReconciliationRead(binding) {
  // Popup is the proven native submission surface. Reconciliation comes
  // independently from the authenticated HH response state (not DOM toast).
  const url = binding.popup
    ? "https://hh.ru/applicant/vacancy_response?vacancyId=" + binding.vacancyId
    : binding.url;
  await tabsUpdate(binding.tabId, { url, active: false });
  await waitForApplicationTab(binding.tabId, url);
  return inspectContent(binding.tabId, binding.vacancyId);
}

function classificationFromInspection(inspection, binding) {
  const state = inspection && inspection.server_state;
  if (!state || typeof state !== "object") return null;
  const used = Array.isArray(state.used_complete_resume_ids)
    ? state.used_complete_resume_ids
    : [];
  const targetUsed = used.includes(binding.rawResumeId);
  if (state.already_applied === true || targetUsed) {
    return {
      state: "SUBMITTED_CONFIRMED",
      already_applied:
        typeof state.already_applied === "boolean" ? state.already_applied : null,
      target_used: targetUsed,
    };
  }
  if (state.already_applied === false && !targetUsed) {
    return {
      state: "NOT_SUBMITTED_CONFIRMED",
      already_applied: false,
      target_used: false,
    };
  }
  return null;
}

async function reconcileAfterDispatch(binding) {
  let lastNegative = null;
  for (let attempt = 0; attempt < 5; attempt += 1) {
    try {
      const inspection = await freshReconciliationRead(binding);
      const classification = classificationFromInspection(inspection, binding);
      if (classification && classification.state === "SUBMITTED_CONFIRMED") {
        return classification;
      }
      if (classification && classification.state === "NOT_SUBMITTED_CONFIRMED") {
        lastNegative = classification;
      }
    } catch (_error) {
      return {
        state: "SUBMISSION_STATE_AMBIGUOUS",
        already_applied: null,
        target_used: null,
      };
    }
    if (attempt < 4) await sleep(750);
  }
  return (
    lastNegative || {
      state: "SUBMISSION_STATE_AMBIGUOUS",
      already_applied: null,
      target_used: null,
    }
  );
}

async function submitCommand(command) {
  const binding = activeBinding;
  validateSubmitCommand(command, binding);

  // Recheck an independently authenticated exact-resume HH zero witness
  // immediately before the one message-boundary crossing. If this fails
  // after intent, abort WITHOUT a click and let the host remain no-retry.
  const zeroWitness = binding.popup
    ? await freshExactHHZeroInconsistencyWitness(
        binding.vacancyId, binding.rawResumeId)
    : false;
  // Consumed before crossing the browser message boundary. Never reset and never retry.
  binding.dispatched = true;
  let dispatchResponse = null;
  let dispatchTransportError = false;
  try {
    dispatchResponse = await tabsSendMessage(binding.tabId, {
      type: binding.popup
        ? "jsos-application-submit-popup-once"
        : "jsos-application-submit-once",
      vacancyId: binding.vacancyId,
      targetFingerprint: binding.targetFingerprint,
      submissionId: binding.submissionId,
      rawResumeId: binding.rawResumeId,
      selectedStateRef: binding.popup ? binding.selectedStateRef : undefined,
      nullInconsistencyWitness: binding.popup ? zeroWitness : undefined,
      coverText: binding.coverText,
      coverRequired: binding.coverRequired,
    });
  } catch (_error) {
    dispatchTransportError = true;
  }

  if (
    !dispatchTransportError &&
    dispatchResponse &&
    dispatchResponse.action === "rejected"
  ) {
    throw new Error(
      APP_ERROR_CODE.test(dispatchResponse.error_code || "")
        ? dispatchResponse.error_code
        : "APP_CONTENT_REJECTED"
    );
  }

  // A transport timeout after dispatch is never retried; only authenticated state is read.
  // Allow the single native submit dispatch to settle before forcing the fresh reconciliation read.
  await sleep(2500);
  const reconciliation = await reconcileAfterDispatch(binding);
  return {
    action: "reconciled",
    state: reconciliation.state,
    vacancy_id: binding.vacancyId,
    target_fingerprint: binding.targetFingerprint,
    submission_id: binding.submissionId,
    page_token: binding.pageToken,
    dispatch_attempted: true,
    already_applied: reconciliation.already_applied,
    target_used: reconciliation.target_used,
  };
}

async function reportResult(requestId, payload) {
  await loopbackFetch("/application-result", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ request_id: requestId, ...payload }),
  });
}

async function closeActiveBinding() {
  if (activeBinding && Number.isInteger(activeBinding.tabId)) {
    await tabsRemove(activeBinding.tabId);
  }
  activeBinding = null;
}

async function processCommand(command) {
  if (!command || command.action === "wait") return;
  try {
    let result;
    if (command.action === "inspect_form") {
      result = await inspectCommand(command);
    } else if (command.action === "inspect_vacancy_popup") {
      result = await inspectVacancyPopupCommand(command);
    } else if (command.action === "inspect_popup_cover_structure") {
      result = await inspectPopupCoverStructureCommand(command);
    } else if (command.action === "prepare_vacancy_popup") {
      result = await prepareVacancyPopupCommand(command);
    } else if (command.action === "write_issue130_canonical_title") {
      result = await writeIssue130CanonicalTitleCommand(command);
    } else if (command.action === "write_issue130_opp0119_title") {
      result = await writeIssue130Opp0119TitleCommand(command);
    } else if (command.action === "write_batch_exact_title") {
      result = await writeBatchExactTitleCommand(command);
    } else if (command.action === "commit_issue130_opp0119_fork_copy") {
      result = await commitIssue130Opp0119ForkCopyCommand(command);
    } else if (["inspect_issue130_source_copy_menu", "commit_issue130_canonical_copy"].includes(command.action)) {
      result = await inspectIssue130CopyMenuCommand(command);
    } else if (command.action === "advance_issue130_verified_draft") {
      result = await advanceIssue130VerifiedDraftCommand(command);
    } else if (command.action === "advance_batch_verified_fork") {
      result = await advanceBatchVerifiedForkCommand(command);
    } else if (command.action === "semantic_inspect_draft_delete") {
      result = await inspectSemanticUnusedDraftDeleteCommand(command);
    } else if (command.action === "inspect_resume_create") {
      result = await inspectResumeCreateCommand(command);
    } else if (command.action === "inspect_resume_create_role_chooser") {
      result = await inspectResumeCreateRoleChooserCommand(command);
    } else if (command.action === "inspect_resume_create_role_queries") {
      result = await inspectResumeCreateRoleQueriesCommand(command);
    } else if (command.action === "inspect_resume_create_role_selection_preview") {
      result = await inspectResumeCreateRoleSelectionPreviewCommand(command);
    } else if (command.action === "commit_resume_create_role") {
      result = await commitResumeCreateRoleCommand(command);
    } else if (command.action === "bind_target") {
      result = await bindCommand(command);
    } else if (command.action === "bind_popup_target") {
      result = await bindPopupCommand(command);
    } else if (command.action === "submit_once" || command.action === "submit_popup_once") {
      result = await submitCommand(command);
    } else {
      throw new Error("APP_COMMAND_ACTION_INVALID");
    }
    await reportResult(command.request_id, result);
    if (command.action === "submit_once" || command.action === "submit_popup_once") await closeActiveBinding();
  } catch (error) {
    await reportResult(command.request_id, {
      action: "failed",
      state: "FAILED",
      error_code: safeCode(error),
      ...(error && error.message === "APP_POPUP_MODAL_NOT_READY" &&
          error.diagnostic && typeof error.diagnostic === "object" &&
          !Array.isArray(error.diagnostic) ? {diagnostic: error.diagnostic} : {}),
    });
    if (command && (command.action === "submit_once" ||
        command.action === "submit_popup_once")) await closeActiveBinding();
  }
}

async function run() {
  if (chrome.runtime.getManifest().version !== EXPECTED_VERSION) return;
  await reportReady();
  try {
    while (true) {
      const command = await loopbackFetch("/application-command");
      await processCommand(command);
    }
  } finally {
    await closeActiveBinding();
  }
}

void run().catch(() => {
  // Python controller owns bounded error reporting. Active application tab is closed in run().
});
