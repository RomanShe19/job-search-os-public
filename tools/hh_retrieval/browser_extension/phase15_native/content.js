"use strict";

const POLL_DELAY_MS = 750;
const CAPTURE_SETTLE_MS = 350;
const MAX_DIAGNOSTIC_SAMPLES_PER_MARKER = 8;
const RENDERED_CHALLENGE_MARKERS = [
  "ddos-guard",
  "captcha_key",
  "captchasid",
  "подтвердите, что вы не робот",
  "проверка не пройдена",
];
const RENDERED_CHALLENGE_EVIDENCE_PREFIX =
  "<!--JOB_SEARCH_OS_RENDERED_CHALLENGE_V1:";
const RENDERED_CHALLENGE_DIAGNOSTIC_PREFIX =
  "<!--JOB_SEARCH_OS_RENDERED_CHALLENGE_DIAGNOSTIC_V1:";

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function navigationStatus() {
  try {
    const entries = performance.getEntriesByType("navigation");
    if (!entries.length) {
      return null;
    }
    const value = entries[0].responseStatus;
    return Number.isInteger(value) && value >= 100 && value <= 599 ? value : null;
  } catch (_error) {
    return null;
  }
}

function rounded(value) {
  return Number.isFinite(value) ? Math.round(value * 100) / 100 : null;
}

function elementVisibilitySnapshot(element) {
  const style = window.getComputedStyle(element);
  const rect = element.getBoundingClientRect();

  let effectiveHiddenAttr = false;
  let effectiveAriaHidden = false;
  let effectiveInert = false;
  let effectiveDisplayNone = false;
  let effectiveVisibilityHidden = false;
  let effectiveOpacityZero = false;

  for (let current = element; current; current = current.parentElement) {
    const currentStyle = window.getComputedStyle(current);
    if (current.hidden) {
      effectiveHiddenAttr = true;
    }
    if (current.getAttribute("aria-hidden") === "true") {
      effectiveAriaHidden = true;
    }
    if (current.hasAttribute("inert")) {
      effectiveInert = true;
    }
    if (currentStyle.display === "none") {
      effectiveDisplayNone = true;
    }
    if (currentStyle.visibility === "hidden" || currentStyle.visibility === "collapse") {
      effectiveVisibilityHidden = true;
    }
    const opacity = Number.parseFloat(currentStyle.opacity);
    if (Number.isFinite(opacity) && opacity === 0) {
      effectiveOpacityZero = true;
    }
  }

  const viewportIntersects =
    rect.width > 0 &&
    rect.height > 0 &&
    rect.bottom > 0 &&
    rect.right > 0 &&
    rect.top < window.innerHeight &&
    rect.left < window.innerWidth;
  const belowViewport = rect.width > 0 && rect.height > 0 && rect.top >= window.innerHeight;

  return {
    tag: element.tagName.toLowerCase(),
    role: element.getAttribute("role"),
    aria_live: element.getAttribute("aria-live"),
    hidden: Boolean(element.hidden),
    aria_hidden: element.getAttribute("aria-hidden"),
    inert: element.hasAttribute("inert"),
    display: style.display,
    visibility: style.visibility,
    opacity: style.opacity,
    position: style.position,
    pointer_events: style.pointerEvents,
    client_rect_count: element.getClientRects().length,
    offset_parent_present: element.offsetParent !== null,
    viewport_intersects: viewportIntersects,
    below_viewport: belowViewport,
    rect: {
      x: rounded(rect.x),
      y: rounded(rect.y),
      width: rounded(rect.width),
      height: rounded(rect.height),
    },
    effective_hidden_attr: effectiveHiddenAttr,
    effective_aria_hidden: effectiveAriaHidden,
    effective_inert: effectiveInert,
    effective_display_none: effectiveDisplayNone,
    effective_visibility_hidden: effectiveVisibilityHidden,
    effective_opacity_zero: effectiveOpacityZero,
  };
}

function diagnosticForMarker(marker) {
  const samples = [];
  let directTextHitCount = 0;

  if (!document.body) {
    return {
      marker,
      direct_text_hit_count: 0,
      samples,
      truncated: false,
    };
  }

  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const text = typeof node.nodeValue === "string" ? node.nodeValue.toLowerCase() : "";
    if (!text.includes(marker)) {
      continue;
    }

    const element = node.parentElement;
    if (!element || typeof element.innerText !== "string") {
      continue;
    }
    if (!element.innerText.toLowerCase().includes(marker)) {
      continue;
    }

    directTextHitCount += 1;
    if (samples.length < MAX_DIAGNOSTIC_SAMPLES_PER_MARKER) {
      samples.push(elementVisibilitySnapshot(element));
    }
  }

  return {
    marker,
    direct_text_hit_count: directTextHitCount,
    samples,
    truncated: directTextHitCount > samples.length,
  };
}

