"use strict";

const LOOPBACK_BASE = "http://127.0.0.1:9233";
const CONTRACT_HEADER = "X-JobSearchOS-Phase15";
const CONTRACT_VALUE = "browser-native-v1";
const EXPECTED_VERSION = "0.2.4";

async function reportPageReady() {
  const response = await fetch(`${LOOPBACK_BASE}/m23-page-ready`, {
    method: "POST",
    headers: {
      [CONTRACT_HEADER]: CONTRACT_VALUE,
      "Content-Type": "application/json",
    },
    cache: "no-store",
    body: JSON.stringify({
      extension_id: chrome.runtime.id,
      version: chrome.runtime.getManifest().version,
    }),
  });
  if (!response.ok) {
    throw new Error(`M23 page-ready status ${response.status}`);
  }
}

async function wakeServiceWorker() {
  if (chrome.runtime.getManifest().version !== EXPECTED_VERSION) {
    return;
  }
  await reportPageReady();
  await chrome.runtime.sendMessage({
    type: "m23-wake",
    version: EXPECTED_VERSION,
  });
}

void wakeServiceWorker().catch(() => {
  // The Python controller remains fail-closed and will expose a stable error code.
});
