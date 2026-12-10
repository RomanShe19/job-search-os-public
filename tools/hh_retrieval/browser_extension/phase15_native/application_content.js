"use strict";

const APP_ERROR_CODE = /^(?:APP|ITEM)_[A-Z0-9_:.-]{1,120}$/;
const RESUME_ID = /^[A-Za-z0-9_-]{8,128}$/;
const TARGET_FINGERPRINT = /^sha256:[0-9a-f]{64}$/;
const LEGACY_SENT_NONCANONICAL_FINGERPRINT =
  "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62";
const FORBIDDEN_E2E_FINGERPRINT =
  "sha256:c87b2ad980e520e36e9d4eca3b3aa67bb5c513428b25fecf707bd9f935253c34";
const VACANCY_ID = /^[1-9][0-9]{5,15}$/;
const RESUME_CREATE_RELEVANT = /(resume|experience|skill|education|language|contact|position|title|about|save|create|profession|role|special)/i;
const SUBMISSION_ID = /^SUB-\d{4,}$/;
const STATEFUL_REQUEST_ATTR = "data-jsos-application-state-request";
const STATEFUL_RESPONSE_ATTR = "data-jsos-application-state-response";
const STATEFUL_REQUEST_EVENT = "jsos-application-state-request";
const STATEFUL_REPRESENTATION = "EXACT_ID_STATEFUL_COMPONENT_CONTROL";

function safeCode(value) {
  return typeof value === "string" && APP_ERROR_CODE.test(value)
    ? value
    : "APP_CONTENT_FAILED";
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

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function validateStatefulBridgeResponse(response) {
  if (!response || typeof response !== "object") {
    throw new Error("APP_STATEFUL_COMPONENT_RESPONSE_INVALID");
  }
  if (response.state === "FAILED") {
    throw new Error(
      typeof response.error_code === "string" && APP_ERROR_CODE.test(response.error_code)
        ? response.error_code
        : "APP_STATEFUL_COMPONENT_FAILED"
    );
  }
  if (
    response.state !== "OK" ||
    response.action !== "stateful_result" ||
    response.representation !== STATEFUL_REPRESENTATION ||
    !Number.isInteger(response.selected_count) ||
    response.selected_count < 0 ||
    response.selected_count > 20 ||
    typeof response.selected_target !== "boolean" ||
    typeof response.selected_state_ref !== "string" ||
    !TARGET_FINGERPRINT.test(response.selected_state_ref) ||
    !Number.isInteger(response.target_control_count) ||
    response.target_control_count < 0 ||
    response.target_control_count > 20 ||
    !["exact", "missing", "ambiguous", "shared"].includes(
      response.target_control_state
    )
  ) {
    throw new Error("APP_STATEFUL_COMPONENT_RESPONSE_INVALID");
  }
  return response;
}

async function statefulBridgeRequest(action, targetFingerprint) {
  if (!["observe", "select", "prove"].includes(action)) {
    throw new Error("APP_STATEFUL_ACTION_INVALID");
  }
  requireAcceptedTargetFingerprint(targetFingerprint);
  const root = document.documentElement;
  if (!(root instanceof Element)) {
    throw new Error("APP_STATEFUL_COMPONENT_MISSING");
  }
  const requestId = crypto.randomUUID().replace(/-/g, "");
  root.removeAttribute(STATEFUL_RESPONSE_ATTR);
  root.setAttribute(
    STATEFUL_REQUEST_ATTR,
    JSON.stringify({
      request_id: requestId,
      action,
      target_fingerprint: targetFingerprint,
    })
  );
  document.dispatchEvent(new Event(STATEFUL_REQUEST_EVENT));

  for (let attempt = 0; attempt < 50; attempt += 1) {
    await sleep(40);
    const raw = root.getAttribute(STATEFUL_RESPONSE_ATTR);
    if (!raw) continue;
    let response;
    try {
      response = JSON.parse(raw);
    } catch (_error) {
      throw new Error("APP_STATEFUL_COMPONENT_RESPONSE_INVALID");
    }
    if (!response || response.request_id !== requestId) continue;
    root.removeAttribute(STATEFUL_RESPONSE_ATTR);
    return validateStatefulBridgeResponse(response);
  }
  throw new Error("APP_STATEFUL_COMPONENT_TIMEOUT");
}

async function sha256Ref(value) {
  const bytes = new TextEncoder().encode(value);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  const hex = Array.from(new Uint8Array(digest), (item) =>
    item.toString(16).padStart(2, "0")
  ).join("");
  return "sha256:" + hex;
}

function visible(element) {
  if (!(element instanceof Element)) return false;
  if ("disabled" in element && element.disabled === true) return false;
  const style = window.getComputedStyle(element);
  if (
    style.display === "none" ||
    style.visibility === "hidden" ||
    Number.parseFloat(style.opacity || "1") === 0
  ) {
    return false;
  }
  return element.getClientRects().length > 0;
}

function contextText(element) {
  const label = element.closest("label");
  const parent = element.parentElement;
  return [
    element.getAttribute("data-qa"),
    element.getAttribute("name"),
    element.getAttribute("id"),
    element.getAttribute("aria-label"),
    element.getAttribute("placeholder"),
    label ? label.getAttribute("data-qa") : null,
    label ? label.textContent : null,
    parent ? parent.getAttribute("data-qa") : null,
    parent ? parent.textContent : null,
  ]
    .filter((value) => typeof value === "string")
    .join(" ")
    .toLowerCase();
}

function requireApplicationRoute(expectedVacancyId) {
  const current = new URL(window.location.href);
  if (
    current.protocol !== "https:" ||
    current.hostname.toLowerCase() !== "hh.ru" ||
    current.pathname.replace(/\/$/, "") !== "/applicant/vacancy_response" ||
    current.searchParams.get("vacancyId") !== expectedVacancyId ||
    !VACANCY_ID.test(expectedVacancyId)
  ) {
    throw new Error("APP_FORM_ROUTE_MISMATCH");
  }
  if (current.searchParams.size !== 1) {
    throw new Error("APP_FORM_ROUTE_MISMATCH");
  }

  const bodyText = (document.body ? document.body.innerText : "").toLowerCase();
  if (
    current.pathname.startsWith("/account/") ||
    bodyText.includes("подтвердите, что вы не робот") ||
    bodyText.includes("captcha") ||
    bodyText.includes("слишком много запросов") ||
    bodyText.includes("too many requests")
  ) {
    throw new Error("APP_FORM_CHALLENGE");
  }
  return current;
}

function requireResumeCreateRoute() {
  const current = new URL(window.location.href);
  const path = current.pathname.replace(/\/$/, "");
  if (
    current.protocol !== "https:" ||
    current.hostname.toLowerCase() !== "hh.ru" ||
    !["/applicant/resumes/new", "/profile/resume/professional_role"].includes(path) ||
    current.hash !== "" ||
    current.username !== "" ||
    current.password !== ""
  ) {
    throw new Error("APP_RESUME_CREATE_ROUTE_MISMATCH");
  }
  const bodyText = (document.body ? document.body.innerText : "").toLowerCase();
  if (
    bodyText.includes("подтвердите, что вы не робот") ||
    bodyText.includes("captcha") ||
    bodyText.includes("слишком много запросов") ||
    bodyText.includes("too many requests")
  ) {
    throw new Error("APP_FORM_CHALLENGE");
  }
  return current;
}

function sanitizeCreateFormAction(form) {
  const raw = form.getAttribute("action");
  if (!raw || !raw.trim()) return "SELF";
  try {
    const target = new URL(raw, window.location.origin);
    if (
      target.protocol !== "https:" ||
      target.hostname.toLowerCase() !== "hh.ru" ||
      target.username !== "" ||
      target.password !== "" ||
      target.hash !== ""
    ) {
      return null;
    }
    return target.pathname + target.search;
  } catch (_error) {
    return null;
  }
}

function normalizedProbeText(value, maxLength = 180) {
  if (typeof value !== "string") return null;
  const normalized = value.replace(/\s+/g, " ").trim();
  if (!normalized) return null;
  return normalized.slice(0, maxLength);
}

function inGlobalPageChrome(node) {
  return node instanceof Element && node.closest("header, footer") !== null;
}

function resumeCreateContentRoot() {
  return (
    document.body ||
    document.querySelector("main") ||
    document.querySelector('[role="main"]')
  );
}

function resumeCreateHeadings(root) {
  const output = [];
  for (const node of root.querySelectorAll("h1, h2, h3")) {
    if (!visible(node) || inGlobalPageChrome(node)) continue;
    const text = normalizedProbeText(node.textContent);
    if (text) output.push(text);
    if (output.length >= 20) break;
  }
  return output;
}

function resumeCreateQaTokens(root) {
  const output = new Set();
  for (const node of root.querySelectorAll("[data-qa]")) {
    if (inGlobalPageChrome(node)) continue;
    const token = normalizedProbeText(node.getAttribute("data-qa"), 200);
    if (token) output.add(token);
    if (output.size >= 200) break;
  }
  return [...output].sort();
}

function resumeCreateInteractiveControls(root) {
  const selector = [
    "button",
    "a[href]",
    "input",
    "select",
    "textarea",
    '[role="button"]',
    '[role="radio"]',
    '[role="option"]',
    '[role="combobox"]',
    "[tabindex]",
  ].join(",");
  const output = [];
  const seen = new Set();
  for (const node of root.querySelectorAll(selector)) {
    if (!(node instanceof Element) || !visible(node) || inGlobalPageChrome(node)) continue;
    const tag = node.tagName.toLowerCase();
    const role = normalizedProbeText(node.getAttribute("role"), 80);
    const type = normalizedProbeText(node.getAttribute("type"), 80);
    const dataQa = normalizedProbeText(node.getAttribute("data-qa"), 200);
    const name = normalizedProbeText(node.getAttribute("name"), 120);
    const id = normalizedProbeText(node.getAttribute("id"), 120);
    const ariaLabel = normalizedProbeText(node.getAttribute("aria-label"), 180);
    const placeholder = normalizedProbeText(node.getAttribute("placeholder"), 180);
    const text = normalizedProbeText(node.textContent, 180);
    let hrefPath = null;
    let hrefQueryKeys = [];
    const href = node.getAttribute("href");
    if (typeof href === "string" && href.trim()) {
      try {
        const target = new URL(href, window.location.origin);
        if (target.hostname.toLowerCase() === "hh.ru") {
          hrefPath = target.pathname;
          hrefQueryKeys = [...new Set([...target.searchParams.keys()])].sort();
        }
      } catch (_error) {
        // Keep malformed/foreign hrefs out of the evidence packet.
      }
    }
    const item = {
      tag,
      role,
      type,
      data_qa: dataQa,
      name,
      id,
      aria_label: ariaLabel,
      placeholder,
      text,
      href_path: hrefPath,
      href_query_keys: hrefQueryKeys,
    };
    const identity = JSON.stringify(item);
    if (seen.has(identity)) continue;
    seen.add(identity);
    output.push(item);
    if (output.length >= 80) break;
  }
  return output;
}

async function inspectIssue130SourceCopyMenu() {
  if (location.origin !== "https://hh.ru" || location.pathname !== "/applicant/profile/me" || location.search) throw new Error("APP_CLONE_SOURCE_ROUTE_INVALID");
  const fingerprint = "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62";
  const matches = [];
  for (const button of document.querySelectorAll('button[data-qa="resume-list-action-more"]')) {
    if (!visible(button)) continue;
    for (let owner = button.parentElement, depth = 0; owner && depth < 12; owner = owner.parentElement, depth++) {
      const ids = new Set(Array.from(owner.querySelectorAll('a[href]')).map((node) => {
        try { const url = new URL(node.href); const match = url.origin === location.origin && /^\/resume\/([A-Za-z0-9_-]{8,128})\/?$/.exec(url.pathname); return match ? match[1] : null; } catch (_error) { return null; }
      }).filter(Boolean));
      if (ids.size === 1) { if (await sha256Ref([...ids][0]) === fingerprint) matches.push({button, rawId:[...ids][0]}); break; }
    }
  }
  if (matches.length !== 1) throw new Error("APP_CLONE_SOURCE_OWNER_UNPROVEN");
  matches[0].button.click();
  await sleep(500);
  return { action: "resume_create_inspected", state: "RESUME_CREATE_INSPECTED", route: "/applicant/profile/me", navigation_query_mode: "CANONICAL_NO_QUERY", navigation_query_keys: [], form_count: 0, forms: [], control_names: [], relevant_data_qa_tokens: [], headings: [], all_data_qa_tokens: resumeCreateQaTokens(document.body).filter(value => !value.startsWith("resume-card-link-")), interactive_controls: resumeCreateInteractiveControls(document.body).filter((item) => /коп|дубли|copy|clone|duplicate/i.test(item.text || "") || /(?:^|[- ])(?:copy|clone|duplicate)(?:[- ]|$)/i.test(item.data_qa || "")).map((item) => ({...item, href_path: item.href_path ? item.href_path.replaceAll(matches[0].rawId, "{source_resume}") : null})) };
}

async function commitIssue130CanonicalCopy() {
  await inspectIssue130SourceCopyMenu();
  const buttons = Array.from(document.querySelectorAll('button[data-qa="operations-list-duplicate-resume"]')).filter(node => visible(node) && normalizedProbeText(node.textContent, 120) === "Дублировать");
  if (buttons.length !== 1) throw new Error("APP_CLONE_EXACT_ACTION_UNPROVEN");
  buttons[0].click();
  await sleep(1200);
  const current = new URL(location.href);
  const match = /^\/resume\/([A-Za-z0-9_-]{8,128})(?:\/|$)/.exec(current.pathname);
  const newFingerprint = match ? await sha256Ref(match[1]) : null;
  const scrub = value => typeof value === "string" ? value.replace(/\b[a-f0-9]{32,64}\b/g, "{resume_id}") : value;
  return {action:"issue130_copy_observed", state:"COPY_ACTION_DISPATCHED", current_route:scrub(current.pathname), new_fingerprint:newFingerprint, all_data_qa_tokens:resumeCreateQaTokens(document.body).filter(value => !value.startsWith("resume-card-link-")), interactive_controls:resumeCreateInteractiveControls(document.body).filter(item => !(item.data_qa || "").startsWith("resume-card-link-")).map(item => ({...item, href_path:scrub(item.href_path)}))};
}

async function inspectIssue130CanonicalBaseCopyMenu() {
  if (location.origin !== "https://hh.ru" || location.pathname !== "/applicant/profile/me" || location.search) throw new Error("APP_OPP0119_FORK_SOURCE_ROUTE_INVALID");
  const fingerprint = "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b";
  const matches = [];
  for (const button of document.querySelectorAll('button[data-qa="resume-list-action-more"]')) {
    if (!visible(button)) continue;
    for (let owner = button.parentElement, depth = 0; owner && depth < 12; owner = owner.parentElement, depth++) {
      const ids = new Set(Array.from(owner.querySelectorAll('a[href]')).map((node) => {
        try { const url = new URL(node.href); const match = url.origin === location.origin && /^\/resume\/([A-Za-z0-9_-]{8,128})\/?$/.exec(url.pathname); return match ? match[1] : null; } catch (_error) { return null; }
      }).filter(Boolean));
      if (ids.size === 1) { if (await sha256Ref([...ids][0]) === fingerprint) matches.push({button, rawId:[...ids][0]}); break; }
    }
  }
  if (matches.length !== 1) throw new Error("APP_OPP0119_FORK_SOURCE_OWNER_UNPROVEN");
  matches[0].button.click();
  await sleep(500);
}

async function commitIssue130Opp0119ForkCopy() {
  await inspectIssue130CanonicalBaseCopyMenu();
  const buttons = Array.from(document.querySelectorAll('button[data-qa="operations-list-duplicate-resume"]')).filter(node => visible(node) && normalizedProbeText(node.textContent, 120) === "Дублировать");
  if (buttons.length !== 1) throw new Error("APP_OPP0119_FORK_EXACT_ACTION_UNPROVEN");
  buttons[0].click();
  await sleep(1200);
  const current = new URL(location.href);
  const match = /^\/resume\/([A-Za-z0-9_-]{8,128})(?:\/|$)/.exec(current.pathname);
  const newFingerprint = match ? await sha256Ref(match[1]) : null;
  const scrub = value => typeof value === "string" ? value.replace(/\b[a-f0-9]{32,64}\b/g, "{resume_id}") : value;
  return {action:"issue130_opp0119_fork_copy_observed", state:"COPY_ACTION_DISPATCHED", current_route:scrub(current.pathname), new_fingerprint:newFingerprint, all_data_qa_tokens:resumeCreateQaTokens(document.body).filter(value => !value.startsWith("resume-card-link-")), interactive_controls:resumeCreateInteractiveControls(document.body).filter(item => !(item.data_qa || "").startsWith("resume-card-link-")).map(item => ({...item, href_path:scrub(item.href_path)}))};
}

function inspectResumeCreate() {
  requireResumeCreateRoute();
  const root = resumeCreateContentRoot();
  const forms = [];
  for (const form of root.querySelectorAll("form")) {
    if (inGlobalPageChrome(form)) continue;
    const method = String(form.method || "GET").toUpperCase();
    const action = sanitizeCreateFormAction(form);
    if ((method === "GET" || method === "POST") && action !== null) {
      forms.push({ method, action });
    }
  }
  const controlNames = new Set();
  const qaTokens = new Set();
  for (const node of root.querySelectorAll("input, select, textarea, button")) {
    if (inGlobalPageChrome(node)) continue;
    const name = node.getAttribute("name");
    if (typeof name === "string" && name.trim()) controlNames.add(name.trim());
    const qa = node.getAttribute("data-qa");
    if (typeof qa === "string" && qa.trim() && RESUME_CREATE_RELEVANT.test(qa)) {
      qaTokens.add(qa.trim());
    }
  }
  const current = new URL(window.location.href);
  const queryKeys = [...new Set([...current.searchParams.keys()])].sort();
  const exactTrackingQuery =
    current.searchParams.size === 2 &&
    current.searchParams.get("hhtmFrom") === "resume_profile_front" &&
    current.searchParams.get("hhtmFromLabel") === "create_resume_header";
  const headings = resumeCreateHeadings(root);
  const allQaTokens = resumeCreateQaTokens(root);
  const interactiveControls = resumeCreateInteractiveControls(root);
  return {
    state: "RESUME_CREATE_INSPECTED",
    route: current.pathname.replace(/\/$/, ""),
    navigation_query_mode:
      current.searchParams.size === 0
        ? "CANONICAL_NO_QUERY"
        : exactTrackingQuery
          ? "EXACT_TRACKING_QUERY"
          : "CANONICAL_QUERY_VARIANT",
    navigation_query_keys: queryKeys,
    form_count: forms.length,
    forms,
    control_names: [...controlNames].sort(),
    relevant_data_qa_tokens: [...qaTokens].sort(),
    all_data_qa_tokens: allQaTokens,
    headings,
    interactive_controls: interactiveControls,
  };
}

async function openProfessionalRoleChooser() {
  const current = requireResumeCreateRoute();
  if (current.pathname.replace(/\/$/, "") !== "/profile/resume/professional_role") {
    throw new Error("APP_RESUME_CREATE_ROLE_CHOOSER_ROUTE_INVALID");
  }

  const controls = Array.from(
    document.querySelectorAll(
      '[data-qa="resume-profile-card-select-job"][role="button"]'
    )
  ).filter((node) => node instanceof HTMLElement && visible(node));

  if (controls.length !== 1) {
    throw new Error("APP_RESUME_CREATE_ROLE_CHOOSER_CONTROL_AMBIGUOUS");
  }

  const before = inspectResumeCreate();
  const beforeQa = new Set(before.all_data_qa_tokens);
  const beforeControls = new Set(
    before.interactive_controls.map((item) => JSON.stringify(item))
  );
  controls[0].click();

  let after = null;
  for (let attempt = 0; attempt < 30; attempt += 1) {
    await sleep(100);
    const candidate = inspectResumeCreate();
    const newQa = candidate.all_data_qa_tokens.filter(
      (token) => !beforeQa.has(token)
    );
    const newControls = candidate.interactive_controls.filter(
      (item) => !beforeControls.has(JSON.stringify(item))
    );
    const chooserSignal =
      newControls.some((item) =>
        ["combobox", "option", "radio"].includes(item.role || "") ||
        ["input", "select", "textarea"].includes(item.tag || "")
      ) ||
      newQa.some((token) =>
        ["professional", "role", "special", "tree", "popup", "search"].some(
          (needle) => token.toLowerCase().includes(needle)
        )
      );
    if (chooserSignal) {
      after = candidate;
      break;
    }
  }

  if (after === null) {
    throw new Error("APP_RESUME_CREATE_ROLE_CHOOSER_NOT_OPENED");
  }

  return {
    state: "RESUME_CREATE_ROLE_CHOOSER_INSPECTED",
    route: after.route,
    navigation_query_keys: after.navigation_query_keys,
    headings: after.headings,
    all_data_qa_tokens: after.all_data_qa_tokens,
    interactive_controls: after.interactive_controls,
  };
}

function setNativeTextValue(control, value) {
  if (!(control instanceof HTMLInputElement)) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INPUT_INVALID");
  }
  const descriptor = Object.getOwnPropertyDescriptor(
    HTMLInputElement.prototype,
    "value"
  );
  if (!descriptor || typeof descriptor.set !== "function") {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_SETTER_MISSING");
  }
  descriptor.set.call(control, value);
  control.dispatchEvent(
    new InputEvent("input", {
      bubbles: true,
      inputType: "insertText",
      data: value,
    })
  );
  control.dispatchEvent(new Event("change", { bubbles: true }));
}