function sampleIsProvenStaticOffscreen(sample) {
  if (!sample || sample.viewport_intersects !== false || sample.below_viewport !== true) {
    return false;
  }
  if (sample.position !== "static") {
    return false;
  }
  if (sample.role !== null || sample.aria_live !== null) {
    return false;
  }
  if (
    !Number.isInteger(sample.client_rect_count) ||
    sample.client_rect_count <= 0 ||
    sample.offset_parent_present !== true
  ) {
    return false;
  }
  if (
    sample.effective_hidden_attr ||
    sample.effective_aria_hidden ||
    sample.effective_inert ||
    sample.effective_display_none ||
    sample.effective_visibility_hidden ||
    sample.effective_opacity_zero
  ) {
    return false;
  }
  return true;
}

function ddosGuardIsProvenBenignOffscreen(hit) {
  if (!hit || hit.marker !== "ddos-guard") {
    return false;
  }
  if (
    !Number.isInteger(hit.direct_text_hit_count) ||
    hit.direct_text_hit_count <= 0 ||
    hit.truncated !== false ||
    !Array.isArray(hit.samples) ||
    hit.samples.length !== hit.direct_text_hit_count
  ) {
    return false;
  }
  return hit.samples.every((sample) => sampleIsProvenStaticOffscreen(sample));
}

function renderedChallengeEvidence() {
  let markers = null;
  try {
    if (document.body && typeof document.body.innerText === "string") {
      const renderedText = document.body.innerText.toLowerCase().replace(/\s+/g, " ");
      const renderedMarkers = RENDERED_CHALLENGE_MARKERS.filter((marker) =>
        renderedText.includes(marker),
      );
      markers = renderedMarkers.filter((marker) => {
        if (marker !== "ddos-guard") {
          return true;
        }
        return !ddosGuardIsProvenBenignOffscreen(diagnosticForMarker(marker));
      });
    }
  } catch (_error) {
    markers = null;
  }
  return `${RENDERED_CHALLENGE_EVIDENCE_PREFIX}${JSON.stringify({
    version: 1,
    markers,
  })}-->`;
}

function renderedChallengeDiagnosticComment() {
  let markerHits = null;
  try {
    if (document.body && typeof document.body.innerText === "string") {
      const renderedText = document.body.innerText.toLowerCase().replace(/\s+/g, " ");
      const markers = RENDERED_CHALLENGE_MARKERS.filter((marker) => renderedText.includes(marker));
      markerHits = markers.map((marker) => diagnosticForMarker(marker));
    }
  } catch (_error) {
    markerHits = null;
  }

  return `${RENDERED_CHALLENGE_DIAGNOSTIC_PREFIX}${JSON.stringify({
    version: 1,
    marker_hits: markerHits,
  })}-->`;
}

function injectDiagnosticComment(domHtml, comment) {
  const lower = domHtml.toLowerCase();
  const closeBody = lower.lastIndexOf("</body>");
  if (closeBody >= 0) {
    return `${domHtml.slice(0, closeBody)}${comment}${domHtml.slice(closeBody)}`;
  }
  const closeHtml = lower.lastIndexOf("</html>");
  if (closeHtml >= 0) {
    return `${domHtml.slice(0, closeHtml)}${comment}${domHtml.slice(closeHtml)}`;
  }
  return domHtml;
}

async function runPhase15NativeLoop() {
  while (true) {
    let command;
    try {
      command = await chrome.runtime.sendMessage({
        type: "phase15-poll",
        currentUrl: window.location.href,
      });
    } catch (_error) {
      await sleep(POLL_DELAY_MS);
      continue;
    }

    if (!command || command.action === "wait") {
      await sleep(POLL_DELAY_MS);
      continue;
    }

    if (command.action === "navigate" && typeof command.url === "string") {
      window.location.assign(command.url);
      return;
    }

    if (command.action === "capture" && Number.isInteger(command.request_id)) {
      await sleep(CAPTURE_SETTLE_MS);
      const domHtml = document.documentElement ? document.documentElement.outerHTML : "";
      const diagnosticDom = injectDiagnosticComment(domHtml, renderedChallengeDiagnosticComment());
      const html = `${diagnosticDom}${renderedChallengeEvidence()}`;
      let result;
      try {
        result = await chrome.runtime.sendMessage({
          type: "phase15-capture",
          requestId: command.request_id,
          finalUrl: window.location.href,
          statusCode: navigationStatus(),
          html,
        });
      } catch (_error) {
        result = { action: "retry" };
      }
      if (result && result.action === "accepted") {
        await sleep(POLL_DELAY_MS);
        continue;
      }
      await sleep(POLL_DELAY_MS);
      continue;
    }

    await sleep(POLL_DELAY_MS);
  }
}

runPhase15NativeLoop();
