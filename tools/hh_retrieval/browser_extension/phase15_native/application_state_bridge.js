"use strict";

const APP_STATE_TARGET_FINGERPRINT = /^sha256:[0-9a-f]{64}$/;
const APP_STATE_LEGACY_SENT_NONCANONICAL_FINGERPRINT =
  "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62";
const APP_STATE_FORBIDDEN_E2E_FINGERPRINT =
  "sha256:c87b2ad980e520e36e9d4eca3b3aa67bb5c513428b25fecf707bd9f935253c34";
const APP_STATE_REQUEST_ATTR = "data-jsos-application-state-request";
const APP_STATE_RESPONSE_ATTR = "data-jsos-application-state-response";
const APP_STATE_REQUEST_EVENT = "jsos-application-state-request";
const APP_STATE_REQUEST_ID = /^[A-Za-z0-9_-]{16,128}$/;
const APP_STATE_VACANCY_ID = /^[1-9][0-9]{5,15}$/;

function appStateDecision(candidates, targetId) {
  const actionToIds = new Map();
  for (const candidate of candidates) {
    if (
      !candidate ||
      candidate.connected !== true ||
      candidate.visible !== true ||
      !candidate.control ||
      !Array.isArray(candidate.ownIds) ||
      candidate.ownIds.length !== 1
    ) {
      continue;
    }
    const ownId = candidate.ownIds[0];
    let ids = actionToIds.get(candidate.control);
    if (!ids) {
      ids = new Set();
      actionToIds.set(candidate.control, ids);
    }
    ids.add(ownId);
  }

  const targetControls = [];
  for (const [control, ids] of actionToIds.entries()) {
    if (ids.has(targetId) && ids.size !== 1) {
      return { state: "shared", control: null };
    }
    if (ids.size === 1 && ids.has(targetId)) targetControls.push(control);
  }
  if (targetControls.length === 0) return { state: "missing", control: null };
  if (targetControls.length !== 1) return { state: "ambiguous", control: null };
  return { state: "exact", control: targetControls[0] };
}

function appStateSelectedDecision(selectedIds, targetId) {
  const unique = [...new Set(selectedIds)];
  if (unique.length !== 1) return { state: "not_exact", selectedCount: unique.length };
  return {
    state: unique[0] === targetId ? "exact" : "wrong",
    selectedCount: 1,
  };
}

function appStateChooserUnchanged(beforeRef, afterRef) {
  return (
    typeof beforeRef === "string" &&
    beforeRef.length > 0 &&
    beforeRef === afterRef
  );
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    appStateDecision,
    appStateSelectedDecision,
    appStateChooserUnchanged,
  };
}