async function probeProfessionalRoleQueries(queries) {
  if (
    !Array.isArray(queries) ||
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

  await openProfessionalRoleChooser();

  const inputs = Array.from(
    document.querySelectorAll(
      'input[data-qa="resume-profile-position-input"][role="combobox"]'
    )
  ).filter((node) => node instanceof HTMLInputElement && visible(node));

  if (inputs.length !== 1) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INPUT_AMBIGUOUS");
  }

  const control = inputs[0];
  const queryResults = [];
  for (const query of queries) {
    setNativeTextValue(control, query);
    await sleep(1200);

    const root = resumeCreateContentRoot();
    queryResults.push({
      query,
      all_data_qa_tokens: resumeCreateQaTokens(root),
      interactive_controls: resumeCreateInteractiveControls(root),
    });

    setNativeTextValue(control, "");
    await sleep(250);
  }

  return {
    state: "RESUME_CREATE_ROLE_QUERIES_INSPECTED",
    route: new URL(window.location.href).pathname.replace(/\/$/, ""),
    query_results: queryResults,
  };
}

function roleQueryDispatchEvidence(query) {
  if (typeof query !== "string" || !query.trim() || query.length > 120) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INVALID");
  }

  const inputs = Array.from(
    document.querySelectorAll(
      'input[data-qa="resume-profile-position-input"][role="combobox"]'
    )
  ).filter((node) => node instanceof HTMLInputElement && visible(node));

  if (inputs.length !== 1) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INPUT_AMBIGUOUS");
  }

  return {
    control: inputs[0],
    evidence: {
      state: "RESUME_CREATE_ROLE_QUERY_READY",
      route: new URL(window.location.href).pathname.replace(/\/$/, ""),
      query,
    },
  };
}

function inspectProfessionalRoleQuery(query) {
  if (typeof query !== "string" || !query.trim() || query.length > 120) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INVALID");
  }

  const labels = exactRoleLabels(query);
  const candidates = exactRoleSelectableCandidates(query);
  const root = resumeCreateContentRoot();

  return {
    state: "RESUME_CREATE_ROLE_QUERY_VERIFIED",
    route: new URL(window.location.href).pathname.replace(/\/$/, ""),
    query,
    exact_label_count: labels.length,
    exact_match_count: candidates.length,
    candidate_radio_data_qa: candidates
      .map(({ radio }) =>
        normalizedProbeText(radio.getAttribute("data-qa"), 200)
      )
      .filter((value) => value !== null),
    all_data_qa_tokens: resumeCreateQaTokens(root),
    interactive_controls: resumeCreateInteractiveControls(root),
  };
}

function exactRoleLabels(query) {
  return Array.from(document.querySelectorAll("label"))
    .filter((node) => node instanceof HTMLLabelElement && visible(node))
    .filter((node) => normalizedProbeText(node.textContent) === query);
}

function exactRoleSelectableCandidates(query) {
  const output = [];
  const seenRadios = new Set();
  for (const label of exactRoleLabels(query)) {
    const radio = exactRoleRadioForLabel(label);
    if (!(radio instanceof HTMLInputElement) || radio.type !== "radio") continue;
    // HH may render a duplicate hidden radio for the same visible role label.
    // Only a currently visible/selectable radio is eligible for an exact UI action.
    if (!visible(radio)) continue;
    if (seenRadios.has(radio)) continue;
    seenRadios.add(radio);
    output.push({ label, radio });
  }
  return output;
}

async function probeProfessionalRoleSingleQuery(query) {
  if (typeof query !== "string" || !query.trim() || query.length > 120) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INVALID");
  }

  const inputs = Array.from(
    document.querySelectorAll(
      'input[data-qa="resume-profile-position-input"][role="combobox"]'
    )
  ).filter((node) => node instanceof HTMLInputElement && visible(node));

  if (inputs.length !== 1) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INPUT_AMBIGUOUS");
  }

  const control = inputs[0];
  setNativeTextValue(control, query);

  let labels = [];
  let candidates = [];
  for (let attempt = 0; attempt < 40; attempt += 1) {
    await sleep(100);
    labels = exactRoleLabels(query);
    candidates = exactRoleSelectableCandidates(query);
    if (candidates.length === 1) break;
  }

  const root = resumeCreateContentRoot();
  return {
    state: "RESUME_CREATE_ROLE_QUERY_INSPECTED",
    route: new URL(window.location.href).pathname.replace(/\/$/, ""),
    query,
    exact_label_count: labels.length,
    exact_match_count: candidates.length,
    candidate_radio_data_qa: candidates
      .map(({ radio }) =>
        normalizedProbeText(radio.getAttribute("data-qa"), 200)
      )
      .filter((value) => value !== null),
    all_data_qa_tokens: resumeCreateQaTokens(root),
    interactive_controls: resumeCreateInteractiveControls(root),
  };
}

function exactRoleRadioForLabel(label) {
  if (!(label instanceof HTMLLabelElement)) return null;

  const direct = label.querySelector('input[type="radio"]');
  if (direct instanceof HTMLInputElement) return direct;

  const forId = label.getAttribute("for");
  if (forId) {
    const byFor = document.getElementById(forId);
    if (byFor instanceof HTMLInputElement && byFor.type === "radio") {
      return byFor;
    }
  }

  const container =
    label.closest('[data-qa="radio-container"], [role="radio"], div') ||
    label.parentElement;
  if (container instanceof Element) {
    const nearby = container.querySelector('input[type="radio"]');
    if (nearby instanceof HTMLInputElement) return nearby;
  }

  const next = label.nextElementSibling;
  if (next instanceof HTMLInputElement && next.type === "radio") return next;
  return null;
}

function roleSelectionDispatchEvidence(query) {
  if (typeof query !== "string" || !query.trim() || query.length > 120) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INVALID");
  }

  const labels = exactRoleLabels(query);
  const candidates = exactRoleSelectableCandidates(query);
  if (candidates.length !== 1) {
    throw new Error("APP_RESUME_CREATE_ROLE_EXACT_MATCH_AMBIGUOUS");
  }

  const { label, radio } = candidates[0];
  return {
    label,
    radio,
    evidence: {
      state: "RESUME_CREATE_ROLE_SELECTION_READY",
      route: new URL(window.location.href).pathname.replace(/\/$/, ""),
      query,
      exact_label_count: labels.length,
      exact_match_count: candidates.length,
      selected_radio_data_qa: normalizedProbeText(
        radio.getAttribute("data-qa"),
        200
      ),
    },
  };
}

let activeResumeRoleCommitTrace = null;

function roleCommitTraceTargetKind(target, query) {
  if (!(target instanceof Element)) return null;
  const next = target.closest('[data-qa="resume-profile-next-screen"]');
  if (next instanceof HTMLButtonElement) return "NEXT_BUTTON";

  for (const candidate of exactRoleSelectableCandidates(query)) {
    if (target === candidate.radio || target === candidate.label) return "ROLE_CONTROL";
    if (candidate.label.contains(target)) return "ROLE_CONTROL";
  }
  return null;
}

function startResumeRoleCommitTrace(query) {
  if (activeResumeRoleCommitTrace !== null) {
    throw new Error("APP_RESUME_CREATE_ROLE_TRACE_ALREADY_ACTIVE");
  }
  if (typeof query !== "string" || !query.trim() || query.length > 120) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INVALID");
  }
  const events = [];
  const eventTypes = [
    "focusin",
    "keydown",
    "keyup",
    "pointerdown",
    "pointerup",
    "mousedown",
    "mouseup",
    "click",
    "input",
    "change",
  ];
  const listener = (event) => {
    if (events.length >= 100) return;
    const target = event.target;
    const kind = roleCommitTraceTargetKind(target, query);
    if (kind === null || !(target instanceof Element)) return;
    const active = document.activeElement;
    events.push({
      kind,
      type: event.type,
      is_trusted: event.isTrusted === true,
      target_tag: target.tagName.toLowerCase(),
      target_type: normalizedProbeText(target.getAttribute("type"), 80),
      target_data_qa: normalizedProbeText(target.getAttribute("data-qa"), 200),
      target_checked:
        target instanceof HTMLInputElement && target.type === "radio"
          ? target.checked
          : null,
      key:
        event instanceof KeyboardEvent
          ? normalizedProbeText(event.key, 40)
          : null,
      code:
        event instanceof KeyboardEvent
          ? normalizedProbeText(event.code, 40)
          : null,
      active_data_qa:
        active instanceof Element
          ? normalizedProbeText(active.getAttribute("data-qa"), 200)
          : null,
    });
  };
  for (const type of eventTypes) {
    document.addEventListener(type, listener, true);
  }
  activeResumeRoleCommitTrace = { query, events, eventTypes, listener };
  return {
    state: "RESUME_CREATE_ROLE_TRACE_STARTED",
    route: new URL(window.location.href).pathname.replace(/\/$/, ""),
    query,
  };
}

function stopResumeRoleCommitTrace() {
  const trace = activeResumeRoleCommitTrace;
  if (trace === null) {
    throw new Error("APP_RESUME_CREATE_ROLE_TRACE_NOT_ACTIVE");
  }
  for (const type of trace.eventTypes) {
    document.removeEventListener(type, trace.listener, true);
  }
  activeResumeRoleCommitTrace = null;
  return {
    state: "RESUME_CREATE_ROLE_TRACE_STOPPED",
    route: new URL(window.location.href).pathname.replace(/\/$/, ""),
    query: trace.query,
    events: trace.events.slice(),
    role_checked: exactRoleSelectableCandidates(trace.query).length === 1
      ? exactRoleSelectableCandidates(trace.query)[0].radio.checked
      : null,
    next_disabled: (() => {
      const controls = Array.from(
        document.querySelectorAll('[data-qa="resume-profile-next-screen"]')
      ).filter((node) => node instanceof HTMLButtonElement && visible(node));
      return controls.length === 1
        ? controls[0].disabled || controls[0].getAttribute("aria-disabled") === "true"
        : null;
    })(),
  };
}

function focusExactProfessionalRoleRadio(query) {
  if (typeof query !== "string" || !query.trim() || query.length > 120) {
    throw new Error("APP_RESUME_CREATE_ROLE_QUERY_INVALID");
  }

  const labels = exactRoleLabels(query);
  const candidates = exactRoleSelectableCandidates(query);
  if (candidates.length !== 1) {
    throw new Error("APP_RESUME_CREATE_ROLE_EXACT_MATCH_AMBIGUOUS");
  }

  const { radio } = candidates[0];
  radio.scrollIntoView({ block: "center", inline: "center" });
  radio.focus({ preventScroll: true });
  if (document.activeElement !== radio) {
    throw new Error("APP_RESUME_CREATE_ROLE_RADIO_FOCUS_UNPROVEN");
  }

  return {
    state: "RESUME_CREATE_ROLE_RADIO_FOCUSED",
    route: new URL(window.location.href).pathname.replace(/\/$/, ""),
    query,
    exact_label_count: labels.length,
    exact_match_count: candidates.length,
    selected_radio_data_qa: normalizedProbeText(
      radio.getAttribute("data-qa"),
      200
    ),
    selected_radio_checked_before: radio.checked,
    selected_radio_focused: document.activeElement === radio,
  };
}

function inspectProfessionalRoleSelection(query) {
  const prepared = roleSelectionDispatchEvidence(query);
  const { radio, evidence } = prepared;
  const nextControls = Array.from(
    document.querySelectorAll('[data-qa="resume-profile-next-screen"]')
  ).filter((node) => node instanceof HTMLButtonElement && visible(node));

  const next = nextControls.length === 1 ? nextControls[0] : null;
  const form = next instanceof HTMLButtonElement ? next.form : null;
  let formActionPath = null;
  if (form instanceof HTMLFormElement && form.action) {
    try {
      const formUrl = new URL(form.action, window.location.href);
      if (formUrl.hostname.toLowerCase() === "hh.ru") {
        formActionPath = formUrl.pathname;
      }
    } catch (_error) {
      // Keep malformed/cross-origin form actions out of structural evidence.
    }
  }

  return {
    state: "RESUME_CREATE_ROLE_SELECTION_VERIFIED",
    route: evidence.route,
    query,
    exact_label_count: evidence.exact_label_count,
    exact_match_count: evidence.exact_match_count,
    selected_text: query,
    selected_radio_data_qa: evidence.selected_radio_data_qa,
    selected_radio_checked: radio.checked,
    next_screen_present: next !== null,
    next_screen_disabled:
      next instanceof HTMLButtonElement
        ? next.disabled || next.getAttribute("aria-disabled") === "true"
        : true,
    next_control_tag:
      next instanceof HTMLButtonElement ? next.tagName.toLowerCase() : null,
    next_control_type:
      next instanceof HTMLButtonElement
        ? normalizedProbeText(next.getAttribute("type"), 80)
        : null,
    next_control_text:
      next instanceof HTMLButtonElement
        ? normalizedProbeText(next.textContent, 180)
        : null,
    next_control_form_present: form instanceof HTMLFormElement,
    next_control_form_method:
      form instanceof HTMLFormElement
        ? String(form.method || "GET").toUpperCase()
        : null,
    next_control_form_action_path: formActionPath,
    next_control_form_data_qa:
      form instanceof HTMLFormElement
        ? normalizedProbeText(form.getAttribute("data-qa"), 200)
        : null,
  };
}

function inspectResumeWizardPage() {
  const current = new URL(window.location.href);
  const route = current.pathname.replace(/\/$/, "");
  if (
    current.protocol !== "https:" ||
    current.hostname.toLowerCase() !== "hh.ru" ||
    !route.startsWith("/profile/resume/")
  ) {
    throw new Error("APP_RESUME_WIZARD_ROUTE_INVALID");
  }

  const root = resumeCreateContentRoot();
  return {
    state: "RESUME_WIZARD_PAGE_INSPECTED",
    network_diagnostic: (() => { try { const value = JSON.parse(document.documentElement.getAttribute("data-jsos-resume-create-network-diagnostic") || "[]"); return Array.isArray(value) ? value.filter((item) => typeof item === "string" && /^[A-Za-z0-9_:.-]{1,240}$/.test(item)).slice(0, 30) : []; } catch (_error) { return []; } })(),
    route,
    navigation_query_keys: [...new Set([...current.searchParams.keys()])].sort(),
    headings: [...Array.from(root.querySelectorAll('[role="alert"], [class*="error"]')).filter((node) => visible(node) && !inGlobalPageChrome(node)).map((node) => normalizedProbeText(node.innerText, 500)).filter(Boolean).slice(0, 8), ...resumeCreateHeadings(root), ...Array.from(root.querySelectorAll('[data-qa="resume-profile-screen resume-profile-screen_professional_role"]')).filter(visible).map((node) => normalizedProbeText(node.innerText, 2000)).filter(Boolean)],
    all_data_qa_tokens: resumeCreateQaTokens(root),
    interactive_controls: resumeCreateInteractiveControls(root),
  };
}

