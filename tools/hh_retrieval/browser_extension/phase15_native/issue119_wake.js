"use strict";

const I119_LOOPBACK = "http://127.0.0.1:9233";
const I119_HEADER = "X-JobSearchOS-Phase15";
const I119_HEADER_VALUE = "browser-native-v1";
const I119_VERSION = "0.2.4";
const I119_CONTRACT = "hh-target-reconciliation-issue119-v1";
const I119_ERROR = /^I119_[A-Z0-9_:.-]{1,120}$/;
const I119_MAX_COMMANDS = 3;

function sleep(ms) { return new Promise((resolve) => setTimeout(resolve, ms)); }
function safeCode(error) {
  const value = error instanceof Error ? error.message : "";
  return I119_ERROR.test(value) ? value : "I119_EXTENSION_FAILED";
}
async function loopback(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set(I119_HEADER, I119_HEADER_VALUE);
  const response = await fetch(I119_LOOPBACK + path, { ...options, headers, cache: "no-store" });
  if (!response.ok) throw new Error("I119_LOOPBACK_STATUS_" + response.status);
  return response.json();
}
async function ready() {
  await loopback("/issue119-page-ready", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      extension_id: chrome.runtime.id,
      version: chrome.runtime.getManifest().version,
      contract: I119_CONTRACT,
    }),
  });
}
function tabsCreate(props) {
  return new Promise((resolve, reject) => chrome.tabs.create(props, (tab) => {
    const e = chrome.runtime.lastError; if (e) reject(new Error("I119_TAB_CREATE_FAILED")); else resolve(tab);
  }));
}
function tabsGet(id) {
  return new Promise((resolve, reject) => chrome.tabs.get(id, (tab) => {
    const e = chrome.runtime.lastError; if (e) reject(new Error("I119_TAB_GET_FAILED")); else resolve(tab);
  }));
}
function tabsRemove(id) {
  return new Promise((resolve) => chrome.tabs.remove(id, () => { void chrome.runtime.lastError; resolve(); }));
}
function tabsSend(id, payload) {
  return new Promise((resolve, reject) => chrome.tabs.sendMessage(id, payload, (response) => {
    const e = chrome.runtime.lastError; if (e) reject(new Error("I119_CONTENT_MESSAGE_TRANSPORT_FAILED")); else resolve(response);
  }));
}
function requireUrl(command) {
  if (!command || !Number.isInteger(command.request_id) || typeof command.url !== "string" ||
      !["reconcile_skills", "detach_course_target"].includes(command.mutation_action)) {
    throw new Error("I119_COMMAND_MALFORMED");
  }
  const u = new URL(command.url);
  if (u.protocol !== "https:" || u.hostname.toLowerCase() !== "hh.ru" || u.hash) {
    throw new Error("I119_TARGET_OUTSIDE_BOUNDARY");
  }
  if (command.mutation_action === "reconcile_skills") {
    if (!/^\/resume\/edit\/[A-Za-z0-9_-]{8,128}\/keySkills\/?$/.test(u.pathname) || u.search) {
      throw new Error("I119_TARGET_OUTSIDE_BOUNDARY");
    }
  } else if (!/^\/profile\/edit\/additionalEducation\/[0-9]{1,12}\/?$/.test(u.pathname) ||
             u.searchParams.size !== 1 || !u.searchParams.get("resumeFrom")) {
    throw new Error("I119_TARGET_OUTSIDE_BOUNDARY");
  }
  return u.href;
}
async function waitLoaded(tabId, expectedUrl) {
  const expected = new URL(expectedUrl); const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    const tab = await tabsGet(tabId);
    if (tab.status === "complete" && typeof tab.url === "string") {
      const actual = new URL(tab.url);
      if (actual.hostname !== "hh.ru") throw new Error("I119_NAVIGATION_OUTSIDE_HH");
      if (actual.pathname.startsWith("/account/")) throw new Error("I119_SESSION_CHALLENGE");
      if (actual.pathname.replace(/\/$/, "") === expected.pathname.replace(/\/$/, "") &&
          actual.search === expected.search) return;
    }
    await sleep(250);
  }
  throw new Error("I119_EDITOR_ROUTE_TIMEOUT");
}
async function execute(command) {
  const url = requireUrl(command); let tabId = -1;
  try {
    const tab = await tabsCreate({ url, active: false });
    if (!tab || !Number.isInteger(tab.id)) throw new Error("I119_TAB_CREATE_FAILED");
    tabId = tab.id; await waitLoaded(tabId, url);
    let last = null;
    for (let i = 0; i < 20; i += 1) {
      try {
        const response = await tabsSend(tabId, {
          type: "jsos-issue119-mutate",
          action: command.mutation_action,
          expected: command.expected || null,
        });
        if (response && response.action === "issued") {
          await sleep(3500);
          return response;
        }
        if (response && response.action === "rejected") {
          throw new Error(I119_ERROR.test(response.error_code || "") ? response.error_code : "I119_CONTENT_REJECTED");
        }
        throw new Error("I119_CONTENT_RESPONSE_INVALID");
      } catch (error) {
        last = error;
        if (safeCode(error) !== "I119_CONTENT_MESSAGE_TRANSPORT_FAILED") throw error;
        await sleep(250);
      }
    }
    throw last || new Error("I119_CONTENT_MESSAGE_TIMEOUT");
  } finally {
    if (tabId >= 0) await tabsRemove(tabId);
  }
}
async function report(requestId, payload) {
  await loopback("/issue119-result", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ request_id: requestId, ...payload }),
  });
}
async function run() {
  if (chrome.runtime.getManifest().version !== I119_VERSION) return;
  await ready();
  for (let i = 0; i < I119_MAX_COMMANDS; i += 1) {
    const command = await loopback("/issue119-command");
    if (!command || command.action === "wait") return;
    if (command.action !== "mutate") throw new Error("I119_COMMAND_ACTION_INVALID");
    try {
      const result = await execute(command);
      await report(command.request_id, {
        state: "ISSUED", mutation_action: command.mutation_action, mutation: result.mutation || null,
      });
    } catch (error) {
      await report(command.request_id, {
        state: "FAILED", mutation_action: command.mutation_action, error_code: safeCode(error),
      });
      return;
    }
  }
}
async function runForever() {
  while (true) {
    try {
      await run();
    } catch (_error) {
      // No local controller is normal between bounded operations.
    }
    await sleep(1000);
  }
}

void runForever();
