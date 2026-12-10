"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");

const sourceDir = path.resolve(__dirname, "..", "..", "hh_retrieval", "browser_extension", "phase15_native");
const nativeId = "native-test-extension";
const vacancyId = "123456";
const exactUrl = `https://hh.ru/vacancy/${vacancyId}`;
const contentSource = fs.readFileSync(path.join(sourceDir, "application_content.js"), "utf8");
const wakeSource = fs.readFileSync(path.join(sourceDir, "application_wake.js"), "utf8");

function contentHarness({url = exactUrl, readyState = "interactive", bodyText = "", senderId = nativeId, topFrame = true} = {}) {
  let listener;
  const context = {
    URL, URLSearchParams, console,
    chrome: {runtime: {id: nativeId, onMessage: {addListener(fn) { listener = fn; }}}},
    window: {},
    document: {readyState, body: {innerText: bodyText}, querySelectorAll() { return []; }},
    sendCalls: 0,
  };
  context.window.location = {href: url};
  context.window.top = topFrame ? context.window : {};
  context.window.window = context.window;
  vm.runInNewContext(contentSource, context, {filename: "application_content.js"});
  return {
    dispatch(type, id = vacancyId, from = senderId) {
      let response;
      listener({type, vacancyId: id}, {id: from}, value => { response = value; });
      return response;
    },
  };
}

async function wakeHarness({url = exactUrl, status = "loading", content, readiness = null}) {
  let listener;
  let sent = 0;
  let now = 0;
  const context = {
    URL, URLSearchParams, console, Headers,
    Date: class extends Date { static now() { return now; } },
    setTimeout(fn, ms) { now += ms; queueMicrotask(fn); return 1; },
    clearTimeout() {},
    chrome: {
      runtime: {id: nativeId, lastError: null, getManifest() { return {version: "offline"}; }, onMessage: {addListener() {}}},
      tabs: {
        get(_id, cb) { cb({id: 77, status, url}); },
        sendMessage(_id, payload, cb) {
          sent += 1;
          if (!content) return cb(undefined);
          cb(content.dispatch(payload.type, payload.vacancyId, nativeId));
        },
      },
    },
    fetch() { throw new Error("network forbidden in harness"); },
  };
  context.globalThis = context;
  vm.runInNewContext(wakeSource, context, {filename: "application_wake.js"});
  const waiter = vm.runInContext("waitForApplicationTab", context);
  try {
    await waiter(77, exactUrl, readiness);
    return {ok: true, sent};
  } catch (error) {
    return {ok: false, code: error.message, sent};
  }
}

test("native PREPARE readiness handshake is guarded and scoped", async t => {
  await t.test("interactive exact native document is accepted while Chrome tab loads", async () => {
    const content = contentHarness();
    const result = await wakeHarness({content, readiness: {vacancyId}});
    assert.deepEqual(result, {ok: true, sent: 1});
  });
  await t.test("content document still loading does not signal ready", async () => {
    const result = await wakeHarness({content: contentHarness({readyState: "loading"}), readiness: {vacancyId}});
    assert.equal(result.ok, false);
    assert.match(result.code, /^APP_FORM_ROUTE_TIMEOUT_/);
  });
  await t.test("wrong host, path, vacancy, or extra query is rejected by native receiver", () => {
    for (const url of [
      "https://example.com/vacancy/123456",
      "https://hh.ru/vacancy/123457",
      "https://hh.ru/account/login",
      "https://hh.ru/vacancy/123456?x=1",
    ]) {
      const result = contentHarness({url}).dispatch("jsos-application-prepare-document-ready");
      assert.equal(result.action, "rejected", url);
    }
  });
  await t.test("visible challenge is rejected even with otherwise exact route", () => {
    const result = contentHarness({bodyText: "Please complete CAPTCHA"})
      .dispatch("jsos-application-prepare-document-ready");
    assert.equal(result.action, "rejected");
    assert.equal(result.error_code, "APP_FORM_CHALLENGE");
  });
  await t.test("wrong sender and non-top frame cannot provide readiness", () => {
    assert.equal(contentHarness({senderId: "other"}).dispatch("jsos-application-prepare-document-ready").error_code,
      "APP_CONTENT_SENDER_INVALID");
    assert.equal(contentHarness({topFrame: false}).dispatch("jsos-application-prepare-document-ready").error_code,
      "APP_DOCUMENT_FRAME_UNPROVEN");
  });
  await t.test("ordinary loading-tab wait remains complete-only and sends no readiness message", async () => {
    const result = await wakeHarness({content: contentHarness(), readiness: null});
    assert.equal(result.ok, false);
    assert.equal(result.sent, 0);
  });
});