async function probeRoleCategorySearchFromModal() {
  const submitControls = Array.from(document.querySelectorAll('[data-qa="category-modal-submit"]'))
    .filter((node) => node instanceof HTMLButtonElement && visible(node));
  const searchInputs = Array.from(document.querySelectorAll('input[data-qa="tree-selector-search-input"]'))
    .filter((node) => node instanceof HTMLInputElement && visible(node));
  if (submitControls.length !== 1 || searchInputs.length !== 1) {
    throw new Error("APP_RESUME_CREATE_ROLE_CATEGORY_MODAL_UNPROVEN");
  }
  const control = searchInputs[0];
  const diagnostics = [];
  const template = document.getElementById("HH-Lux-InitialState");
  if (template instanceof HTMLTemplateElement) {
    try {
      const root = JSON.parse(template.content.textContent || "{}");
      for (const key of Object.keys(root).filter((key) => /prof|categor|special/i.test(key))) {
        if (/^[A-Za-z][A-Za-z0-9_]{0,80}$/.test(key)) diagnostics.push("state_key:" + key);
      }
    } catch (_error) { diagnostics.push("state_parse_failed"); }
  }
  diagnostics.push("tree_count:" + document.querySelectorAll('[data-qa="tree-selector-container"]').length);
  diagnostics.push("item_count:" + document.querySelectorAll('[data-qa~="tree-selector-item"]').length);
  const tokens = new Set();
  const controls = new Map();
  const treeRoot = () => {
    const tree = document.querySelector('[data-qa="tree-selector-container"]');
    if (!(tree instanceof HTMLElement)) {
      throw new Error("APP_RESUME_CREATE_ROLE_CATEGORY_TREE_UNPROVEN");
    }
    return tree;
  };
  const collect = () => {
    const tree = treeRoot();
    for (const token of resumeCreateQaTokens(tree)) tokens.add(token);
    for (const item of resumeCreateInteractiveControls(tree)) {
      controls.set(JSON.stringify(item), item);
    }
    if (tokens.size > 200 || controls.size > 80) {
      throw new Error("APP_RESUME_CREATE_ROLE_CATEGORY_TREE_OVERFLOW");
    }
  };
  const scan = async () => {
    const tree = treeRoot();
    const candidates = [tree, ...tree.querySelectorAll("*")];
    for (let node = tree.parentElement; node instanceof HTMLElement; node = node.parentElement) {
      candidates.push(node);
    }
    const scrollers = candidates.filter((node) => {
      if (!(node instanceof HTMLElement) || !visible(node) || node.clientHeight <= 0 ||
          node.scrollHeight <= node.clientHeight + 10) return false;
      const originalTop = node.scrollTop;
      node.scrollTop = originalTop === 0 ? 1 : 0;
      const proven = node.scrollTop !== originalTop;
      node.scrollTop = originalTop;
      return proven;
    });
    for (const node of scrollers) {
      if (diagnostics.length < 40) diagnostics.push(
        "scroller:" + node.tagName + ":" + (node.getAttribute("data-qa") || "none") +
        ":" + node.clientHeight + ":" + node.scrollHeight + ":" + getComputedStyle(node).overflowY
      );
    }
    collect();
    if (scrollers.length === 0 || scrollers.length > 4) {
      throw new Error("APP_RESUME_CREATE_ROLE_CATEGORY_SCROLLER_UNPROVEN");
    }
    for (const scroller of scrollers) {
    const originalTop = scroller.scrollTop;
    let complete = false;
    try {
      for (let page = 0; page < 24; page += 1) {
        scroller.scrollTop = page * Math.max(100, scroller.clientHeight - 40);
        scroller.dispatchEvent(new Event("scroll", {bubbles: false}));
        await sleep(200);
        collect();
        if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2) {
          complete = true;
          break;
        }
      }
    } finally {
      scroller.scrollTop = originalTop;
    }
    if (!complete) throw new Error("APP_RESUME_CREATE_ROLE_CATEGORY_SCAN_INCOMPLETE");
    }
  };

  // Inspect all current categories before using any search wording.
  setNativeTextValue(control, "");
  await sleep(300);
  await scan();
  const observedItLabels = [...controls.values()].filter((item) =>
    item.role === "button" &&
    /(?:^| )tree-selector-item-category-\d+(?: |$)/.test(item.data_qa || "") &&
    typeof item.text === "string" && item.text.startsWith("Информационные технологии")
  );
  if (observedItLabels.length === 1) {
    const category = observedItLabels[0];
    let matches = [];
    const tree = treeRoot();
    for (let page = 0; page < 24; page += 1) {
      tree.scrollTop = page * Math.max(100, tree.clientHeight - 40);
      tree.dispatchEvent(new Event("scroll", {bubbles: false}));
      await sleep(200);
      matches = Array.from(treeRoot().querySelectorAll('[role="button"][data-qa]'))
        .filter((node) => node.getAttribute("data-qa") === category.data_qa &&
          normalizedProbeText(node.textContent, 180) === category.text && visible(node));
      if (matches.length === 1) break;
      if (tree.scrollTop + tree.clientHeight >= tree.scrollHeight - 2) break;
    }
    if (matches.length !== 1) throw new Error("APP_RESUME_CREATE_ROLE_CATEGORY_BINDING_UNPROVEN");
    // Expand only an observed category button. Never select a checkbox or save.
    matches[0].click();
    await sleep(300);
    setNativeTextValue(control, "");
    await sleep(300);
    await scan();
  }
  return {
    state: "RESUME_CREATE_ROLE_CATEGORY_SEARCHED",
    route: new URL(window.location.href).pathname.replace(/\/$/, ""),
    query_results: [{
      query: "",
      diagnostics,
      all_data_qa_tokens: [...tokens].sort(),
      interactive_controls: [...controls.values()],
    }],
  };
}

async function commitObservedProjectCategory(query) {
  requireResumeCreateRoute();
  if (query !== "Delivery Manager" || inspectProfessionalRoleSelection(query).selected_radio_checked !== true) {
    throw new Error("APP_RESUME_CREATE_CATEGORY_ROLE_UNPROVEN");
  }
  const tree = document.querySelector('[data-qa="tree-selector-container"]');
  if (!(tree instanceof HTMLElement) || !visible(tree)) throw new Error("APP_RESUME_CREATE_CATEGORY_TREE_UNPROVEN");
  let labels = [];
  for (let page = 0; page < 24; page += 1) {
    tree.scrollTop = page * Math.max(100, tree.clientHeight - 40);
    tree.dispatchEvent(new Event("scroll", {bubbles: false}));
    await sleep(200);
    labels = Array.from(tree.querySelectorAll('label[data-qa~="tree-selector-item-107"][data-qa~="tree-selector-child-category-11"]'))
      .filter((node) => visible(node) && normalizedProbeText(node.textContent, 180) === "Руководитель проектов");
    if (labels.length === 1) break;
    if (tree.scrollTop + tree.clientHeight >= tree.scrollHeight - 2) break;
  }
  if (labels.length !== 1) throw new Error("APP_RESUME_CREATE_CATEGORY_EXACT_BINDING_UNPROVEN");
  const inputs = labels[0].querySelectorAll('input[type="checkbox"][data-qa~="tree-selector-input-107"]');
  if (inputs.length !== 1) throw new Error("APP_RESUME_CREATE_CATEGORY_CHECKBOX_UNPROVEN");
  if (!inputs[0].checked) labels[0].click();
  await sleep(300);
  if (!inputs[0].checked) throw new Error("APP_RESUME_CREATE_CATEGORY_SELECTION_UNPROVEN");
  const saves = Array.from(document.querySelectorAll('button[data-qa="category-modal-submit"]')).filter(visible);
  if (saves.length !== 1 || saves[0].disabled) throw new Error("APP_RESUME_CREATE_CATEGORY_SAVE_UNPROVEN");
  saves[0].click();
  return { action: "resume_create_exact_category_committed", category_id: "11", professional_role_id: "107" };
}

function focusNextControlAfterProfessionalRole(query) {
  const selection = inspectProfessionalRoleSelection(query);
  if (
    selection.selected_radio_checked !== true ||
    selection.next_screen_present !== true ||
    selection.next_screen_disabled === true ||
    selection.exact_match_count !== 1
  ) {
    throw new Error("APP_RESUME_CREATE_ROLE_NEXT_PRECONDITION_UNPROVEN");
  }

  const nextControls = Array.from(
    document.querySelectorAll('[data-qa="resume-profile-next-screen"]')
  ).filter((node) => node instanceof HTMLButtonElement && visible(node));

  if (nextControls.length !== 1) {
    throw new Error("APP_RESUME_CREATE_NEXT_CONTROL_AMBIGUOUS");
  }

  const control = nextControls[0];
  control.scrollIntoView({ block: "center", inline: "center" });
  control.focus({ preventScroll: true });
  if (document.activeElement !== control) {
    throw new Error("APP_RESUME_CREATE_NEXT_CONTROL_FOCUS_UNPROVEN");
  }

  return {
    state: "RESUME_CREATE_ROLE_NEXT_FOCUSED",
    route: selection.route,
    query,
    selected_text: selection.selected_text,
    selected_radio_data_qa: selection.selected_radio_data_qa,
    selected_radio_checked: selection.selected_radio_checked,
    next_screen_present: selection.next_screen_present,
    next_screen_disabled: selection.next_screen_disabled,
    next_control_data_qa: normalizedProbeText(
      control.getAttribute("data-qa"),
      200
    ),
    next_control_focused: document.activeElement === control,
  };
}

function hrefResumeId(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value, window.location.origin);
    const match = /^\/resume\/([A-Za-z0-9_-]{8,128})\/?$/.exec(url.pathname);
    return match ? match[1] : null;
  } catch (_error) {
    return null;
  }
}

function explicitResumeControlIdentity(node) {
  const direct = [
    node.getAttribute("data-qa"),
    node.getAttribute("name"),
    node.getAttribute("id"),
    node.getAttribute("aria-label"),
  ]
    .filter((value) => typeof value === "string")
    .join(" ")
    .toLowerCase();
  return direct.includes("resume") || direct.includes("резюм");
}

function resumeCandidates(serverState = null) {
  const known = new Set();
  const numericDrivers = new Map();
  const entries = serverState && Array.isArray(serverState.entries) ? serverState.entries : [];
  for (const node of document.querySelectorAll('input[type="radio"], [role="radio"]')) {
    const rawValue = node.getAttribute("value") || node.getAttribute("data-value") ||
      node.getAttribute("data-resume-id");
    if (!rawValue) continue;
    const matches = entries.filter((entry) =>
      entry.raw_id === rawValue || entry.numeric_id === rawValue
    );
    if (matches.length !== 1) continue;
    const card = node.closest("label, [role=radio], [data-qa*=resume]");
    if (!visible(node) && !(card && visible(card))) continue;
    const rawId = matches[0].raw_id;
    if (!numericDrivers.has(rawId)) numericDrivers.set(rawId, []);
    numericDrivers.get(rawId).push(node);
    known.add(rawId);
  }

  for (const node of document.querySelectorAll('a[href*="/resume/"]')) {
    const id = hrefResumeId(node.getAttribute("href"));
    if (id) known.add(id);
  }

  for (const node of document.querySelectorAll("[data-resume-id]")) {
    const id = node.getAttribute("data-resume-id");
    if (id && RESUME_ID.test(id)) known.add(id);
  }

  for (const node of document.querySelectorAll("input, option")) {
    const dataResumeId = node.getAttribute("data-resume-id");
    if (dataResumeId && RESUME_ID.test(dataResumeId)) {
      known.add(dataResumeId);
      continue;
    }
    const value = node.getAttribute("value");
    if (value && RESUME_ID.test(value) && explicitResumeControlIdentity(node)) {
      known.add(value);
    }
  }

  const selected = new Set();
  for (const id of known) {
    const escaped = CSS.escape(id);
    const nodes = document.querySelectorAll(
      '[data-resume-id="' + escaped + '"], input[value="' + escaped +
        '"], option[value="' + escaped + '"], a[href*="/resume/' + escaped + '"]'
    );
    for (const node of nodes) {
      const card = node.closest('[data-qa*="resume"], label, [role="radio"]');
      const directSelected =
        node.getAttribute("aria-checked") === "true" ||
        (node instanceof HTMLInputElement && node.type !== "hidden" && node.checked) ||
        (node instanceof HTMLOptionElement && node.selected);
      const cardSelected = card && card.getAttribute("aria-checked") === "true";
      if (directSelected || cardSelected) selected.add(id);
    }
  }

  for (const [id, drivers] of numericDrivers) {
    if (drivers.some((node) =>
      (node instanceof HTMLInputElement && node.checked) ||
      node.getAttribute("aria-checked") === "true"
    )) selected.add(id);
  }

  const candidateIds = [...known];
  const candidateLabels = candidateIds.map((id) => {
    if (numericDrivers.has(id)) {
      const node = numericDrivers.get(id)[0];
      const card = node.closest("label, [role=radio], [data-qa*=resume]") || node;
      return (card.textContent || "").replace(/\\s+/g, " ").trim().slice(0, 300);
    }
    const escaped = CSS.escape(id);
    const matchingInputs = Array.from(
      document.querySelectorAll(
        '[data-resume-id="' + escaped + '"], input[value="' + escaped +
          '"], option[value="' + escaped + '"], a[href*="/resume/' + escaped + '"]'
      )
    );
    const node =
      matchingInputs.find((item) => {
        if (item.hasAttribute("data-resume-id")) return true;
        if (item instanceof HTMLAnchorElement) {
          return hrefResumeId(item.getAttribute("href")) === id;
        }
        return explicitResumeControlIdentity(item);
      }) || null;
    if (!node) return "";
    const card =
      node.closest('[data-qa*="resume"], label, article, section, [role="radio"], div') ||
      node;
    return (card.textContent || "").replace(/\s+/g, " ").trim().slice(0, 300);
  });

  return {
    candidate_ids: candidateIds,
    selected_ids: [...selected],
    candidate_labels: candidateLabels,
  };
}

function qaTokens() {
  const output = new Set();
  for (const node of document.querySelectorAll("[data-qa]")) {
    const qa = node.getAttribute("data-qa") || "";
    if (/(resume|response|applicant|submit|letter|cover|vacancy)/i.test(qa)) {
      output.add(qa);
    }
  }
  return [...output].sort();
}

function countControls(selector, hints) {
  let count = 0;
  for (const node of document.querySelectorAll(selector)) {
    if (!visible(node)) continue;
    const ctx = contextText(node);
    if (hints.some((hint) => ctx.includes(hint))) count += 1;
  }
  return count;
}

function visibilityWarningText() {
  const nodes = Array.from(
    document.querySelectorAll('[data-qa="hidden-resume-warning"]')
  ).filter(visible);
  const values = [
    ...new Set(
      nodes
        .map((node) => (node.textContent || "").replace(/\s+/g, " ").trim())
        .filter((value) => value.length > 0)
    ),
  ];
  if (values.length > 1) throw new Error("APP_VISIBILITY_WARNING_AMBIGUOUS");
  return values.length === 1 ? values[0] : null;
}

function safeResumeInconsistencyShape(raw, resumes) {
  // Privacy-minimized HH SSR topology only: no raw IDs, keys, field values,
  // resume text, error text, HTML or payload fragments leave this function.
  const kind = (value) => value === null || value === undefined ? "NULL" :
    Array.isArray(value) ? "ARRAY" : typeof value === "object" ? "OBJECT" : "SCALAR";
  const mapKind = kind(raw);
  const map = mapKind === "OBJECT" ? raw : {};
  const keys = Object.keys(map).slice(0, 2000);
  const known = new Set(Object.keys(resumes).slice(0, 2000));
  const numericKeys = keys.filter(key => /^[0-9]{1,20}$/.test(key));
  const matched = numericKeys.filter(key => known.has(key));
  const nested = Object.hasOwn(map, "resume") ? map.resume : null;
  const nestedKind = kind(nested);
  const nestedItems = nestedKind === "ARRAY" ? nested.slice(0, 2000) : [];
  const hasNestedIdentity = (item) => {
    if (kind(item) !== "OBJECT") return false;
    return ["id", "resumeId", "resumeHash", "hash", "numericId"].some(
      key => Object.hasOwn(item, key));
  };
  return {
    schema_version: 1,
    map_kind: mapKind,
    map_key_count: Math.min(Object.keys(map).length, 2000),
    numeric_root_key_count: numericKeys.length,
    numeric_root_keys_matching_resume_count: matched.length,
    non_numeric_root_key_count: keys.length - numericKeys.length,
    resume_key_kind: nestedKind,
    resume_array_length: Math.min(Array.isArray(nested) ? nested.length : 0, 2000),
    nested_items_with_identity_field_count: nestedItems.filter(hasNestedIdentity).length,
    nested_items_with_inconsistencies_field_count: nestedItems.filter(
      item => kind(item) === "OBJECT" &&
        Object.hasOwn(item, "inconsistencies")).length,
    known_resume_count: Math.min(Object.keys(resumes).length, 2000),
  };
}