if (typeof document !== "undefined") {
  (() => {
    function appStateVisible(node) {
      if (!(node instanceof Element) || !node.isConnected) return false;
      if ("disabled" in node && node.disabled === true) return false;
      const style = window.getComputedStyle(node);
      if (
        style.display === "none" ||
        style.visibility === "hidden" ||
        Number.parseFloat(style.opacity || "1") === 0
      ) {
        return false;
      }
      return node.getClientRects().length > 0;
    }

    async function appStateSha256Ref(value) {
      const bytes = new TextEncoder().encode(value);
      const digest = await crypto.subtle.digest("SHA-256", bytes);
      const hex = Array.from(new Uint8Array(digest), (item) =>
        item.toString(16).padStart(2, "0")
      ).join("");
      return "sha256:" + hex;
    }

    function appStateRoute(action) {
      const current = new URL(window.location.href);
      const popup = current.pathname.match(/^\/vacancy\/([1-9][0-9]{5,15})\/?$/);
      if (popup && ["observe", "select"].includes(action) && current.protocol === "https:" &&
          current.hostname.toLowerCase() === "hh.ru" && current.searchParams.size === 0 &&
          current.hash === "") {
        return popup[1];
      }
      // Vacancy-page support is read-only until exact popup binding is proved.
      const vacancyId = current.searchParams.get("vacancyId");
      if (
        current.protocol !== "https:" ||
        current.hostname.toLowerCase() !== "hh.ru" ||
        current.pathname.replace(/\/$/, "") !== "/applicant/vacancy_response" ||
        current.searchParams.size !== 1 ||
        typeof vacancyId !== "string" ||
        !APP_STATE_VACANCY_ID.test(vacancyId)
      ) {
        throw new Error("APP_FORM_ROUTE_MISMATCH");
      }
      return vacancyId;
    }

    function appStateEntries(vacancyId) {
      const template = document.getElementById("HH-Lux-InitialState");
      if (!(template instanceof HTMLTemplateElement)) {
        throw new Error("APP_INITIAL_STATE_MISSING");
      }
      let root;
      try {
        root = JSON.parse((template.content.textContent || "").trim());
      } catch (_error) {
        throw new Error("APP_INITIAL_STATE_INVALID");
      }
      const statuses =
        root && typeof root === "object" ? root.applicantVacancyResponseStatuses : null;
      const status =
        statuses && typeof statuses === "object" ? statuses[vacancyId] : null;
      if (!status || typeof status !== "object") {
        throw new Error("APP_INITIAL_STATE_VACANCY_MISSING");
      }
      const resumes =
        status.resumes && typeof status.resumes === "object" ? status.resumes : {};
      const unfinished = new Set(
        Array.isArray(status.unfinishedResumeIds)
          ? status.unfinishedResumeIds.map((value) => String(value))
          : []
      );
      const entries = [];
      for (const [numericId, material] of Object.entries(resumes)) {
        if (!material || typeof material !== "object") continue;
        if (unfinished.has(String(numericId)) || material.isIncomplete === true) continue;
        if (typeof material.hash !== "string" || material.hash.length < 8) continue;
        entries.push({
          numericId: String(numericId),
          rawId: material.hash,
        });
      }
      return entries;
    }

    async function appStateTarget(entries, targetFingerprint) {
      if (
        typeof targetFingerprint !== "string" ||
        !APP_STATE_TARGET_FINGERPRINT.test(targetFingerprint)
      ) {
        throw new Error("APP_TARGET_FINGERPRINT_INVALID");
      }
      if (targetFingerprint === APP_STATE_LEGACY_SENT_NONCANONICAL_FINGERPRINT) {
        throw new Error("APP_LEGACY_SENT_RESUME_BLOCKED");
      }
      if (targetFingerprint === APP_STATE_FORBIDDEN_E2E_FINGERPRINT) {
        throw new Error("APP_FORBIDDEN_RESUME_TARGET");
      }
      const matches = [];
      for (const entry of entries) {
        if ((await appStateSha256Ref(entry.rawId)) === targetFingerprint) {
          matches.push(entry);
        }
      }
      if (matches.length !== 1) throw new Error("APP_TARGET_MATCH_COUNT_INVALID");
      return matches[0];
    }

    function appStateEntryForValue(value, entries) {
      if (typeof value !== "string" && typeof value !== "number") return null;
      const raw = String(value);
      const matches = entries.filter(
        (entry) => raw === entry.rawId || raw === entry.numericId
      );
      return matches.length === 1 ? matches[0] : null;
    }

    function appStateScanValue(
      value,
      entries,
      path,
      depth,
      seen,
      budget,
      output
    ) {
      if (budget.count >= 2500 || depth > 7 || output.length >= 100) return;
      budget.count += 1;
      const direct = appStateEntryForValue(value, entries);
      if (direct) {
        output.push({
          rawId: direct.rawId,
          path,
          selected: path.endsWith(".selectedResumeId"),
        });
        return;
      }
      if (
        !value ||
        typeof value !== "object" ||
        value === window ||
        value instanceof Node ||
        value instanceof Event
      ) {
        return;
      }
      if (seen.has(value)) return;
      seen.add(value);

      let keys;
      try {
        keys = Object.keys(value).slice(0, 100);
      } catch (_error) {
        return;
      }
      for (const key of keys) {
        if (output.length >= 100) break;
        let child;
        try {
          child = value[key];
        } catch (_error) {
          continue;
        }
        if (typeof child === "function") continue;
        appStateScanValue(
          child,
          entries,
          path + "." + String(key).slice(0, 80),
          depth + 1,
          seen,
          budget,
          output
        );
      }
    }

    function appStateReactProps(node) {
      const output = [];
      for (const name of Object.getOwnPropertyNames(node)) {
        if (!name.startsWith("__reactProps$")) continue;
        try {
          output.push(node[name]);
        } catch (_error) {
          // Ignore inaccessible world-local props.
        }
      }
      return output;
    }

    function appStateActionable(node) {
      if (!(node instanceof Element) || !appStateVisible(node)) return false;
      if (node instanceof HTMLInputElement) {
        return !node.disabled && ["radio", "checkbox"].includes(node.type);
      }
      if (node instanceof HTMLButtonElement) return !node.disabled;
      return ["radio", "button", "option"].includes(
        node.getAttribute("role") || ""
      );
    }

    function appStateActionables(node) {
      if (!(node instanceof Element)) return [];
      const candidates = [
        node,
        ...node.querySelectorAll(
          'input[type="radio"],input[type="checkbox"],button,[role="radio"],[role="button"],[role="option"]'
        ),
      ];
      return candidates.filter(
        (candidate, index, all) =>
          all.indexOf(candidate) === index && appStateActionable(candidate)
      );
    }

    function appStateCandidates(entries) {
      const candidates = [];
      for (const node of document.querySelectorAll("*")) {
        if (!node.isConnected || !appStateVisible(node)) continue;
        const roots = appStateReactProps(node);
        if (roots.length === 0) continue;

        const found = [];
        for (const root of roots) {
          appStateScanValue(
            root,
            entries,
            "props",
            0,
            new WeakSet(),
            { count: 0 },
            found
          );
        }
        const ownIds = [
          ...new Set(
            found.filter((item) => !item.selected).map((item) => item.rawId)
          ),
        ];
        if (ownIds.length !== 1) continue;

        const controls = appStateActionables(node);
        if (controls.length !== 1) continue;
        candidates.push({
          control: controls[0],
          ownIds,
          connected: controls[0].isConnected,
          visible: appStateVisible(controls[0]),
        });
      }
      return candidates;
    }

    function appStateCardIdentityProbe(entries) {
      const cells = Array.from(document.querySelectorAll('label[data-qa="cell"]'))
        .filter(appStateVisible);
      const result = {card_count: Math.min(cells.length, 20), props_single_count: 0,
        fiber_direct_single_count: 0, fiber_ancestor_single_count: 0,
        fiber_unique_depth_max: 0, actionable_single_count: 0};
      if (cells.length < 1 || cells.length > 20) return result;
      const idsFor = roots => {
        const found = [];
        for (const root of roots) {
          appStateScanValue(root, entries, "props", 0, new WeakSet(), {count: 0}, found);
        }
        return [...new Set(found.filter(item => !item.selected).map(item => item.rawId))];
      };
      for (const cell of cells) {
        if (idsFor(appStateReactProps(cell)).length === 1) result.props_single_count++;
        if (appStateActionables(cell).length === 1) result.actionable_single_count++;
        const fibers = Object.getOwnPropertyNames(cell).filter(name => name.startsWith("__reactFiber$"));
        if (fibers.length !== 1) continue;
        let fiber = cell[fibers[0]];
        for (let depth = 0; fiber && depth <= 8; depth++, fiber = fiber.return) {
          const ids = idsFor([fiber.memoizedProps]);
          if (ids.length === 1) {
            if (depth === 0) result.fiber_direct_single_count++;
            else result.fiber_ancestor_single_count++;
            result.fiber_unique_depth_max = Math.max(result.fiber_unique_depth_max, depth);
            break;
          }
          if (ids.length > 1) break;
        }
      }
      return result;
    }

    function appStateSelectedIds(entries) {
      const route = new URL(window.location.href);
      const vacancyRoute = /^\/vacancy\/[1-9][0-9]{5,15}\/?$/.test(route.pathname) && route.protocol === "https:" && route.hostname.toLowerCase() === "hh.ru" && route.searchParams.size === 0 && route.hash === "";
      if (!vacancyRoute) return appStateLegacySelectedIds(entries);
      const visible = selector => Array.from(document.querySelectorAll(selector)).filter(appStateVisible);
      const lists = visible('div[data-qa="magritte-select-option-list"][role="listbox"]');
      const dialogs = visible('[role="dialog"], [aria-modal="true"]');
      if (lists.length || dialogs.length) {
        if (lists.length !== 1 || dialogs.length !== 1 || !dialogs[0].contains(lists[0])) return { ids: [], unknown: true };
        const cards = Array.from(lists[0].children).filter(card => card.getAttribute("role") === "option" && appStateVisible(card));
        if (!cards.length || cards.length > 20 || cards.length !== lists[0].querySelectorAll('[role="option"]').length) return { ids: [], unknown: true };
        const cardIds = new Set(), checkedIds = [];
        for (const card of cards) {
          const inputs = Array.from(card.querySelectorAll('input[type="radio"],input[type="checkbox"]'));
          const input = card.control instanceof HTMLInputElement ? card.control : inputs.length === 1 ? inputs[0] : null;
          if (!(card instanceof HTMLLabelElement) || !(input instanceof HTMLInputElement) || !input.isConnected || input.disabled || !["radio", "checkbox"].includes(input.type) || !card.contains(input) || card.control !== input) return { ids: [], unknown: true };
          const props = appStateReactProps(input);
          if (props.length !== 1 || typeof props[0].checked !== "boolean") return { ids: [], unknown: true };
          const domEntry = appStateEntryForValue(input.value, entries), reactEntry = appStateEntryForValue(props[0].value, entries);
          if (!domEntry || !reactEntry || domEntry.rawId !== reactEntry.rawId || input.checked !== props[0].checked || cardIds.has(domEntry.rawId)) return { ids: [], unknown: true };
          cardIds.add(domEntry.rawId);
          if (input.checked) checkedIds.push(domEntry.rawId);
        }
        return checkedIds.length === 1 ? { ids: checkedIds, unknown: false } : { ids: [], unknown: true };
      }
      if (dialogs.length) return { ids: [], unknown: true };
      const titles = visible('[data-qa="resume-title"]'), details = visible('[data-qa="resume-detail"]');
      if (titles.length || details.length) {
        if (titles.length !== 1 || details.length !== 1) return { ids: [], unknown: true };
        const names = Object.getOwnPropertyNames(titles[0]).filter(name => name.startsWith("__reactFiber$"));
        if (names.length !== 1) return { ids: [], unknown: true };
        const inspect = (root) => {
          const stack = [{ value: root, depth: 0 }], seen = new WeakSet();
          let budget = 0, hashes = [], overflow = false;
          const knownIds = new Set();
          while (stack.length) {
            if (++budget > 2500) { overflow = true; break; }
            const { value, depth } = stack.pop();
            if (depth > 7) { overflow = true; continue; }
            if (!value || typeof value !== "object" || value instanceof Node || value instanceof Event || seen.has(value)) continue;
            seen.add(value);
            let keys;
            try { keys = Object.keys(value); } catch (_error) { overflow = true; continue; }
            if (keys.length > 100) { overflow = true; keys = keys.slice(0, 100); }
            const reactElement = Object.prototype.hasOwnProperty.call(value, "$$typeof") &&
              (value.$$typeof === Symbol.for("react.element") || value.$$typeof === Symbol.for("react.transitional.element"));
            if (Object.prototype.hasOwnProperty.call(value, "resume")) {
              const resume = value.resume;
              if (!resume || typeof resume !== "object" || !Object.prototype.hasOwnProperty.call(resume, "hash") || typeof resume.hash !== "string") return { invalid: true };
              hashes.push(resume.hash);
            }
            for (const key of keys) {
              // React ownership links are framework ancestry, not current app props.
              // Preserve ordinary _owner data and every semantic field in .props.
              if (key === "_owner" && reactElement) continue;
              let child;
              try { child = value[key]; } catch (_error) { overflow = true; continue; }
              const entry = appStateEntryForValue(child, entries);
              if (entry) knownIds.add(entry.rawId);
              if (key === "resume") {
                // Identity is the validated .resume.hash; body parity has its own
                // mandatory full-visible gate. Retain direct DTO ID conflicts.
                let identityKeys;
                try { identityKeys = Object.keys(child); } catch (_error) { overflow = true; continue; }
                if (identityKeys.length > 100) { overflow = true; continue; }
                for (const identityKey of identityKeys) {
                  let identityValue;
                  try { identityValue = child[identityKey]; } catch (_error) { overflow = true; continue; }
                  const identityEntry = appStateEntryForValue(identityValue, entries);
                  if (identityEntry) knownIds.add(identityEntry.rawId);
                }
                continue;
              }
              if (child && typeof child === "object" && typeof child !== "function") {
                // Plain props on typed elements form a transparent JSX envelope.
                // Child elements and all application objects still consume depth.
                const propsWrapper = reactElement && key === "props" && !Array.isArray(child) &&
                  !Object.prototype.hasOwnProperty.call(child, "$$typeof");
                stack.push({ value: child, depth: depth + (propsWrapper ? 0 : 1) });
              }
            }
          }
          return { hashes, overflow, knownIds };
        };
        let fiber = titles[0][names[0]], owner = null;
        const nearerKnownIds = new Set();
        for (let depth = 0; fiber && depth <= 8; depth++, fiber = fiber.return) {
          const proof = inspect(fiber.memoizedProps);
          if (proof.overflow || proof.invalid) return { ids: [], unknown: true };
          for (const id of proof.knownIds) nearerKnownIds.add(id);
          if (proof.hashes.length) {
            const ids = [...new Set(proof.hashes)];
            if (ids.length !== 1 || !entries.some(entry => entry.rawId === ids[0])) return { ids: [], unknown: true };
            if (nearerKnownIds.size !== 1 || !nearerKnownIds.has(ids[0])) return { ids: [], unknown: true };
            owner = ids[0]; break;
          }
          if (depth === 8 && fiber.return) return { ids: [], unknown: true };
        }
        return owner ? { ids: [owner], unknown: false } : { ids: [], unknown: true };
      }
      return { ids: [], unknown: true };
    }

    function appStateLegacySelectedIds(entries) {
      const selected = new Set();
      let unknown = false;
      for (const node of document.querySelectorAll("*")) {
        if (!node.isConnected || !appStateVisible(node)) continue;
        for (const root of appStateReactProps(node)) {
          const found = [];
          appStateScanValue(
            root,
            entries,
            "props",
            0,
            new WeakSet(),
            { count: 0 },
            found
          );
          for (const item of found) {
            if (item.selected) selected.add(item.rawId);
          }

          const stack = [{ value: root, depth: 0 }];
          const seen = new WeakSet();
          let budget = 0;
          while (stack.length && budget < 1200) {
            const current = stack.pop();
            budget += 1;
            if (!current || current.depth > 6) continue;
            const value = current.value;
            if (!value || typeof value !== "object" || value instanceof Node) {
              continue;
            }
            if (seen.has(value)) continue;
            seen.add(value);
            let keys;
            try {
              keys = Object.keys(value).slice(0, 100);
            } catch (_error) {
              continue;
            }
            for (const key of keys) {
              let child;
              try {
                child = value[key];
              } catch (_error) {
                continue;
              }
              if (key === "selectedResumeId") {
                if (child === null || child === undefined || child === "") continue;
                const entry = appStateEntryForValue(child, entries);
                if (entry === null) {
                  unknown = true;
                } else {
                  selected.add(entry.rawId);
                }
                continue;
              }
              if (child && typeof child === "object" && typeof child !== "function") {
                stack.push({ value: child, depth: current.depth + 1 });
              }
            }
          }
        }
      }
      return { ids: [...selected], unknown };
    }

    async function appStateSelectedRef(selectedIds) {
      const refs = [];
      for (const rawId of [...new Set(selectedIds)].sort()) {
        refs.push(await appStateSha256Ref(rawId));
      }
      return appStateSha256Ref(JSON.stringify(refs));
    }

    async function appStateObserve(entries, target) {
      const selected = appStateSelectedIds(entries);
      if (selected.unknown) throw new Error("APP_OUTBOUND_BINDING_UNPROVEN");
      const selectedDecision = appStateSelectedDecision(selected.ids, target.rawId);
      const candidates = appStateCandidates(entries);
      const mapping = appStateDecision(candidates, target.rawId);
      return {
        selectedIds: selected.ids,
        selectedDecision,
        selectedStateRef: await appStateSelectedRef(selected.ids),
        mapping,
      };
    }

    function appStateMappingError(state) {
      if (state === "shared") return "APP_TARGET_CONTROL_SHARED";
      if (state === "ambiguous") return "APP_TARGET_CONTROL_AMBIGUOUS";
      return "APP_TARGET_CONTROL_MISSING";
    }

    function appStatePrepareSelectionControl(control) {
      const lists = Array.from(document.querySelectorAll(
        'div[data-qa="magritte-select-option-list"][role="listbox"]'
      )).filter(appStateVisible);
      if (lists.length !== 1 || !lists[0].contains(control)) return false;
      if (!(control instanceof Element) || !appStateVisible(control)) return false;
      if (control instanceof HTMLButtonElement || control.tagName === "A") return false;
      if (control instanceof HTMLInputElement) {
        return ["radio", "checkbox"].includes(control.type);
      }
      if (control.tagName === "LABEL") {
        const associated = control.control;
        if (!(associated instanceof HTMLInputElement) || associated.disabled ||
            !["radio", "checkbox"].includes(associated.type) ||
            !control.contains(associated) || !lists[0].contains(associated)) return false;
      }
      return ["option", "radio"].includes(control.getAttribute("role") || "");
    }

    async function appStateResponse(action, targetFingerprint) {
      const vacancyId = appStateRoute(action);
      const entries = appStateEntries(vacancyId);
      const target = await appStateTarget(entries, targetFingerprint);
      let observed = await appStateObserve(entries, target);
      const mappingProofState = observed.mapping.state;

      if (action === "select") {
        if (mappingProofState !== "exact") {
          throw new Error(appStateMappingError(mappingProofState));
        }
        const control = observed.mapping.control;
        if (window.location.pathname.match(/^\/vacancy\/[1-9][0-9]{5,15}\/?$/) &&
            !appStatePrepareSelectionControl(control)) {
          throw new Error("APP_PREPARE_SELECTION_CONTROL_UNSAFE");
        }
        if (!(control instanceof Element) || !control.isConnected || !appStateVisible(control)) {
          throw new Error("APP_TARGET_CONTROL_STALE");
        }
        const confirmNativeChooser = /^\/vacancy\/[1-9][0-9]{5,15}\/?$/.test(window.location.pathname) && appStatePrepareSelectionControl(control);
        if (observed.selectedDecision.state !== "exact" || confirmNativeChooser) {
          control.click();
          let proven = null;
          for (let attempt = 0; attempt < 20; attempt += 1) {
            await new Promise((resolve) => setTimeout(resolve, 100));
            proven = await appStateObserve(entries, target);
            if (proven.selectedDecision.state === "exact") break;
          }
          observed = proven || observed;
        }
        if (observed.selectedDecision.state !== "exact") {
          throw new Error("APP_OUTBOUND_BINDING_NOT_EXACT");
        }
      } else if (action === "prove") {
        if (observed.selectedDecision.state !== "exact") {
          throw new Error("APP_OUTBOUND_BINDING_NOT_EXACT");
        }
      } else if (action !== "observe") {
        throw new Error("APP_STATEFUL_ACTION_INVALID");
      }

      return {
        action: "stateful_result",
        state: "OK",
        representation: "EXACT_ID_STATEFUL_COMPONENT_CONTROL",
        selected_count: observed.selectedDecision.selectedCount,
        selected_target: observed.selectedDecision.state === "exact",
        selected_state_ref: observed.selectedStateRef,
        target_control_count: mappingProofState === "exact" ? 1 : 0,
        target_control_state: mappingProofState,
        card_identity_probe: action === "observe" ? appStateCardIdentityProbe(entries) : null,
      };
    }

    function appStateCode(error) {
      const value = error instanceof Error ? error.message : "";
      return /^APP_[A-Z0-9_:.-]{1,120}$/.test(value)
        ? value
        : "APP_STATEFUL_COMPONENT_FAILED";
    }

    async function appStateHandleRequest() {
      const raw = document.documentElement.getAttribute(APP_STATE_REQUEST_ATTR);
      document.documentElement.removeAttribute(APP_STATE_REQUEST_ATTR);
      if (!raw) return;
      let request;
      try {
        request = JSON.parse(raw);
      } catch (_error) {
        return;
      }
      if (
        !request ||
        typeof request.request_id !== "string" ||
        !APP_STATE_REQUEST_ID.test(request.request_id) ||
        !["observe", "select", "prove"].includes(request.action) ||
        typeof request.target_fingerprint !== "string" ||
        !APP_STATE_TARGET_FINGERPRINT.test(request.target_fingerprint)
      ) {
        return;
      }

      let response;
      try {
        response = await appStateResponse(
          request.action,
          request.target_fingerprint
        );
      } catch (error) {
        response = {
          action: "stateful_result",
          state: "FAILED",
          error_code: appStateCode(error),
        };
      }
      document.documentElement.setAttribute(
        APP_STATE_RESPONSE_ATTR,
        JSON.stringify({ request_id: request.request_id, ...response })
      );
    }

    document.addEventListener(APP_STATE_REQUEST_EVENT, () => {
      void appStateHandleRequest();
    });
  })();
}