function parseInitialApplicationState(expectedVacancyId) {
  const template = document.getElementById("HH-Lux-InitialState");
  if (!(template instanceof HTMLTemplateElement)) {
    throw new Error("APP_INITIAL_STATE_MISSING");
  }
  const raw = (template.content.textContent || "").trim();
  if (!raw) throw new Error("APP_INITIAL_STATE_MISSING");

  let state;
  try {
    state = JSON.parse(raw);
  } catch (_error) {
    throw new Error("APP_INITIAL_STATE_INVALID");
  }

  const statuses =
    state && typeof state === "object" ? state.applicantVacancyResponseStatuses : null;
  const status =
    statuses && typeof statuses === "object" ? statuses[expectedVacancyId] : null;
  if (!status || typeof status !== "object") {
    throw new Error("APP_INITIAL_STATE_VACANCY_MISSING");
  }

  const resumes =
    status.resumes && typeof status.resumes === "object" ? status.resumes : {};
  const hiddenNumericIds = new Set(
    Array.isArray(status.hiddenResumeIds)
      ? status.hiddenResumeIds.map((value) => String(value))
      : []
  );
  const usedNumericIds = new Set(
    Array.isArray(status.usedResumeIds)
      ? status.usedResumeIds.map((value) => String(value))
      : []
  );
  const unusedNumericIds = new Set(
    Array.isArray(status.unusedResumeIds)
      ? status.unusedResumeIds.map((value) => String(value))
      : []
  );
  const unfinishedNumericIds = new Set(
    Array.isArray(status.unfinishedResumeIds)
      ? status.unfinishedResumeIds.map((value) => String(value))
      : []
  );

  const entries = [];
  for (const [numericId, value] of Object.entries(resumes)) {
    if (!value || typeof value !== "object") continue;
    const resumeHash = value.hash;
    if (typeof resumeHash !== "string" || !RESUME_ID.test(resumeHash)) continue;
    if (unfinishedNumericIds.has(String(numericId)) || value.isIncomplete === true) continue;
    entries.push({
      numeric_id: String(numericId),
      raw_id: resumeHash,
      material: value,
    });
  }

  const completeByNumeric = new Map(entries.map((entry) => [entry.numeric_id, entry.raw_id]));
  const rawFromNumericSet = (source) =>
    [...source]
      .map((numericId) => completeByNumeric.get(String(numericId)))
      .filter((value) => typeof value === "string");

  const countryVisibility =
    status.by_country_applicant_visibility &&
    typeof status.by_country_applicant_visibility === "object"
      ? status.by_country_applicant_visibility
      : {};
  const shortVacancy =
    status.shortVacancy && typeof status.shortVacancy === "object"
      ? status.shortVacancy
      : {};
  const vacancyTitleCandidates = ["name", "title", "@name", "@title"]
    .map((key) => shortVacancy[key])
    .filter((value) => typeof value === "string" && value.trim())
    .map((value) => value.trim());
  const vacancyTitles = [...new Set(vacancyTitleCandidates)];
  const vacancyTitle = vacancyTitles.length === 1 ? vacancyTitles[0] : null;

  return {
    already_applied:
      typeof status.alreadyApplied === "boolean" ? status.alreadyApplied : null,
    response_impossible:
      typeof status.responseImpossible === "boolean" ? status.responseImpossible : null,
    response_allowed:
      typeof countryVisibility.responseAllowed === "boolean"
        ? countryVisibility.responseAllowed
        : null,
    response_letter_required:
      typeof shortVacancy["@responseLetterRequired"] === "boolean"
        ? shortVacancy["@responseLetterRequired"]
        : null,
    has_tests:
      shortVacancy.userTestPresent === true ||
      Boolean(
        state &&
          state.vacancyView &&
          state.vacancyView.test &&
          state.vacancyView.test.hasTests === true
      ),
    vacancy_title: vacancyTitle,
    complete_resume_ids: [...new Set(entries.map((entry) => entry.raw_id))],
    hidden_complete_resume_ids: [...new Set(rawFromNumericSet(hiddenNumericIds))],
    used_complete_resume_ids: [...new Set(rawFromNumericSet(usedNumericIds))],
    unused_complete_resume_ids: [...new Set(rawFromNumericSet(unusedNumericIds))],
    unfinished_resume_count: unfinishedNumericIds.size,
    resume_inconsistency_count:
      status.resumeInconsistencies && typeof status.resumeInconsistencies === "object"
        ? Object.keys(status.resumeInconsistencies).length
        : null,
    // Internal-only raw keys: never expose through publicServerState/results.
    // HH may include inconsistencies for other resumes in the same account.
    // The selected resume remains blocked unless every non-target key is
    // proven to identify a distinct resume in THIS same HH server snapshot.
    resume_inconsistency_keys:
      status.resumeInconsistencies &&
      typeof status.resumeInconsistencies === "object" &&
      !Array.isArray(status.resumeInconsistencies)
        ? Object.keys(status.resumeInconsistencies)
        : null,
    server_resume_numeric_keys: Object.keys(resumes),
    inconsistency_shape: safeResumeInconsistencyShape(status.resumeInconsistencies, resumes),
    entries,
  };
}

function publicServerState(state) {
  return {
    already_applied: state.already_applied,
    response_impossible: state.response_impossible,
    response_allowed: state.response_allowed,
    response_letter_required: state.response_letter_required,
    vacancy_title: state.vacancy_title,
    complete_resume_ids: state.complete_resume_ids,
    hidden_complete_resume_ids: state.hidden_complete_resume_ids,
    used_complete_resume_ids: state.used_complete_resume_ids,
    unused_complete_resume_ids: state.unused_complete_resume_ids,
    unfinished_resume_count: state.unfinished_resume_count,
    resume_inconsistency_count: state.resume_inconsistency_count,
  };
}

async function serverStateIdentity(state) {
  const canonical = {
    already_applied: state.already_applied,
    response_impossible: state.response_impossible,
    response_allowed: state.response_allowed,
    response_letter_required: state.response_letter_required,
    complete_resume_ids: [...state.complete_resume_ids].sort(),
    hidden_complete_resume_ids: [...state.hidden_complete_resume_ids].sort(),
    used_complete_resume_ids: [...state.used_complete_resume_ids].sort(),
    unused_complete_resume_ids: [...state.unused_complete_resume_ids].sort(),
    resume_inconsistency_count: state.resume_inconsistency_count,
  };
  return sha256Ref(JSON.stringify(canonical));
}

function requireTargetOnlyResumeConsistency(state, targetNumericId, zeroWitness = false) {
  // Explicitly fail CLOSED when HH does not supply a verifiable per-resume
  // map. A global count alone is NOT a target-resume error and must never
  // silently bypass missing or malformed HH evidence.
  const count = state.resume_inconsistency_count;
  const keys = state.resume_inconsistency_keys;
  const known = state.server_resume_numeric_keys;
  if (count === 0 && Array.isArray(keys) && keys.length === 0) return;
  // The vacancy popup's HH SSR omits resumeInconsistencies entirely.
  // This is NOT equivalent to zero. Only a freshly authenticated HH
  // response-page proof for this exact vacancy and raw resume may
  // close this one narrow evidence gap, as supplied by our own worker.
  if (count === null && state.inconsistency_shape?.map_kind === "NULL" &&
      keys === null && zeroWitness === true &&
      Array.isArray(known) && known.includes(targetNumericId) &&
      /^[0-9]{1,20}$/.test(targetNumericId)) return;
  if (count === null || !Number.isInteger(count) || count < 0 ||
      !Array.isArray(keys) || !Array.isArray(known) ||
      keys.length !== count || !known.includes(targetNumericId) ||
      !/^[0-9]{1,20}$/.test(targetNumericId)) {
    throw new Error("APP_RESUME_INCONSISTENCIES_MAPPING_UNPROVEN");
  }
  if (keys.some((key) =>
    typeof key !== "string" || !/^[0-9]{1,20}$/.test(key) ||
    !known.includes(key))) {
    throw new Error("APP_RESUME_INCONSISTENCIES_MAPPING_UNPROVEN");
  }
  if (keys.includes(targetNumericId)) {
    throw new Error("APP_TARGET_RESUME_INCONSISTENCIES_PRESENT");
  }
  // Every remaining key belongs to an identifiable OTHER resume. Its
  // unrelated error must not invalidate an exact, otherwise eligible target.
}

async function requireExactTarget(state, targetFingerprint, zeroWitness = false) {
  requireAcceptedTargetFingerprint(targetFingerprint);
  if (state.already_applied !== false) {
    throw new Error(
      state.already_applied === true ? "APP_ALREADY_APPLIED" : "APP_ALREADY_APPLIED_UNPROVEN"
    );
  }
  if (state.response_allowed !== true) throw new Error("APP_RESPONSE_NOT_ALLOWED");
  if (state.response_impossible !== false) throw new Error("APP_RESPONSE_IMPOSSIBLE");
  const matches = [];
  for (const entry of state.entries) {
    if ((await sha256Ref(entry.raw_id)) === targetFingerprint) matches.push(entry);
  }
  if (matches.length !== 1) throw new Error("APP_TARGET_MATCH_COUNT_INVALID");
  const target = matches[0];
  requireTargetOnlyResumeConsistency(state, target.numeric_id, zeroWitness);
  if (state.hidden_complete_resume_ids.includes(target.raw_id)) {
    throw new Error("APP_TARGET_HIDDEN");
  }
  if (state.used_complete_resume_ids.includes(target.raw_id)) {
    throw new Error("APP_TARGET_ALREADY_USED");
  }
  return target;
}

function escapeAttribute(value) {
  return CSS.escape(String(value));
}

function resumeDriverUsable(node) {
  if (node instanceof HTMLInputElement) {
    if (node.disabled || !["radio", "checkbox"].includes(node.type)) return false;
    if (visible(node)) return true;
    const parentLabel = node.closest("label");
    if (parentLabel && visible(parentLabel)) return true;
    if (node.id) {
      const label = document.querySelector('label[for="' + CSS.escape(node.id) + '"]');
      if (label && visible(label)) return true;
    }
    return false;
  }
  if (node instanceof HTMLOptionElement) {
    const select = node.closest("select");
    return !node.disabled && select instanceof HTMLSelectElement && visible(select);
  }
  return visible(node) &&
    (node.getAttribute("role") === "radio" || node.hasAttribute("data-resume-id"));
}

function exactResumeDrivers(target) {
  const values = [target.numeric_id, target.raw_id];
  const drivers = new Set();

  for (const value of values) {
    const escaped = escapeAttribute(value);
    for (const node of document.querySelectorAll(
      'input[type="radio"][value="' + escaped + '"], ' +
        'input[type="checkbox"][value="' + escaped + '"], ' +
        'option[value="' + escaped + '"], ' +
        '[role="radio"][data-resume-id="' + escaped + '"], ' +
        '[data-resume-id="' + escaped + '"]'
    )) {
      if (resumeDriverUsable(node)) drivers.add(node);
    }
  }

  const typed = [...drivers].filter(
    (node) => node instanceof HTMLInputElement || node instanceof HTMLOptionElement
  );
  return typed.length ? typed : [...drivers];
}

function possibleResumeChooser() {
  const candidates = Array.from(
    document.querySelectorAll('button, [role="button"]')
  ).filter((node) => {
    if (!visible(node)) return false;
    const identity = contextText(node);
    const resumeSignal = identity.includes("resume") || identity.includes("резюм");
    // Inspection may expand only a chooser, NEVER a submit/apply control.
    const actionSignal = ["choose", "select", "change", "выбр", "смен"]
      .some((token) => identity.includes(token));
    if (["отклик", "отправ", "apply", "submit"].some((x) => identity.includes(x))) {
      return false;
    }
    if (node instanceof HTMLButtonElement && node.type === "submit") return false;
    return resumeSignal && actionSignal;
  });
  if (candidates.length > 1) throw new Error("APP_RESUME_CHOOSER_AMBIGUOUS");
  return candidates[0] || null;
}

function sameResumeIds(left, right) {
  const a = [...left].sort();
  const b = [...right].sort();
  return a.length === b.length && a.every((value, index) => value === b[index]);
}

async function bindExactResumeControl(state, target, targetFingerprint) {
  let drivers = exactResumeDrivers(target);
  if (drivers.length === 1) {
    selectExactResumeDriver(drivers[0]);
    return "DIRECT_EXACT_CONTROL";
  }
  if (drivers.length > 1) throw new Error("APP_TARGET_CONTROL_AMBIGUOUS");

  const beforeDom = outboundResumeIds(state);
  const beforeStateful = await statefulBridgeRequest("observe", targetFingerprint);
  const chooser = possibleResumeChooser();
  if (chooser) {
    chooser.click();
    for (let attempt = 0; attempt < 20; attempt += 1) {
      await sleep(100);
      drivers = exactResumeDrivers(target);
      if (drivers.length > 1) throw new Error("APP_TARGET_CONTROL_AMBIGUOUS");
      if (drivers.length === 1) {
        const afterDom = outboundResumeIds(state);
        const afterStateful = await statefulBridgeRequest("observe", targetFingerprint);
        if (
          !sameResumeIds(beforeDom, afterDom) ||
          beforeStateful.selected_state_ref !== afterStateful.selected_state_ref ||
          beforeStateful.selected_count !== afterStateful.selected_count ||
          beforeStateful.selected_target !== afterStateful.selected_target
        ) {
          throw new Error("APP_RESUME_CHOOSER_BINDING_DRIFT");
        }
        selectExactResumeDriver(drivers[0]);
        return "DIRECT_EXACT_CONTROL";
      }
      if (attempt >= 2) break;
    }

    const afterDom = outboundResumeIds(state);
    const afterStateful = await statefulBridgeRequest("observe", targetFingerprint);
    if (
      !sameResumeIds(beforeDom, afterDom) ||
      beforeStateful.selected_state_ref !== afterStateful.selected_state_ref ||
      beforeStateful.selected_count !== afterStateful.selected_count ||
      beforeStateful.selected_target !== afterStateful.selected_target
    ) {
      throw new Error("APP_RESUME_CHOOSER_BINDING_DRIFT");
    }
  }

  const stateful = await statefulBridgeRequest("select", targetFingerprint);
  if (
    stateful.target_control_count !== 1 ||
    stateful.target_control_state !== "exact" ||
    stateful.selected_count !== 1 ||
    stateful.selected_target !== true
  ) {
    throw new Error("APP_OUTBOUND_BINDING_NOT_EXACT");
  }
  return STATEFUL_REPRESENTATION;
}

function selectExactResumeDriver(driver) {
  if (driver instanceof HTMLOptionElement) {
    const select = driver.closest("select");
    if (!(select instanceof HTMLSelectElement)) {
      throw new Error("APP_TARGET_CONTROL_INVALID");
    }
    driver.selected = true;
    select.dispatchEvent(new Event("input", { bubbles: true }));
    select.dispatchEvent(new Event("change", { bubbles: true }));
    return;
  }
  if (driver instanceof HTMLInputElement) {
    if (!["radio", "checkbox"].includes(driver.type)) {
      throw new Error("APP_TARGET_CONTROL_INVALID");
    }
    if (!driver.checked) driver.click();
    return;
  }
  if (driver.getAttribute("aria-checked") !== "true") driver.click();
}

function rawResumeIdForFormValue(value, state) {
  if (typeof value !== "string") return null;
  const matches = state.entries.filter(
    (entry) => entry.numeric_id === value || entry.raw_id === value
  );
  return matches.length === 1 ? matches[0].raw_id : null;
}

function outboundResumeIds(state) {
  const found = new Set();

  for (const node of document.querySelectorAll("input, option, [role=radio]")) {
    let selected = false;
    let value = null;
    if (node instanceof HTMLInputElement) {
      if (node.type === "hidden" && !explicitResumeControlIdentity(node)) continue;
      selected = node.type === "hidden" ? Boolean(node.value) : node.checked;
      value = node.value;
    } else if (node instanceof HTMLOptionElement) {
      selected = node.selected;
      value = node.value;
    } else {
      selected = node.getAttribute("aria-checked") === "true";
      value = node.getAttribute("data-resume-id") || node.getAttribute("data-value");
    }
    if (!selected) continue;
    const raw = rawResumeIdForFormValue(value, state);
    if (raw) found.add(raw);
  }

  for (const form of document.forms) {
    let data;
    try {
      data = new FormData(form);
    } catch (_error) {
      continue;
    }
    for (const [name, value] of data.entries()) {
      if (typeof value !== "string") continue;
      const identity = String(name).toLowerCase();
      if (!identity.includes("resume") && !identity.includes("резюм")) continue;
      const raw = rawResumeIdForFormValue(value, state);
      if (raw) found.add(raw);
    }
  }

  return [...found];
}

async function proveExactOutbound(state, target, targetFingerprint) {
  const domOutbound = outboundResumeIds(state);
  if (domOutbound.length > 0) {
    if (domOutbound.length !== 1 || domOutbound[0] !== target.raw_id) {
      throw new Error("APP_OUTBOUND_BINDING_NOT_EXACT");
    }
    return domOutbound;
  }

  const stateful = await statefulBridgeRequest("prove", targetFingerprint);
  if (stateful.selected_count !== 1 || stateful.selected_target !== true) {
    throw new Error("APP_OUTBOUND_BINDING_NOT_EXACT");
  }
  return [target.raw_id];
}

function exactPopupCoverControls(allowDisabledSubmit = false) {
  // Selection changes HH's popup from "Резюме для отклика" into a letter
  // form. Do NOT require the chooser's old title after selection.
  // The selected vacancy can expose these same controls inline without a dialog.
  const letters = Array.from(document.querySelectorAll(
    'textarea[data-qa="vacancy-response-popup-form-letter-input"]'
  )).filter(visible);
  if (letters.length === 0) return []; // Bounded wait / missing-field guard.
  if (letters.length !== 1) {
    throw new Error("ITEM_BLOCKED_REQUIRED_COVER_FIELD_AMBIGUOUS_C" +
      Math.min(letters.length, 99));
  }
  const submits = Array.from(document.querySelectorAll(
    'button[data-qa="vacancy-response-submit-popup"]'
  )).filter(node => {
    if (visible(node)) return true;
    if (!allowDisabledSubmit || node.disabled !== true) return false;
    const style = window.getComputedStyle(node);
    return style.display !== "none" && style.visibility !== "hidden" &&
      Number.parseFloat(style.opacity || "1") !== 0 && node.getClientRects().length > 0;
  });
  if (submits.length !== 1) {
    throw new Error("APP_POPUP_COVER_SUBMIT_CONTROL_UNPROVEN_C" +
      Math.min(submits.length, 99));
  }
  const dialogs = Array.from(document.querySelectorAll(
    '[role="dialog"], [aria-modal="true"]'
  )).filter(visible);
  // In the modal layout the field and submit button share visible dialog owner.
  // Nested wrappers may share the same two physical controls, but another
  // independent modal means the active application surface is ambiguous.
  const owners = dialogs.filter(dialog =>
    dialog.contains(letters[0]) && dialog.contains(submits[0]));
  // Every visible dialog must share both SAME physical controls. A nested
  // unrelated prompt (even inside a parent dialog) remains a hard blocker.
  if (dialogs.length && (owners.length === 0 || owners.length !== dialogs.length)) {
    throw new Error("APP_POPUP_COVER_DIALOG_UNPROVEN_D" +
      Math.min(dialogs.length, 99) + "_O" + Math.min(owners.length, 99));
  }
  if (!dialogs.length) {
    const titles = Array.from(document.querySelectorAll('[data-qa="resume-title"]')).filter(visible);
    const details = Array.from(document.querySelectorAll('[data-qa="resume-detail"]')).filter(visible);
    const owner = commonCoverOwner(letters[0], submits[0]);
    if (titles.length !== 1 || details.length !== 1 || !owner) {
      throw new Error("APP_POPUP_COVER_INLINE_OWNER_UNPROVEN");
    }
  }
  return letters;
}

function commonCoverOwner(first, second) {
  if (first === second || !first.isConnected || !second.isConnected) return null;
  if (first.form && second.form && first.form !== second.form) return null;
  if (first.form && first.form === second.form) {
    const form = first.form;
    const members = form instanceof HTMLFormElement && form.isConnected ? Array.from(form.elements) : [];
    return members.includes(first) && members.includes(second) ? form : null;
  }
  const ancestors = new Set();
  let node = first;
  for (let depth = 0; node && depth <= 8; depth++, node = node.parentElement) ancestors.add(node);
  node = second;
  for (let depth = 0; node && depth <= 8; depth++, node = node.parentElement) {
    if (ancestors.has(node) && node !== document.body && node !== document.documentElement) return node;
  }
  return null;
}

function inlineCoverOpener() {
  const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]')).filter(visible);
  const coverOpenerLabels = new Set([
    "Добавить сопроводительное",
    "Добавить сопроводительное письмо",
    "Написать сопроводительное",
    "Написать сопроводительное письмо",
    "Сопроводительное письмо",
  ]);
  const isCoverOpener = node => {
    if (node.tagName !== "BUTTON" || node.type !== "button" || !visible(node) || !node.isConnected || node.disabled === true) {
      return false;
    }
    if (typeof node.getAttribute === "function" && node.getAttribute("data-qa") === "vacancy-response-letter-toggle") {
      return true;
    }
    const label = (node.innerText || node.textContent || "").replace(/^\+\s*/, "").replace(/\s+/g, " ").trim();
    return coverOpenerLabels.has(label);
  };
  if (dialogs.length) {
    if (!dialogs.every(dialog => typeof dialog.querySelectorAll === "function")) {
      return null; // Legacy modal mock or non-queryable container.
    }
    const candidates = [...new Set(dialogs.flatMap(dialog =>
      Array.from(dialog.querySelectorAll("button[type='button']")).filter(isCoverOpener)))];
    if (candidates.length === 0) return null; // No click; preserve bounded remount wait.
    const submits = Array.from(document.querySelectorAll('button[data-qa="vacancy-response-submit-popup"]')).filter(node => {
      if (visible(node)) return true;
      if (node.disabled !== true) return false;
      const style = window.getComputedStyle(node);
      return style.display !== "none" && style.visibility !== "hidden" && Number.parseFloat(style.opacity || "1") !== 0 && node.getClientRects().length > 0;
    });
    if (candidates.length !== 1 || submits.length !== 1) {
      throw new Error("ITEM_BLOCKED_REQUIRED_COVER_OPENER_UNPROVEN");
    }
    const owners = dialogs.filter(dialog =>
      dialog.contains(candidates[0]) && dialog.contains(submits[0]));
    if (owners.length === 0 || owners.length !== dialogs.length) {
      throw new Error("ITEM_BLOCKED_REQUIRED_COVER_OPENER_UNPROVEN");
    }
    return candidates[0];
  }
  const submits = Array.from(document.querySelectorAll('button[data-qa="vacancy-response-submit-popup"]')).filter(node => {
    if (visible(node)) return true;
    if (node.disabled !== true) return false;
    const style = window.getComputedStyle(node);
    return style.display !== "none" && style.visibility !== "hidden" && Number.parseFloat(style.opacity || "1") !== 0 && node.getClientRects().length > 0;
  });
  const titles = Array.from(document.querySelectorAll('[data-qa="resume-title"]')).filter(visible);
  const details = Array.from(document.querySelectorAll('[data-qa="resume-detail"]')).filter(visible);
  const candidates = Array.from(document.querySelectorAll("button[type='button']")).filter(isCoverOpener);
  if (candidates.length === 0) return null; // No click; preserve bounded remount wait.
  if (candidates.length !== 1 || submits.length !== 1 || titles.length !== 1 || details.length !== 1 || !commonCoverOwner(candidates[0], submits[0])) {
    throw new Error("ITEM_BLOCKED_REQUIRED_COVER_OPENER_UNPROVEN");
  }
  return candidates[0];
}

function exactCoverControls(allowDisabledPopupSubmit = false) {
  if (/^\/vacancy\/[0-9]+$/.test(window.location.pathname)) {
    return exactPopupCoverControls(allowDisabledPopupSubmit);
  }
  const explicit = Array.from(
    document.querySelectorAll(
      'textarea[data-qa*="letter"], textarea[name*="letter"], ' +
        'textarea[data-qa*="cover"], textarea[name*="cover"], ' +
        'textarea[data-qa*="message"], textarea[name*="message"], ' +
        'input[type="text"][data-qa*="letter"], input[type="text"][name*="letter"], ' +
        'input[type="text"][data-qa*="cover"], input[type="text"][name*="cover"]'
    )
  ).filter(visible);
  if (explicit.length) return [...new Set(explicit)];

  return Array.from(document.querySelectorAll('textarea, input[type="text"]')).filter(
    (node) => {
      if (!visible(node)) return false;
      const identity = contextText(node);
      return ["letter", "cover", "message", "сопровод"].some((token) =>
        identity.includes(token)
      );
    }
  );
}

function setNativeTextValue(control, value) {
  const prototype =
    control instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : HTMLInputElement.prototype;
  const descriptor = Object.getOwnPropertyDescriptor(prototype, "value");
  if (!descriptor || typeof descriptor.set !== "function") {
    throw new Error("APP_COVER_NATIVE_SETTER_MISSING");
  }
  descriptor.set.call(control, value);
  control.dispatchEvent(new InputEvent("input", {
    bubbles: true,
    inputType: "insertText",
    data: value,
  }));
  control.dispatchEvent(new Event("change", { bubbles: true }));
}

async function bindCover(state, coverText, coverRequired) {
  if (typeof coverRequired !== "boolean") {
    throw new Error("APP_COVER_REQUIRED_INVALID");
  }
  const acceptedRequired =
    coverRequired ||
    (typeof coverText === "string" && Boolean(coverText.trim()));
  if (coverText === null || coverText === undefined) {
    if (acceptedRequired) {
      throw new Error("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE");
    }
    if (state.response_letter_required === true) {
      throw new Error("APP_COVER_REQUIRED_UNBOUND");
    }
    return { state: "N/A", sha256: null, cover_required: false };
  }
  if (typeof coverText !== "string" || !coverText.trim() || coverText.length > 10000) {
    throw new Error("APP_COVER_PAYLOAD_INVALID");
  }
  // HH disables submit until the letter is populated. This exception only
  // locates the field before typing; BOUND_EXACT and dispatch remain enabled-only.
  let controls = exactCoverControls(true);
  const isVacancyPopup = /^\/vacancy\/[0-9]+$/.test(window.location.pathname);
  const deadline = Date.now() + 2500;
  if (controls.length === 0 && acceptedRequired && isVacancyPopup) {
    const opener = inlineCoverOpener();
    if (opener) opener.click();
    for (let attempt = 0; attempt < 25 && controls.length === 0 && Date.now() < deadline; attempt++) {
      await sleep(Math.min(100, Math.max(1, deadline - Date.now())));
      controls = exactCoverControls(true);
    }
  }
  if (controls.length === 0 && acceptedRequired && !isVacancyPopup) {
    // Only the response-page route may use its known cover toggle.
    // This reveals only a letter input; no submit control is touched.
    const toggles = Array.from(
      document.querySelectorAll('[data-qa="vacancy-response-letter-toggle"]')
    ).filter(visible);
    if (toggles.length !== 1 || toggles[0].disabled) {
      throw new Error("ITEM_BLOCKED_REQUIRED_COVER_TOGGLE_UNPROVEN");
    }
    toggles[0].click();
    await sleep(500);
    controls = exactCoverControls();
  }
  if (controls.length !== 1) {
    throw new Error(
      acceptedRequired
        ? (controls.length === 0
            ? "ITEM_BLOCKED_REQUIRED_COVER_FIELD_NOT_FOUND"
            : "ITEM_BLOCKED_REQUIRED_COVER_FIELD_AMBIGUOUS")
        : "APP_COVER_CONTROL_AMBIGUOUS"
    );
  }
  const control = controls[0];
  setNativeTextValue(control, coverText);
  await sleep(50);
  const observed = exactCoverControls();
  if (observed.length !== 1 || observed[0].value !== coverText) {
    throw new Error(
      acceptedRequired
        ? "ITEM_BLOCKED_REQUIRED_COVER_VALUE_NOT_STABLE"
        : "APP_COVER_BINDING_UNPROVEN"
    );
  }
  return {
    state: "BOUND_EXACT",
    sha256: await sha256Ref(coverText),
    cover_required: acceptedRequired,
  };
}

async function proveCover(coverText, coverRequired) {
  if (typeof coverRequired !== "boolean") {
    throw new Error("APP_COVER_REQUIRED_INVALID");
  }
  const acceptedRequired =
    coverRequired ||
    (typeof coverText === "string" && Boolean(coverText.trim()));
  if (coverText === null || coverText === undefined) {
    if (acceptedRequired) {
      throw new Error("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE");
    }
    return { state: "N/A", sha256: null, cover_required: false };
  }
  const controls = exactCoverControls();
  if (controls.length !== 1 || controls[0].value !== coverText) {
    throw new Error(
      acceptedRequired
        ? (controls.length !== 1
            ? "ITEM_BLOCKED_REQUIRED_COVER_REPROOF_CONTROL_MISSING"
            : "ITEM_BLOCKED_REQUIRED_COVER_REPROOF_VALUE_DRIFT")
        : "APP_COVER_BINDING_UNPROVEN"
    );
  }
  return {
    state: "BOUND_EXACT",
    sha256: await sha256Ref(coverText),
    cover_required: acceptedRequired,
  };
}

function exactSubmitControls() {
  const exactQa = new Set([
    "vacancy-response-submit-popup",
    "vacancy-response-submit",
    "vacancy-response-submit-button",
  ]);
  const exact = Array.from(
    document.querySelectorAll('button[data-qa], input[type="submit"][data-qa]')
  ).filter(
    (node) => visible(node) && exactQa.has(node.getAttribute("data-qa") || "")
  );
  if (exact.length) return [...new Set(exact)];

  return Array.from(document.querySelectorAll('button, input[type="submit"]')).filter(
    (node) => {
      if (!visible(node)) return false;
      const identity = contextText(node);
      return ["submit", "response", "apply", "отклик", "отправ"].some((token) =>
        identity.includes(token)
      );
    }
  );
}

function sourceRevisionId(material) {
  if (!material || typeof material !== "object") return null;
  const candidates = [
    material.updatedAt,
    material.updated_at,
    material.updateTime,
    material.modifiedAt,
    material.revision,
    material.revisionId,
  ];
  for (const value of candidates) {
    if (
      (typeof value === "string" && value.trim() && value.length <= 200) ||
      (Number.isInteger(value) && value >= 0)
    ) {
      return String(value);
    }
  }
  return null;
}

function requireVacancyPageRoute(expectedVacancyId) {
  const current = new URL(window.location.href);
  if (current.origin !== "https://hh.ru" ||
      current.pathname !== "/vacancy/" + expectedVacancyId ||
      current.search || current.hash ||
      !VACANCY_ID.test(expectedVacancyId)) {
    throw new Error("APP_POPUP_VACANCY_ROUTE_INVALID");
  }
  const body = (document.body?.innerText || "").toLowerCase();
  if (/captcha|подтвердите, что вы не робот|слишком много запросов/.test(body)) {
    throw new Error("APP_FORM_CHALLENGE");
  }
  const archived = Array.from(document.querySelectorAll('[data-qa="vacancy-title-archived-text"]')).filter(visible);
  if (archived.length === 1) throw new Error("APP_POPUP_VACANCY_ARCHIVED");
  if (archived.length > 1) throw new Error("APP_POPUP_ARCHIVE_MARKER_AMBIGUOUS");
}

function rawVisibleResumePopups() {
  return Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'))
    .filter(visible)
    .filter((node) => (node.textContent || "").includes("Резюме для отклика") ||
      boundedResumeCards(node).length > 0);
}

// Support the observed legacy cell-label and current listbox/option Magritte
// layouts only. The option label is the click target; its inner DIV is metadata.
function boundedResumeCards(scope) {
  const legacy = scope.querySelectorAll ? Array.from(scope.querySelectorAll('label[data-qa="cell"]')).filter(visible) : [];
  const listSelector = 'div[data-qa="magritte-select-option-list"][role="listbox"]';
  const lists = scope.querySelectorAll ? Array.from(scope.querySelectorAll(listSelector)) : [];
  if (lists.length > 1) return [];
  let entries = legacy.map(cell => ({cell, outer: cell}));
  if (lists.length === 1) {
    if (legacy.length) return [];
    const options = Array.from(lists[0].children).filter(node =>
      node.tagName === "LABEL" && node.getAttribute("role") === "option");
    if (options.length !== lists[0].children.length || !options.length || options.length > 20) return [];
    entries = options.map(outer => {
      const cells = Array.from(outer.querySelectorAll('div[data-qa="cell"]'));
      return cells.length === 1 ? {cell: cells[0], outer} : null;
    });
    if (entries.some(entry => !entry)) return [];
  }
  if (!entries.length || entries.length > 20) return [];
  const seen = new Set();
  const cards = entries.map(entry => {
    if (!entry || !entry.cell?.querySelectorAll) return null;
    const {cell, outer} = entry;
    const containers = Array.from(cell.querySelectorAll('[data-qa="radio-container"]'));
    const titles = Array.from(cell.querySelectorAll('[data-qa="resume-title"]'));
    const icons = containers.length === 1 ? Array.from(containers[0].querySelectorAll('[data-qa="radio"]')) : [];
    const inputs = containers.length === 1 ? Array.from(containers[0].children)
      .filter(node => node instanceof HTMLInputElement) : [];
    if (!outer || seen.has(outer) || containers.length !== 1 || inputs.length !== 1 ||
        titles.length !== 1 || icons.length !== 1 ||
        (lists.length && (outer.tagName !== "LABEL" || outer.getAttribute("role") !== "option"))) return null;
    if (lists.length && (outer.control !== inputs[0] ||
        !["radio", "checkbox"].includes(inputs[0].type) || inputs[0].disabled)) return null;
    seen.add(outer);
    return {cell, outer, input: inputs[0], title: titles[0]};
  });
  return cards.every(Boolean) ? cards.filter(card => visible(card.cell) && visible(card.outer)) : [];
}

function visibleResumePopup() {
  const matching = rawVisibleResumePopups();
  const meaningful = 'label[data-qa="cell"], ' +
    'textarea[data-qa="vacancy-response-popup-form-letter-input"], ' +
    '[data-qa="vacancy-response-submit-popup"], ' +
    '[data-qa="vacancy-response-submit"], ' +
    '[data-qa="vacancy-response-submit-button"], ' +
    'button[type="submit"], input[type="submit"], [data-qa="resume-detail"], ' +
    'div[data-qa="magritte-select-option-list"][role="listbox"]';
  // A nested aria-modal wrapper may duplicate the SAME physical popup.
  // Elide an ancestor only when every application-relevant control is
  // contained by exactly the same inner dialog, which itself has cards.
  // Separate overlays, or outer-only cover/submit controls, stay ambiguous.
  return matching.filter((outer) => !matching.some((inner) => {
    if (inner === outer || !outer.contains(inner) ||
        (inner.querySelectorAll('label[data-qa="cell"]').length === 0 &&
         boundedResumeCards(inner).length === 0)) {
      return false;
    }
    const outerControls = Array.from(outer.querySelectorAll(meaningful));
    return outerControls.length > 0 &&
      outerControls.every((control) => inner.contains(control));
  }));
}