/* Observe only HH's own create response; never issue or replay a request. */
if (typeof window !== "undefined" && location.hostname === "hh.ru" && location.pathname === "/profile/resume/professional_role") {
  (() => {
    const attr = "data-jsos-resume-create-network-diagnostic";
    const boundPath = "/profile/shards/resume/create";
    const ready = () => { if (document.documentElement && !document.documentElement.hasAttribute(attr)) document.documentElement.setAttribute(attr, JSON.stringify(["bridge_ready"])); };
    if (document.documentElement) ready(); else document.addEventListener("DOMContentLoaded", ready, {once: true});
    const safeKey = /^[A-Za-z][A-Za-z0-9_]{0,80}$/;
    function publish(status, body, transport) {
      const diagnostics = ["transport:" + transport, "status:" + status];
      if (typeof body === "string") {
        if (/captcha|challenge/i.test(body)) diagnostics.push("challenge_detected");
        try {
          const obj = JSON.parse(body.slice(0, 65536));
          const visit = (value, path, depth) => {
            if (depth > 3 || diagnostics.length >= 30 || !value || typeof value !== "object") return;
            if (Array.isArray(value)) {
              for (const child of value.slice(0, 20)) {
                if (path === "errors" && typeof child === "string" && /^[A-Za-z][A-Za-z0-9_:.-]{0,79}$/.test(child)) diagnostics.push("code:" + child);
                else visit(child, path, depth + 1);
              }
              return;
            }
            for (const [key, child] of Object.entries(value).slice(0, 20)) {
              if (!safeKey.test(key)) continue;
              const next = path ? path + "." + key : key;
              diagnostics.push("key:" + next);
              if (/^(error|errorCode|errorType|code|reason|status)$/i.test(key) && typeof child === "string" && /^[A-Za-z0-9_:.-]{1,80}$/.test(child)) diagnostics.push("code:" + child);
              visit(child, next, depth + 1);
            }
          };
          visit(obj, "", 0);
        } catch (_error) { diagnostics.push("non_json_response"); }
      }
      document.documentElement.setAttribute(attr, JSON.stringify([...new Set(diagnostics)].slice(0, 30)));
    }
    function matches(value, method) {
      try { const url = new URL(value, location.href); return String(method).toUpperCase() === "POST" && (url.hostname === "hh.ru" || url.hostname.endsWith(".hh.ru")) && url.pathname === boundPath; }
      catch (_error) { return false; }
    }
    const originalOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
      if (matches(url, method)) {
        publish(-1, "", "xhr");
        this.addEventListener("loadend", () => {
        let body = "";
        try { if (this.responseType === "" || this.responseType === "text") body = this.responseText; }
        catch (_error) { /* Do not change HH request behavior. */ }
        publish(this.status, body, "xhr");
      }, {once: true});
      }
      return originalOpen.call(this, method, url, ...rest);
    };
    const originalFetch = window.fetch;
    window.fetch = async function(input, init) {
      const url = typeof input === "string" ? input : input && typeof input.url === "string" ? input.url : String(input);
      const method = init && init.method ? init.method : input && input.method ? input.method : "GET";
      const tracked = matches(url, method);
      if (tracked) publish(-1, "", "fetch");
      let response;
      try { response = await originalFetch.call(this, input, init); }
      catch (error) { if (tracked) publish(0, "", "fetch_failed"); throw error; }
      if (matches(url, method)) {
        void response.clone().text().then((body) => publish(response.status, body, "fetch")).catch(() => publish(response.status, "", "fetch"));
      }
      return response;
    };
  })();
}