function popupModalAmbiguityCode(stage = "OBSERVE") {
  // Structural cardinality only: no text, IDs, DOM attributes or values.
  const raw = rawVisibleResumePopups();
  const effective = visibleResumePopup();
  let nestedPairs = 0;
  for (const outer of raw) {
    for (const inner of raw) {
      if (outer !== inner && outer.contains(inner)) nestedPairs++;
    }
  }
  const safeStage = /^(OBSERVE|CHOOSER|INSPECT|PREPARE|COVER|FIELD|PRESUBMIT)$/.test(stage)
    ? stage : "OBSERVE";
  return "APP_POPUP_MODAL_NOT_UNIQUE_" + safeStage +
    "_C" + Math.min(effective.length, 99) +
    "_R" + Math.min(raw.length, 99) + "_N" + Math.min(nestedPairs, 99);
}

function popupDomStructureDiagnostic(dialog) {
  // Bounded structural metadata ONLY: never return texts, titles, URLs, IDs,
  // attributes containing resume identity, or raw HTML.
  const all = Array.from(dialog.querySelectorAll("*")).slice(0, 2000);
  const shown = all.filter(visible);
  const safeToken = (value) => {
    if (typeof value !== "string" || !/^[a-z][a-z0-9_-]{1,55}$/i.test(value)) return null;
    // Exclude dynamic resume-link suffixes, hashes and numeric identifiers.
    if (/^resume-card-link-/i.test(value) ||
        /[0-9a-f]{12,}/i.test(value) || /[0-9]{6,}/.test(value)) return null;
    return value;
  };
  const frequency = (values, maxItems) => Object.fromEntries(
    [...new Set(values.filter(Boolean))]
      .slice(0, maxItems)
      .map(token => [token, values.filter(value => value === token).length])
  );
  const tags = shown.map(node => safeToken(node.tagName));
  const roles = shown.map(node => safeToken(node.getAttribute("role")));
  const qas = shown.map(node => safeToken(node.getAttribute("data-qa")));
  const structural = shown.filter(node =>
    node.tagName === "BUTTON" || node.tagName === "LABEL" ||
    node.tagName === "INPUT" || node.hasAttribute("role") ||
    node.hasAttribute("tabindex") || node.hasAttribute("data-qa")
  ).slice(0, 24).map(node => ({
    tag: safeToken(node.tagName),
    qa: safeToken(node.getAttribute("data-qa")),
    role: safeToken(node.getAttribute("role")),
    tabindex: node.hasAttribute("tabindex") ? "PRESENT" : "NONE",
    aria_checked: node.getAttribute("aria-checked") === "true" ? "TRUE" :
      node.getAttribute("aria-checked") === "false" ? "FALSE" : "NONE",
    class_tokens: Array.from(node.classList || [])
      .map(safeToken).filter(Boolean).slice(0, 3),
    children: Math.min(node.children.length, 100),
    parent_tag: safeToken(node.parentElement?.tagName) || "UNKNOWN",
    parent_qa: safeToken(node.parentElement?.getAttribute("data-qa")),
    ancestor_tags: (() => {
      const tags = []; let parent = node.parentElement;
      while (parent && tags.length < 6 && parent !== dialog) {
        const tag = safeToken(parent.tagName);
        if (tag) tags.push(tag);
        parent = parent.parentElement;
      }
      return tags;
    })(),
    direct_child_tags: Array.from(node.children).slice(0, 8)
      .map(child => safeToken(child.tagName)).filter(Boolean),
  }));
  return {
    schema_version: 1,
    dialog_node_count: all.length,
    dialog_visible_node_count: shown.length,
    tag_counts: frequency(tags, 14),
    role_counts: frequency(roles, 14),
    qa_counts: frequency(qas, 28),
    structural_samples: structural,
    card_probe: Array.from(dialog.querySelectorAll('label[data-qa="cell"]'))
      .slice(0, 20).map(cell => {
        const container = cell.querySelector('[data-qa="radio-container"]');
        const wrapper = cell.parentElement?.closest("label");
        const title = cell.querySelector('[data-qa="resume-title"]');
        return {
          visible: visible(cell) ? 1 : 0,
          container_count: cell.querySelectorAll('[data-qa="radio-container"]').length,
          input_count: container ? Array.from(container.children).filter(n => n instanceof HTMLInputElement).length : 0,
          outer_input_count: wrapper ? Array.from(wrapper.children).filter(n => n instanceof HTMLInputElement).length : 0,
          title_count: cell.querySelectorAll('[data-qa="resume-title"]').length,
          icon_count: cell.querySelectorAll('[data-qa="radio"]').length,
          label_length: Math.min((title?.textContent || "").trim().length, 160),
        };
      }),
  };
}

function visibleVacancyResumeDetailControls() {
  return Array.from(document.querySelectorAll('[data-qa="resume-detail"]'))
    .filter((node) => visible(node) && !node.closest('header, footer') &&
      !(node instanceof HTMLButtonElement && node.type === "submit"));
}

async function awaitExactVacancyResumePopup(expectedVacancyId) {
  // HH may render the second-stage chooser later than the initial 700 ms.
  // A timeout or multiple candidates is NOT permission to pick one.
  let count = 0;
  for (let attempt = 0; attempt < 9; attempt++) {
    requireVacancyPageRoute(expectedVacancyId);
    const modals = visibleResumePopup();
    if (modals.length === 1) return;
    if (modals.length > 1) {
      // Let a transient duplicate React overlay unmount on its own.
      // Never click a chooser while two independent modals exist.
      if (attempt === 8) throw new Error(popupModalAmbiguityCode("CHOOSER"));
      await sleep(250);
      continue;
    }
    const controls = visibleVacancyResumeDetailControls();
    count = controls.length;
    if (count === 1) {
      controls[0].click(); // Exact non-submit resume chooser ONLY.
      for (let settle = 0; settle < 9; settle++) {
        await sleep(250);
        requireVacancyPageRoute(expectedVacancyId);
        const opened = visibleResumePopup();
        if (opened.length === 1) return;
      }
      if (visibleResumePopup().length > 1) {
        throw new Error(popupModalAmbiguityCode("CHOOSER"));
      }
      // Reuse the bounded, identity-free structural diagnostic on failure only.
      const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]')).filter(visible);
      const error = new Error("APP_POPUP_MODAL_NOT_READY");
      if (dialogs.length === 1) error.diagnostic = popupDomStructureDiagnostic(dialogs[0]);
      throw error;
    }
    if (attempt < 8) await sleep(250);
  }
  // Anonymous cardinality only, no text, selectors, ids or field contents.
  throw new Error("APP_POPUP_CHOOSER_NOT_UNIQUE_C" + Math.min(count, 99));
}

// The same proof is required at every stage. React may detach a popup
// after the chooser initially appeared. Wait only: never click a modal
// or choose among independent dialogs.
async function awaitStableVacancyResumePopup(expectedVacancyId, stage) {
  let previous = null;
  let lastCount = 0;
  for (let attempt = 0; attempt < 11; attempt++) {
    requireVacancyPageRoute(expectedVacancyId);
    const matches = visibleResumePopup();
    lastCount = matches.length;
    if (matches.length === 1) {
      if (matches[0] === previous && matches[0].isConnected !== false) {
        return matches[0];
      }
      previous = matches[0];
    } else {
      previous = null;
    }
    if (attempt < 10) await sleep(200);
  }
  if (lastCount !== 1) throw new Error(popupModalAmbiguityCode(stage));
  throw new Error("APP_POPUP_MODAL_UNSTABLE_" + stage);
}

async function inspectVacancyPopupReadOnly(expectedVacancyId) {
  requireVacancyPageRoute(expectedVacancyId);
  const openers = Array.from(document.querySelectorAll('a, button, [role="button"]'))
    .filter((node) => {
      if (!visible(node) || node.disabled || node.type === "submit") return false;
      const text = (node.textContent || "").replace(/\s+/g, " ").trim();
      const qa = node.getAttribute("data-qa") || "";
      if (text !== "Откликнуться" && qa !== "vacancy-response-link") return false;
      // HH also renders one CTA per *recommended* vacancy on the same page.
      // Those controls must not be mistaken for the current vacancy's CTA.
      if (qa.startsWith("vacancy-serp__") ||
          node.closest('[data-qa="vacancy-serp__vacancy"], [data-qa*="recommendation"]')) {
        return false;
      }
      const href = node.getAttribute("href");
      if (href) {
        const target = new URL(href, window.location.href);
        if (target.origin !== "https://hh.ru") return false;
        if (target.pathname === "/applicant/vacancy_response" &&
            target.searchParams.get("vacancyId") !== expectedVacancyId) return false;
        if (/^\/vacancy\/[0-9]+/.test(target.pathname) &&
            target.pathname !== "/vacancy/" + expectedVacancyId) return false;
      }
      return true;
    });
  if (visibleResumePopup().length === 0) {
    // Multiple top/bottom CTAs for the SAME vacancy are normal, unlike a
    // recommendation CTA; prioritize the exact canonical vacancy opener.
    const canonical = openers.filter((node) =>
      node.getAttribute("data-qa") === "vacancy-response-link");
    const opener = canonical[0] || openers[0];
    if (!opener) {
      // Observe the failure before changing any selector. Text presence is
      // diagnostic only: recommendations can contain unrelated notices.
      const main = Array.from(document.querySelectorAll('[data-qa="vacancy-response-link"]'));
      const body = document.body?.innerText || "";
      return {
        state: "VACANCY_POPUP_DOM_UNVERIFIED",
        vacancy_id: expectedVacancyId,
        resume_option_count: 0, selected_radio_count: 0,
        observation_scope: "DOM_UNVERIFIED", resume_labels: [],
        dom_diagnostic: {
          ...popupDomStructureDiagnostic(document.body),
          page_probe: {
            main_qa_count: Math.min(main.length, 2000),
            visible_main_qa_count: Math.min(main.filter(visible).length, 2000),
            archived_text_present: body.includes("Вакансия в архиве") ? 1 : 0,
            not_found_text_present: body.includes("Вакансия не найдена") ? 1 : 0,
          },
        },
        exact_resume_id_verified: false, application_submits: 0,
      };
    }
    opener.click(); // Only same-vacancy non-submit response MODAL opener.
    await sleep(700);
  }
  requireVacancyPageRoute(expectedVacancyId);
  await awaitExactVacancyResumePopup(expectedVacancyId);
  requireVacancyPageRoute(expectedVacancyId);
  const dialog = await awaitStableVacancyResumePopup(
    expectedVacancyId, "INSPECT");
  const visibleRadios = (scope) => Array.from(
    scope.querySelectorAll('input[type="radio"], [role="radio"]')
  ).filter((node) => {
    const card = node.closest('label, [role="radio"], [data-qa*="resume"]') ||
      node.parentElement;
    return visible(node) || (card && visible(card));
  });
  // The chooser may be portaled outside [role=dialog]. Never accept the
  // whole document as the chooser: HH can render unrelated radio controls.
  const isSelected = (node) =>
    (node instanceof HTMLInputElement && node.checked) ||
    node.getAttribute("aria-checked") === "true";
  const dialogRadios = visibleRadios(dialog);
  const pageRadios = dialogRadios.length ? [] : visibleRadios(document);
  const isResumeScoped = (node) => {
    if (node.closest('[data-qa^="vacancy-serp__"], [data-qa*="recommendation"], header, footer, [aria-hidden="true"], [inert]')) return false;
    const resumeContainer = node.closest('[data-qa*="resume"], [data-qa*="vacancy-response"]');
    return Boolean(resumeContainer);
  };
  const scoped = pageRadios.filter(isResumeScoped);
  // Verified HH Magritte topology has an outer LABEL/INPUT and a nested
  // LABEL[data-qa=cell] behind DIV wrappers, with another INPUT directly
  // inside its radio-container. Count cards, not both duplicated controls.
  let radios = dialogRadios.length ? dialogRadios : scoped;
  let observationScope = dialogRadios.length ? "POPUP_DIALOG" : "RESUME_SCOPED_PORTAL";
  let verifiedCardLabels = null;
  let identityProbe = null;
  // Magritte has two INPUTs per card. Generic radios may exceed the 20-card
  // ceiling and must not prevent topology-verified one-control-per-card parsing.
  const verifiedCards = boundedResumeCards(dialog);
  if (!verifiedCards.length && (
      dialog.querySelectorAll('label[data-qa="cell"]').length ||
      dialog.querySelectorAll('div[data-qa="magritte-select-option-list"][role="listbox"]').length)) {
    // A malformed known chooser must not be reclassified as generic radios.
    radios = [];
  }
  if (verifiedCards.length) {
    radios = [];
    const seenInputs = new Set();
    const cards = verifiedCards.map(({cell, outer, input, title}) => {
      // Live topology: cell parent is DIV. Its radio-container directly owns
      // the actual INPUT; the visible outer LABEL input is a separate control.
      if (seenInputs.has(input)) return null;
      seenInputs.add(input);
      return {
        input,
        outer: Array.from((outer === cell ? cell.parentElement?.closest("label") : outer)?.children || [])
          .filter(node => node instanceof HTMLInputElement),
        clickable: outer,
        label: (title.textContent || "").replace(/\s+/g, " ").trim().slice(0, 160),
      };
    });
    if (cards.length >= 1 && cards.length <= 20 && cards.every(Boolean) &&
        cards.every((card) => card.label.length > 0)) {
      radios = cards.map((card) => card.input);
      verifiedCardLabels = cards.map((card) => card.label);
      observationScope = "HH_MAGRITTE_RESUME_CARDS";
      const inner = cards.map(card => String(card.input.value || ""));
      const outer = cards.filter(card => card.outer.length === 1)
        .map(card => String(card.outer[0].value || ""));
      // Counts only, not raw values or identities; this cannot prove binding.
      let initial = null;
      try { initial = parseInitialApplicationState(expectedVacancyId); } catch (_) { /* unproved */ }
      identityProbe = {
        initial_state_verified: initial ? 1 : 0,
        initial_complete_count: initial ? Math.min(initial.entries.length, cards.length) : 0,
        inner_hash_count: inner.filter(value => /^[0-9a-f]{40}$/i.test(value)).length,
        outer_hash_count: outer.filter(value => /^[0-9a-f]{40}$/i.test(value)).length,
        inner_numeric_count: inner.filter(value => /^[1-9][0-9]{3,14}$/.test(value)).length,
        outer_numeric_count: outer.filter(value => /^[1-9][0-9]{3,14}$/.test(value)).length,
        state_bridge_observed: 0,
        state_bridge_target_control_count: 0,
        state_bridge_selected_count: 0,
        state_bridge_failure: 0,
      };
      // Observe one accepted initial-state identity solely to diagnose the existing
      // MAIN-world mapping. This is not a family assignment or selection proof.
      if (initial) {
        try {
          let probeFingerprint = null;
          for (const entry of initial.entries) {
            const fingerprint = await sha256Ref(entry.raw_id);
            try { requireAcceptedTargetFingerprint(fingerprint); }
            catch (_) { continue; }
            probeFingerprint = fingerprint;
            break;
          }
          if (!probeFingerprint) throw new Error("APP_TARGET_RESUME_MISSING");
          const observed = await statefulBridgeRequest("observe", probeFingerprint);
          identityProbe.state_bridge_observed = 1;
          identityProbe.state_bridge_target_control_count = observed.target_control_count;
          identityProbe.state_bridge_selected_count = observed.selected_count;
          const cardProbe = observed.card_identity_probe;
          const keys = ["card_count", "props_single_count", "fiber_direct_single_count",
            "fiber_ancestor_single_count", "fiber_unique_depth_max", "actionable_single_count"];
          if (cardProbe && Object.keys(cardProbe).length === keys.length &&
              keys.every(key => Number.isInteger(cardProbe[key]) &&
                cardProbe[key] >= 0 && cardProbe[key] <= 20)) {
            for (const key of keys) identityProbe["bridge_" + key] = cardProbe[key];
          }
        } catch (error) {
          // Bounded codes: 1 other, 2 route, 3 unknown selection, 4 timeout.
          identityProbe.state_bridge_failure = {
            APP_FORM_ROUTE_MISMATCH: 2, APP_OUTBOUND_BINDING_UNPROVEN: 3,
            APP_STATEFUL_COMPONENT_TIMEOUT: 4,
          }[safeCode(error?.message)] || 1;
        }
      }
    }
  }
  if (!radios.length || radios.length > 20) {
    return {
      state: "VACANCY_POPUP_DOM_UNVERIFIED",
      vacancy_id: expectedVacancyId,
      resume_option_count: 0,
      selected_radio_count: 0,
      observation_scope: "DOM_UNVERIFIED",
      resume_labels: [],
      dom_diagnostic: popupDomStructureDiagnostic(dialog),
      exact_resume_id_verified: false,
      application_submits: 0,
    };
  }
  const selected = radios.filter(isSelected);
  if (selected.length !== 1) {
    if (observationScope === "HH_MAGRITTE_RESUME_CARDS") {
      throw new Error("APP_POPUP_MAGRITTE_SELECTION_UNPROVEN_" + selected.length);
    }
    throw new Error("APP_POPUP_SELECTION_NOT_UNIQUE");
  }
  const labels = verifiedCardLabels || radios.map((node) => {
    const card = node.closest('label, [role="radio"], [data-qa*="resume"]') ||
      node.parentElement;
    return (card?.textContent || "").replace(/\s+/g, " ").trim().slice(0, 160);
  });
  return {
    state: "VACANCY_POPUP_CHOOSER_OBSERVED",
    vacancy_id: expectedVacancyId,
    resume_option_count: radios.length,
    selected_radio_count: selected.length,
    observation_scope: observationScope,
    resume_labels: labels,
    identity_probe: identityProbe,
    exact_resume_id_verified: false,
    application_submits: 0,
  };
}

function safePopupCoverTopology() {
  // No cover text, resume IDs, selectors with dynamic IDs, user labels,
  // raw HTML, element values or arbitrary DOM attributes leave this scope.
  const allowedQa = (raw) => {
    if (typeof raw !== "string" ||
        !/^[A-Za-z][A-Za-z0-9_-]{1,55}$/.test(raw) ||
        /[0-9]{6,}|[0-9a-f]{12,}/i.test(raw) ||
        /^resume-card-link-/i.test(raw)) return null;
    return raw;
  };
  // Diagnostics count the exact field without claiming production binding.
  // A missing submit control must remain observable here and block prepare.
  const shown = node => {
    if (node.disabled !== true) return visible(node);
    const style = window.getComputedStyle(node);
    return style.display !== "none" && style.visibility !== "hidden" &&
      Number.parseFloat(style.opacity || "1") !== 0 && node.getClientRects().length > 0;
  };
  const exact = Array.from(document.querySelectorAll(
    'textarea[data-qa="vacancy-response-popup-form-letter-input"]'
  )).filter(shown);
  const toggleNodes = Array.from(document.querySelectorAll(
    '[data-qa="vacancy-response-letter-toggle"]'));
  const candidates = Array.from(document.querySelectorAll(
    'button, [role="button"], a[data-qa], label[data-qa], ' +
    'textarea, input[type="text"], [data-qa*="submit"], [data-qa*="response"], [data-qa*="letter"], ' +
    '[data-qa*="cover"], [data-qa*="message"]'))
    .filter(node => shown(node) &&
      !node.closest('header, footer, [data-qa*="recommendation"], ' +
                    '[data-qa^="vacancy-serp__"]'))
    .slice(0, 400);
  const tags = new Set(["BUTTON", "TEXTAREA", "INPUT", "DIV", "SPAN", "A", "LABEL"]);
  const sample = candidates.map(node => ({
    tag: tags.has(node.tagName) ? node.tagName : "OTHER",
    qa: allowedQa(node.getAttribute("data-qa")),
    in_dialog: Boolean(node.closest('[role="dialog"], [aria-modal="true"]')),
    disabled: node.disabled === true || node.getAttribute("aria-disabled") === "true",
  })).filter(node => node.in_dialog || node.qa !== null)
    .sort((a, b) => {
      const rank = node =>
        (node.qa && /letter|cover|message|response/i.test(node.qa) ? 2 : 0) +
        (node.in_dialog ? 1 : 0);
      return rank(b) - rank(a);
    }).slice(0, 32);
  return {
    schema_version: 1,
    exact_cover_control_count: Math.min(exact.length, 200),
    exact_letter_toggle_total: Math.min(toggleNodes.length, 200),
    exact_letter_toggle_visible: Math.min(toggleNodes.filter(shown).length, 200),
    exact_letter_toggle_enabled: Math.min(toggleNodes.filter(node =>
      shown(node) && !node.disabled && node.getAttribute("aria-disabled") !== "true"
    ).length, 200),
    visible_textarea_count: Math.min(Array.from(document.querySelectorAll(
      "textarea")).filter(shown).length, 200),
    visible_text_input_count: Math.min(Array.from(document.querySelectorAll(
      'input[type="text"]')).filter(shown).length, 200),
    visible_dialog_count: Math.min(Array.from(document.querySelectorAll(
      '[role="dialog"],[aria-modal="true"]')).filter(shown).length, 200),
    controls: sample,
  };
}

async function inspectPopupCoverStructure(message) {
  requireVacancyPageRoute(message.vacancyId);
  requireAcceptedTargetFingerprint(message.targetFingerprint);
  if (typeof message.expectedTitle !== "string" ||
      !message.expectedTitle.trim() || message.expectedTitle.length > 120) {
    throw new Error("APP_COVER_STRUCTURE_SCOPE_INVALID");
  }
  const observation = await inspectVacancyPopupReadOnly(message.vacancyId);
  if (observation.state !== "VACANCY_POPUP_CHOOSER_OBSERVED" ||
      observation.observation_scope !== "HH_MAGRITTE_RESUME_CARDS") {
    throw new Error("APP_COVER_STRUCTURE_CHOOSER_UNPROVEN");
  }
  const server = parseInitialApplicationState(message.vacancyId);
  if (server.already_applied !== false) throw new Error("APP_ALREADY_APPLIED");
  const targets = [];
  for (const entry of server.entries) {
    if ((await sha256Ref(entry.raw_id)) === message.targetFingerprint) {
      targets.push(entry);
    }
  }
  if (targets.length !== 1) throw new Error("APP_COVER_STRUCTURE_TARGET_UNPROVEN");
  const dialog = await awaitStableVacancyResumePopup(
    message.vacancyId, "COVER");
  const cards = boundedResumeCards(dialog);
  const matches = cards.filter(card =>
    (card.title.textContent || "").replace(/\s+/g, " ").trim() === message.expectedTitle);
  if (matches.length !== 1) throw new Error("APP_COVER_STRUCTURE_TITLE_NOT_UNIQUE");
  // Click one exact resume-selection LABEL; never letter or submit controls.
  matches[0].outer.click();
  await sleep(350);
  requireVacancyPageRoute(message.vacancyId);
  const selected = await statefulBridgeRequest("observe", message.targetFingerprint);
  if (selected.selected_count !== 1 || selected.selected_target !== true) {
    throw new Error("APP_COVER_STRUCTURE_SELECTED_RESUME_UNPROVEN");
  }
  return {
    ...observation,
    cover_probe: safePopupCoverTopology(),
    exact_resume_id_verified: false,
    application_submits: 0,
  };
}

async function prepareVacancyPopup(message) {
  requireVacancyPageRoute(message.vacancyId);
  requireAcceptedTargetFingerprint(message.targetFingerprint);
  if (typeof message.expectedTitle !== "string" || !message.expectedTitle.trim() ||
      message.expectedTitle.length > 120 || message.coverRequired !== true ||
      typeof message.coverText !== "string" || !message.coverText.trim() ||
      message.coverText.length > 10000) {
    throw new Error("APP_POPUP_PREPARE_AUTHORITY_INVALID");
  }
  const precheck = parseInitialApplicationState(message.vacancyId);
  if (precheck.already_applied !== false) throw new Error("APP_ALREADY_APPLIED");
  if (precheck.has_tests === true) throw new Error("ITEM_BLOCKED_EMPLOYER_TEST_REQUIRED");
  const inspected = await inspectVacancyPopupReadOnly(message.vacancyId);
  if (inspected.state !== "VACANCY_POPUP_CHOOSER_OBSERVED" ||
      inspected.observation_scope !== "HH_MAGRITTE_RESUME_CARDS") {
    throw new Error("APP_POPUP_PREPARATION_UNPROVEN");
  }
  const initial = precheck;
  const targets = [];
  for (const entry of initial.entries) {
    if (await sha256Ref(entry.raw_id) === message.targetFingerprint) targets.push(entry);
  }
  if (targets.length !== 1) throw new Error("APP_TARGET_RESUME_MISSING");
  const dialog = await awaitStableVacancyResumePopup(
    message.vacancyId, "PREPARE");
  const cards = boundedResumeCards(dialog);
  const matches = cards.filter(card =>
    (card.title.textContent || "").replace(/\s+/g, " ").trim() === message.expectedTitle);
  const mapped = await statefulBridgeRequest("observe", message.targetFingerprint);
  if (mapped.target_control_state === "exact" && mapped.target_control_count === 1) {
    // Select the independently ID-mapped control while the chooser is open.
    // A title click can pick another profile and unmount the target control.
    await statefulBridgeRequest("select", message.targetFingerprint);
  } else {
    if (matches.length !== 1) throw new Error("APP_POPUP_TARGET_TITLE_NOT_UNIQUE");
    // Legacy title locator is allowed only with the independent post-click ID proof.
    matches[0].outer.click();
  }
  await sleep(350);
  requireVacancyPageRoute(message.vacancyId);
  const first = await statefulBridgeRequest("observe", message.targetFingerprint);
  if (first.selected_count !== 1 || first.selected_target !== true) {
    if (first.target_control_state === "exact" && first.target_control_count === 1) {
      await statefulBridgeRequest("select", message.targetFingerprint);
      requireVacancyPageRoute(message.vacancyId);
      const rebound = await statefulBridgeRequest("observe", message.targetFingerprint);
      if (rebound.selected_count !== 1 || rebound.selected_target !== true) {
        throw new Error("APP_OUTBOUND_BINDING_NOT_EXACT");
      }
      Object.assign(first, rebound);
    }
  }
  if (first.selected_count !== 1 || first.selected_target !== true) {
    const count = value => Number.isInteger(value) ? Math.min(Math.max(value, 0), 99) : 99;
    const mapping = ["exact", "missing", "shared", "ambiguous"].includes(first.target_control_state)
      ? first.target_control_state.toUpperCase() : "UNKNOWN";
    throw new Error("APP_OUTBOUND_BINDING_NOT_EXACT_S" + count(first.selected_count) +
      "_T" + (first.selected_target === true ? 1 : 0) +
      "_C" + count(first.target_control_count) + "_M" + mapping);
  }
  const cover = await bindCover(initial, message.coverText, true);
  const coverProof = await proveCover(message.coverText, true);
  const second = await statefulBridgeRequest("observe", message.targetFingerprint);
  requireVacancyPageRoute(message.vacancyId);
  if (second.selected_count !== 1 || second.selected_target !== true ||
      second.selected_state_ref !== first.selected_state_ref ||
      cover.state !== "BOUND_EXACT" || coverProof.state !== "BOUND_EXACT" ||
      cover.sha256 !== coverProof.sha256) {
    throw new Error("APP_POPUP_PREPARATION_UNPROVEN");
  }
  const controls = exactSubmitControls();
  if (controls.length !== 1) throw new Error("APP_SUBMIT_CONTROL_AMBIGUOUS");
  return {action: "vacancy_popup_prepared", state: "POPUP_PREPARED_EXACT",
    vacancy_id: message.vacancyId, target_fingerprint: message.targetFingerprint,
    selected_resume_id: targets[0].raw_id,
    cover_sha256: cover.sha256, selected_state_ref: second.selected_state_ref,
    resume_option_count: inspected.resume_option_count,
    exact_resume_id_verified: true, cover_bound_exact: true,
    submit_control_count: controls.length, application_submits: 0};
}

async function inspectForm(expectedVacancyId) {
  requireApplicationRoute(expectedVacancyId);
  const serverState = parseInitialApplicationState(expectedVacancyId);
  const before = resumeCandidates(serverState);
  let chooserState = "NOT_FOUND";
  if (before.candidate_ids.length > 0) {
    chooserState = "ALREADY_RENDERED";
  } else {
    const chooser = possibleResumeChooser();
    if (chooser) {
      chooser.click();
      await sleep(300);
      requireApplicationRoute(expectedVacancyId);
      chooserState = "EXPANDED_READ_ONLY";
    }
  }
  const resumes = resumeCandidates(serverState);
  const coverCount = countControls("textarea, input[type=text]", [
    "letter",
    "cover",
    "message",
    "сопровод",
  ]);
  const submitCount = countControls("button, input[type=submit], a", [
    "submit",
    "response",
    "apply",
    "отклик",
    "отправ",
  ]);
  return {
    state: "FORM_INSPECTED",
    vacancy_id: expectedVacancyId,
    candidate_resume_ids: resumes.candidate_ids,
    selected_resume_ids: resumes.selected_ids,
    candidate_resume_labels: resumes.candidate_labels,
    chooser_observation_state: chooserState,
    cover_control_count: coverCount,
    submit_control_count: submitCount,
    qa_tokens: qaTokens(),
    visibility_warning_text: visibilityWarningText(),
    server_state: publicServerState(serverState),
  };
}

async function bindTarget(message) {
  requireApplicationRoute(message.vacancyId);
  requireAcceptedTargetFingerprint(message.targetFingerprint);
  if (!SUBMISSION_ID.test(message.submissionId || "")) {
    throw new Error("APP_SUBMISSION_ID_INVALID");
  }

  const before = parseInitialApplicationState(message.vacancyId);
  const beforeIdentity = await serverStateIdentity(before);
  if (typeof message.coverRequired !== "boolean") {
    throw new Error("APP_COVER_REQUIRED_INVALID");
  }
  const target = await requireExactTarget(before, message.targetFingerprint);
  const cover = await bindCover(before, message.coverText, message.coverRequired);

  const bindingRepresentation = await bindExactResumeControl(
    before,
    target,
    message.targetFingerprint
  );
  await sleep(100);

  const proof = parseInitialApplicationState(message.vacancyId);
  const proofIdentity = await serverStateIdentity(proof);
  const proofTarget = await requireExactTarget(proof, message.targetFingerprint);
  if (
    proofTarget.raw_id !== target.raw_id ||
    proofTarget.numeric_id !== target.numeric_id
  ) {
    throw new Error("APP_BINDING_STATE_DRIFT");
  }

  const outbound = await proveExactOutbound(
    proof,
    target,
    message.targetFingerprint
  );
  const coverProof = await proveCover(message.coverText, message.coverRequired);
  if (cover.state !== coverProof.state || cover.sha256 !== coverProof.sha256) {
    throw new Error("APP_COVER_BINDING_UNPROVEN");
  }

  const submitControls = exactSubmitControls();
  if (submitControls.length !== 1) throw new Error("APP_SUBMIT_CONTROL_AMBIGUOUS");

  return {
    action: "bound",
    state: "TARGET_BOUND_EXACT",
    vacancy_id: message.vacancyId,
    target_fingerprint: message.targetFingerprint,
    bound_resume_id: target.raw_id,
    outbound_resume_ids: outbound,
    binding_representation: bindingRepresentation,
    target_resume_material: target.material,
    source_revision_id: sourceRevisionId(target.material),
    cover_state: cover.state,
    cover_sha256: cover.sha256,
    cover_required: cover.cover_required,
    submit_control_count: submitControls.length,
    pre_server_state_identity: beforeIdentity,
    proof_server_state_identity: proofIdentity,
    server_state: publicServerState(proof),
  };
}

async function preparePopupSubmit(message) {
  // The 2026-10-11 native PREPARE already proved this popup route. Never
  // fall back to the response page's missing stateful target control.
  requireVacancyPageRoute(message.vacancyId);
  requireAcceptedTargetFingerprint(message.targetFingerprint);
  if (!SUBMISSION_ID.test(message.submissionId || "") ||
      typeof message.rawResumeId !== "string" ||
      !RESUME_ID.test(message.rawResumeId) ||
      typeof message.selectedStateRef !== "string" ||
      !TARGET_FINGERPRINT.test(message.selectedStateRef) ||
      message.coverRequired !== true ||
      typeof message.coverText !== "string" ||
      !message.coverText.trim()) {
    throw new Error("APP_POPUP_SUBMIT_PROOF_INVALID");
  }
  if ((await sha256Ref(message.rawResumeId)) !== message.targetFingerprint) {
    throw new Error("APP_POPUP_SUBMIT_RESUME_DRIFT");
  }
  // A selected resume can turn the chooser into a cover-only popup with
  // no "Резюме для отклика" heading. That is not a collapsed popup.
  let boundCoverControls = exactPopupCoverControls();
  if (boundCoverControls.length === 0) {
    const visibleDialogs = Array.from(document.querySelectorAll(
      '[role="dialog"], [aria-modal="true"]'
    )).filter(visible);
    if (visibleDialogs.length !== 0) {
      // Never reopen over an existing unknown dialog or changed letter form.
      throw new Error("APP_POPUP_PRESUBMIT_DIALOG_UNPROVEN");
    }
    // Only if ALL dialogs disappeared can the original non-submit opener
    // restore the chooser. Subsequent ID + cover proofs remain mandatory.
    const reopened = await inspectVacancyPopupReadOnly(message.vacancyId);
    if (reopened.state !== "VACANCY_POPUP_CHOOSER_OBSERVED" ||
        reopened.observation_scope !== "HH_MAGRITTE_RESUME_CARDS") {
      throw new Error("APP_POPUP_REOPEN_EXACT_UNPROVEN");
    }
    boundCoverControls = exactPopupCoverControls();
  }
  if (boundCoverControls.length !== 1) {
    throw new Error("APP_POPUP_PRESUBMIT_COVER_MISSING");
  }
  const state = parseInitialApplicationState(message.vacancyId);
  const target = await requireExactTarget(
    state, message.targetFingerprint, message.nullInconsistencyWitness === true);
  if (target.raw_id !== message.rawResumeId) {
    throw new Error("APP_POPUP_SUBMIT_TARGET_DRIFT");
  }
  const selected = await statefulBridgeRequest("observe", message.targetFingerprint);
  if (selected.selected_count !== 1 || selected.selected_target !== true ||
      selected.selected_state_ref !== message.selectedStateRef) {
    throw new Error("APP_POPUP_SELECTED_STATE_DRIFT");
  }
  let cover;
  try {
    cover = await proveCover(message.coverText, true);
  } catch (error) {
    // HH may remount and hide an OPTIONAL cover field while the worker
    // performs its independent fresh zero-inconsistency witness. Restore
    // only a now-MISSING field via the exact non-submit letter toggle.
    // NEVER overwrite a different entered value, an ambiguous input,
    // or a changed selected resume.
    if (!(error instanceof Error) ||
        error.message !== "ITEM_BLOCKED_REQUIRED_COVER_REPROOF_CONTROL_MISSING") {
      throw error;
    }
    const restored = await bindCover(state, message.coverText, true);
    if (restored.state !== "BOUND_EXACT" ||
        restored.sha256 !== await sha256Ref(message.coverText)) {
      throw new Error("ITEM_BLOCKED_REQUIRED_COVER_REBIND_UNPROVEN");
    }
    const reselected = await statefulBridgeRequest("observe", message.targetFingerprint);
    if (reselected.selected_count !== 1 || reselected.selected_target !== true ||
        reselected.selected_state_ref !== message.selectedStateRef) {
      throw new Error("APP_POPUP_SELECTED_STATE_CHANGED_AFTER_COVER_REBIND");
    }
    cover = await proveCover(message.coverText, true);
  }
  if (cover.state !== "BOUND_EXACT" ||
      cover.sha256 !== await sha256Ref(message.coverText)) {
    throw new Error("APP_POPUP_SUBMIT_COVER_DRIFT");
  }
  const controls = exactSubmitControls();
  if (controls.length !== 1 || ![
      "vacancy-response-submit-popup",
      "vacancy-response-submit",
      "vacancy-response-submit-button"
    ].includes(controls[0].getAttribute("data-qa"))) {
    throw new Error("APP_POPUP_SUBMIT_CONTROL_UNPROVEN");
  }
  // Only the command dispatched after durable intent reaches this click.
  return controls[0];
}

async function prepareSubmit(message) {
  requireApplicationRoute(message.vacancyId);
  requireAcceptedTargetFingerprint(message.targetFingerprint);
  if (!SUBMISSION_ID.test(message.submissionId || "")) {
    throw new Error("APP_SUBMISSION_ID_INVALID");
  }
  if (typeof message.rawResumeId !== "string" || !RESUME_ID.test(message.rawResumeId)) {
    throw new Error("APP_BOUND_RESUME_INVALID");
  }
  if ((await sha256Ref(message.rawResumeId)) !== message.targetFingerprint) {
    throw new Error("APP_BOUND_RESUME_TARGET_MISMATCH");
  }

  const state = parseInitialApplicationState(message.vacancyId);
  const target = await requireExactTarget(state, message.targetFingerprint);
  if (target.raw_id !== message.rawResumeId) {
    throw new Error("APP_SUBMIT_TARGET_DRIFT");
  }
  if (typeof message.coverRequired !== "boolean") {
    throw new Error("APP_COVER_REQUIRED_INVALID");
  }
  await proveExactOutbound(state, target, message.targetFingerprint);
  await proveCover(message.coverText, message.coverRequired);

  const controls = exactSubmitControls();
  if (controls.length !== 1) throw new Error("APP_SUBMIT_CONTROL_AMBIGUOUS");
  return controls[0];
}

async function inspectSemanticUnusedDraftDelete(targetFingerprint, expectedTitle, mode) {
  if (location.origin !== "https://hh.ru" || location.pathname !== "/applicant/profile/me" ||
      location.search || location.hash ||
      !/^sha256:[0-9a-f]{64}$/.test(targetFingerprint || "") ||
      !["INSPECT", "OPEN_DIALOG", "CONFIRM_DELETE"].includes(mode) ||
      typeof expectedTitle !== "string" || !expectedTitle.trim()) {
    throw new Error("APP_SEMANTIC_DRAFT_SCOPE_INVALID");
  }
  const forbidden = new Set([
    "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b",
    "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62",
    "sha256:c87b2ad980e520e36e9d4eca3b3aa67bb5c513428b25fecf707bd9f935253c34"
  ]);
  if (forbidden.has(targetFingerprint)) throw new Error("APP_SEMANTIC_PROTECTED_HH_ID");
  const cards = Array.from(document.querySelectorAll('div[data-qa="resume"]'));
  if (cards.length !== 20) throw new Error("APP_SEMANTIC_ACCOUNT_CARD_COUNT_DRIFT");
  const matches = [];
  for (const card of cards) {
    const anchors = Array.from(card.querySelectorAll('a[data-qa^="resume-card-link-"]'));
    if (anchors.length !== 1) throw new Error("APP_SEMANTIC_CARD_ID_AMBIGUOUS");
    const id = anchors[0].getAttribute("data-qa").replace(/^resume-card-link-/, "");
    if (await sha256Ref(id) === targetFingerprint) matches.push(card);
  }
  if (matches.length !== 1) throw new Error("APP_SEMANTIC_TARGET_NOT_UNIQUE");
  const card = matches[0];
  const titles = Array.from(card.querySelectorAll('div[data-qa="resume-title"]'));
  const links = Array.from(card.querySelectorAll('a[data-qa="resume-delete"]')).filter(visible);
  const edits = Array.from(card.querySelectorAll('a[data-qa="resume-button-edit-resume"]'));
  const published = card.querySelector('a[data-qa="resume-update-button"]');
  const title = titles.length === 1 ? (titles[0].textContent || "").replace(/\s+/g, " ").trim() : "";
  if (title !== expectedTitle || links.length !== 1 || edits.length !== 1 || published) {
    throw new Error("APP_SEMANTIC_DRAFT_DELETE_PRECONDITIONS_UNPROVEN");
  }
  if (mode === "OPEN_DIALOG" || mode === "CONFIRM_DELETE") {
    links[0].click();
    await sleep(850);
    const confirms = Array.from(document.querySelectorAll(
      'button[data-qa="resume-delete-confirm"]'
    )).filter(visible);
    const hides = Array.from(document.querySelectorAll(
      'button[data-qa="resume-hide-confirm"]'
    )).filter(visible);
    const close = Array.from(document.querySelectorAll(
      'button[data-qa="resume-delete-close"]'
    )).filter(visible);
    const confirmText = confirms.length === 1 ?
      (confirms[0].innerText || confirms[0].textContent || "").replace(/\s+/g, " ").trim() : "";
    const hideText = hides.length === 1 ?
      (hides[0].innerText || hides[0].textContent || "").replace(/\s+/g, " ").trim() : "";
    if (confirms.length !== 1 || hides.length !== 1 || close.length !== 1 ||
        confirmText !== "Удалить навсегда" ||
        hideText !== "Просто скрыть от всех") {
      throw new Error(
        "APP_SEMANTIC_DRAFT_DELETE_CONFIRM_UI_DRIFT:C" + confirms.length +
        "_H" + hides.length + "_X" + close.length +
        "_T" + (confirmText === "Удалить навсегда" ? "1" : "0") +
        "_P" + (hideText === "Просто скрыть от всех" ? "1" : "0")
      );
    }
    if (mode === "CONFIRM_DELETE") {
      confirms[0].click(); // One-shot. Never retry without independent HH readback.
      await sleep(1150);
    }
  }
  const overlayQas = Array.from(new Set(
    resumeCreateQaTokens(document.body).filter(
      value => /delete|remove|confirm|cancel|dialog|modal|popup|resume-card-link/i.test(value)
    ).map(value => value.startsWith("resume-card-link-") ? "resume-card-link-{redacted}" : value)
  )).slice(0,120);
  const controls = resumeCreateInteractiveControls(document.body)
    .filter(value => /delete|remove|confirm|cancel|dialog|modal|popup/i.test(
      (value.data_qa || "") + " " + (value.text || "")
    ))
    .map(value => ({...value,href_path:null, text:(value.text || "").trim() ? value.text.slice(0,120) : null}));
  return {
    action: "resume_create_inspected", state: "RESUME_CREATE_INSPECTED",
    route: "/applicant/profile/me", navigation_query_mode: "CANONICAL_NO_QUERY",
    navigation_query_keys: [], form_count: 0, forms: [], control_names: [],
    relevant_data_qa_tokens: [], headings: [], all_data_qa_tokens: overlayQas,
    interactive_controls: controls,
  };
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || typeof message.type !== "string") return false;
  if (sender.id !== chrome.runtime.id) {
    sendResponse({ action: "rejected", error_code: "APP_CONTENT_SENDER_INVALID" });
    return false;
  }

  if (message.type === "jsos-semantic-unused-draft-delete-inspect") {
    inspectSemanticUnusedDraftDelete(
      message.targetFingerprint, message.expectedTitle, message.mode
    ).then(sendResponse).catch(error => sendResponse({
      action: "rejected", error_code: safeCode(error.message)
    }));
    return true;
  }

  if (message.type === "jsos-resume-create-activate-focused-control") {
    try {
      requireResumeCreateRoute();
      const control = document.activeElement;
      if (!visible(control) || !control.isConnected) {
        throw new Error("APP_RESUME_CREATE_FOCUSED_CONTROL_INVALID");
      }
      if (control instanceof HTMLInputElement && control.type === "radio" &&
          control.getAttribute("data-qa") === "resume-profile-position-chip-popular") {
        if (activeResumeRoleCommitTrace === null ||
            exactRoleSelectableCandidates(activeResumeRoleCommitTrace.query).length !== 1 ||
            exactRoleSelectableCandidates(activeResumeRoleCommitTrace.query)[0].radio !== control) {
          throw new Error("APP_RESUME_CREATE_FOCUSED_ROLE_BINDING_INVALID");
        }
      } else if (control instanceof HTMLButtonElement &&
                 control.getAttribute("data-qa") === "resume-profile-next-screen") {
        if (activeResumeRoleCommitTrace === null ||
            inspectProfessionalRoleSelection(activeResumeRoleCommitTrace.query).selected_radio_checked !== true) {
          throw new Error("APP_RESUME_CREATE_FOCUSED_NEXT_BINDING_INVALID");
        }
      } else {
        throw new Error("APP_RESUME_CREATE_FOCUSED_CONTROL_UNSUPPORTED");
      }
      control.click();
      sendResponse({ action: "resume_create_focused_control_activated" });
    } catch (error) {
      sendResponse({ action: "rejected", error_code: safeCode(error instanceof Error ? error.message : "") });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-start-role-commit-trace") {
    try {
      sendResponse({
        action: "resume_create_role_trace_started",
        ...startResumeRoleCommitTrace(message.query),
      });
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-stop-role-commit-trace") {
    try {
      sendResponse({
        action: "resume_create_role_trace_stopped",
        ...stopResumeRoleCommitTrace(),
      });
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-focus-exact-role-radio") {
    try {
      sendResponse({
        action: "resume_create_role_radio_focused",
        ...focusExactProfessionalRoleRadio(message.query),
      });
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-dispatch-exact-role-selection") {
    try {
      const prepared = roleSelectionDispatchEvidence(message.query);
      sendResponse({
        action: "resume_create_role_selection_dispatched",
        ...prepared.evidence,
      });
      setTimeout(() => prepared.label.click(), 0);
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-verify-exact-role-selection") {
    try {
      sendResponse({
        action: "resume_create_role_selection_verified",
        ...inspectProfessionalRoleSelection(message.query),
      });
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-commit-exact-project-category") {
    commitObservedProjectCategory(message.query)
      .then(sendResponse)
      .catch((error) => sendResponse({action: "rejected", error_code: safeCode(error.message)}));
    return true;
  }

  if (message.type === "jsos-issue130-canonical-copy") {
    commitIssue130CanonicalCopy().then(sendResponse).catch(error => sendResponse({action:"rejected", error_code:safeCode(error.message)}));
    return true;
  }
  if (message.type === "jsos-issue130-opp0119-fork-copy") {
    commitIssue130Opp0119ForkCopy().then(sendResponse).catch(error => sendResponse({action:"rejected", error_code:safeCode(error.message)}));
    return true;
  }
  if (message.type === "jsos-issue130-source-copy-menu") {
    inspectIssue130SourceCopyMenu().then(sendResponse).catch(error => sendResponse({action:"rejected", error_code:safeCode(error.message)}));
    return true;
  }
  if (message.type === "jsos-resume-create-probe-role-category-search") {
    probeRoleCategorySearchFromModal()
      .then((result) =>
        sendResponse({
          action: "resume_create_role_category_searched",
          ...result,
        })
      )
      .catch((error) =>
        sendResponse({
          action: "rejected",
          error_code: safeCode(error instanceof Error ? error.message : ""),
        })
      );
    return true;
  }

  if (message.type === "jsos-resume-create-focus-next-control") {
    try {
      sendResponse({
        action: "resume_create_role_next_focused",
        ...focusNextControlAfterProfessionalRole(message.query),
      });
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-inspect-wizard-page") {
    try {
      sendResponse({
        action: "resume_wizard_page_inspected",
        ...inspectResumeWizardPage(),
      });
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-dispatch-role-query") {
    try {
      const prepared = roleQueryDispatchEvidence(message.query);
      sendResponse({
        action: "resume_create_role_query_dispatched",
        ...prepared.evidence,
      });
      setTimeout(() => setNativeTextValue(prepared.control, message.query), 0);
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-inspect-role-query") {
    try {
      sendResponse({
        action: "resume_create_role_query_verified",
        ...inspectProfessionalRoleQuery(message.query),
      });
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-resume-create-probe-single-role-query") {
    probeProfessionalRoleSingleQuery(message.query)
      .then((result) =>
        sendResponse({
          action: "resume_create_role_query_inspected",
          ...result,
        })
      )
      .catch((error) =>
        sendResponse({
          action: "rejected",
          error_code: safeCode(error instanceof Error ? error.message : ""),
        })
      );
    return true;
  }

  if (message.type === "jsos-resume-create-probe-role-queries") {
    probeProfessionalRoleQueries(message.queries)
      .then((result) =>
        sendResponse({
          action: "resume_create_role_queries_inspected",
          ...result,
        })
      )
      .catch((error) =>
        sendResponse({
          action: "rejected",
          error_code: safeCode(error instanceof Error ? error.message : ""),
        })
      );
    return true;
  }

  if (message.type === "jsos-resume-create-open-professional-role") {
    openProfessionalRoleChooser()
      .then((result) =>
        sendResponse({
          action: "resume_create_role_chooser_inspected",
          ...result,
        })
      )
      .catch((error) =>
        sendResponse({
          action: "rejected",
          error_code: safeCode(error instanceof Error ? error.message : ""),
        })
      );
    return true;
  }

  if (message.type === "jsos-resume-create-inspect") {
    try {
      sendResponse({ action: "resume_create_inspected", ...inspectResumeCreate() });
    } catch (error) {
      sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      });
    }
    return true;
  }

  if (message.type === "jsos-application-prepare-vacancy-popup") {
    prepareVacancyPopup(message)
      .then(result => sendResponse(result))
      .catch(error => {
        const response = {action: "rejected",
          error_code: safeCode(error instanceof Error ? error.message : "")};
        if (error && error.message === "APP_POPUP_MODAL_NOT_READY" &&
            error.diagnostic && typeof error.diagnostic === "object") {
          response.diagnostic = error.diagnostic;
        }
        sendResponse(response);
      });
    return true;
  }

  if (message.type === "jsos-application-prepare-document-ready") {
    try {
      if (typeof message.vacancyId !== "string" || !VACANCY_ID.test(message.vacancyId)) {
        throw new Error("APP_VACANCY_ID_INVALID");
      }
      if (window.top !== window) throw new Error("APP_DOCUMENT_FRAME_UNPROVEN");
      requireVacancyPageRoute(message.vacancyId);
      const current = new URL(window.location.href);
      if (current.username || current.password) throw new Error("APP_POPUP_VACANCY_ROUTE_INVALID");
      sendResponse({action: "document_readiness", ready:
        document.readyState === "interactive" || document.readyState === "complete"});
    } catch (error) {
      sendResponse({action: "rejected", error_code: safeCode(error instanceof Error ? error.message : "")});
    }
    return false;
  }

  if (message.type === "jsos-application-inspect-popup-cover-structure") {
    if (typeof message.vacancyId !== "string" || !VACANCY_ID.test(message.vacancyId)) {
      sendResponse({action: "rejected", error_code: "APP_VACANCY_ID_INVALID"});
      return true;
    }
    inspectPopupCoverStructure(message)
      .then(observation => sendResponse({
        action: "vacancy_popup_observed", ...observation,
      }))
      .catch(error => sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      }));
    return true;
  }

  if (message.type === "jsos-application-inspect-vacancy-popup") {
    if (typeof message.vacancyId !== "string" || !VACANCY_ID.test(message.vacancyId)) {
      sendResponse({ action: "rejected", error_code: "APP_VACANCY_ID_INVALID" });
      return true;
    }
    inspectVacancyPopupReadOnly(message.vacancyId)
      .then((observation) => {
        // Re-read the same HH vacancy's authenticated SSR state after opening
        // its read-only chooser; report ONLY bounded structural counts.
        const state = parseInitialApplicationState(message.vacancyId);
        sendResponse({ action: "vacancy_popup_observed", ...observation,
          inconsistency_shape: state.inconsistency_shape });
      })
      .catch((error) => sendResponse({
        action: "rejected", error_code: safeCode(error instanceof Error ? error.message : ""),
      }));
    return true;
  }

  if (message.type === "jsos-application-inspect-form") {
    if (typeof message.vacancyId !== "string" || !VACANCY_ID.test(message.vacancyId)) {
      sendResponse({ action: "rejected", error_code: "APP_VACANCY_ID_INVALID" });
      return true;
    }
    inspectForm(message.vacancyId)
      .then((observation) => sendResponse({ action: "inspected", ...observation }))
      .catch((error) => sendResponse({
        action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : ""),
      }));
    return true;
  }

  if (message.type === "jsos-application-bind-target") {
    bindTarget(message)
      .then((result) => sendResponse(result))
      .catch((error) =>
        sendResponse({
          action: "rejected",
          error_code: safeCode(error instanceof Error ? error.message : ""),
        })
      );
    return true;
  }

  if (message.type === "jsos-application-verify-popup-submit-no-click") {
    // Same exact state/resume/cover/control gate as irreversible popup submit,
    // with zero APPLICATION-SUBMIT clicks. It may safely reopen the chooser
    // via a non-submit HH UI control if the popup collapsed.
    // This runs BEFORE any durable intent or exclusive submission claim.
    preparePopupSubmit(message)
      .then(() => sendResponse({action: "popup_submit_preflight_verified",
        state: "EXACT_NO_CLICK", application_submits: 0}))
      .catch((error) => sendResponse({action: "rejected",
        error_code: safeCode(error instanceof Error ? error.message : "")}));
    return true;
  }

  if (message.type === "jsos-application-submit-popup-once") {
    preparePopupSubmit(message)
      .then((control) => {
        sendResponse({ action: "submit_dispatched" });
        control.click();
      })
      .catch((error) =>
        sendResponse({ action: "rejected",
          error_code: safeCode(error instanceof Error ? error.message : "") }));
    return true;
  }

  if (message.type === "jsos-application-submit-once") {
    prepareSubmit(message)
      .then((control) => {
        sendResponse({ action: "submit_dispatched" });
        control.click();
      })
      .catch((error) =>
        sendResponse({
          action: "rejected",
          error_code: safeCode(error instanceof Error ? error.message : ""),
        })
      );
    return true;
  }

  return false;
});
