"use strict";

// Purpose-bound edits of the single newly created Issue #130 canonical object.
async function writeIssue130CanonicalTitle(title) {
  const path = location.pathname;
  const match = /^\/resume\/edit\/([A-Za-z0-9_-]{8,128})\/position$/.exec(path);
  if (location.origin !== "https://hh.ru" || !match || await sha256Ref(match[1]) !== "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b" || title !== "Delivery Manager — master") throw new Error("APP_CANONICAL_TITLE_AUTHORITY_INVALID");
  const inputs=Array.from(document.querySelectorAll('input[data-qa="resume-edit-title-suggest"]')).filter(visible);
  const saves=Array.from(document.querySelectorAll('button[data-qa="resume-partial-edit-save"]')).filter(visible);
  if(inputs.length !== 1 || saves.length !== 1 || saves[0].disabled) throw new Error("APP_CANONICAL_TITLE_FORM_UNPROVEN");
  setNativeTextValue(inputs[0], title);
  await sleep(400);
  if(inputs[0].value !== title) throw new Error("APP_CANONICAL_TITLE_VALUE_DRIFT");
  saves[0].click();
  await sleep(1500);
  return {action:"resume_create_inspected", state:"RESUME_CREATE_INSPECTED", route:location.pathname.replaceAll(match[1],"{canonical_resume}"), navigation_query_mode:"CANONICAL_NO_QUERY", navigation_query_keys:[], validation_messages:Array.from(document.querySelectorAll('[data-qa="form-helper-error"]')).filter(visible).map(el => (el.innerText || "").trim().slice(0,500)).slice(0,12), form_count:0, forms:[], control_names:[], relevant_data_qa_tokens:[], headings:resumeCreateHeadings(document.body), all_data_qa_tokens:resumeCreateQaTokens(document.body).filter(value => !/resume-card-link-/.test(value)), interactive_controls:resumeCreateInteractiveControls(document.body).filter(item => ["resume-edit-title-suggest","resume-partial-edit-save"].includes(item.data_qa))};
}


async function writeIssue130Opp0119Title(title, targetFingerprint) {
  const exactTitle = "Руководитель ит-проектов (реферальная программа)";
  const canonicalFingerprint = "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b";
  const legacyFingerprint = "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62";
  const path = location.pathname;
  const match = /^\/resume\/edit\/([A-Za-z0-9_-]{8,128})\/position$/.exec(path);
  if (
    location.origin !== "https://hh.ru" ||
    !match ||
    !/^sha256:[a-f0-9]{64}$/.test(targetFingerprint || "") ||
    targetFingerprint === canonicalFingerprint ||
    targetFingerprint === legacyFingerprint ||
    await sha256Ref(match[1]) !== targetFingerprint ||
    title !== exactTitle
  ) throw new Error("APP_OPP0119_TITLE_AUTHORITY_INVALID");
  const inputs=Array.from(document.querySelectorAll('input[data-qa="resume-edit-title-suggest"]')).filter(visible);
  const saves=Array.from(document.querySelectorAll('button[data-qa="resume-partial-edit-save"]')).filter(visible);
  if(inputs.length !== 1 || saves.length !== 1 || saves[0].disabled) throw new Error("APP_OPP0119_TITLE_FORM_UNPROVEN");
  setNativeTextValue(inputs[0], title);
  await sleep(400);
  if(inputs[0].value !== title) throw new Error("APP_OPP0119_TITLE_VALUE_DRIFT");
  saves[0].click();
  await sleep(1500);
  return {action:"resume_create_inspected", state:"RESUME_CREATE_INSPECTED", route:location.pathname.replaceAll(match[1],"{opp0119_fork}"), navigation_query_mode:"CANONICAL_NO_QUERY", navigation_query_keys:[], validation_messages:Array.from(document.querySelectorAll('[data-qa="form-helper-error"]')).filter(visible).map(el => (el.innerText || "").trim().slice(0,500)).slice(0,12), form_count:0, forms:[], control_names:[], relevant_data_qa_tokens:[], headings:resumeCreateHeadings(document.body), all_data_qa_tokens:resumeCreateQaTokens(document.body).filter(value => !/resume-card-link-/.test(value)), interactive_controls:resumeCreateInteractiveControls(document.body).filter(item => ["resume-edit-title-suggest","resume-partial-edit-save"].includes(item.data_qa))};
}

async function writeBatchExactTitle(title, targetFingerprint) {
  const canonical = "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b";
  const legacy = "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62";
  const match = /^\/resume\/edit\/([A-Za-z0-9_-]{8,128})\/position$/.exec(location.pathname);
  if (location.origin !== "https://hh.ru" || location.search ||
      !match || !/^sha256:[a-f0-9]{64}$/.test(targetFingerprint || "") ||
      targetFingerprint === canonical || targetFingerprint === legacy ||
      await sha256Ref(match[1]) !== targetFingerprint ||
      typeof title !== "string" || !title.trim() || title.length > 120 ||
      title !== title.replaceAll("\u00a0", " ").trim())
    throw new Error("APP_BATCH_TITLE_AUTHORITY_INVALID");
  const inputs=Array.from(document.querySelectorAll('input[data-qa="resume-edit-title-suggest"]')).filter(visible);
  const saves=Array.from(document.querySelectorAll('button[data-qa="resume-partial-edit-save"]')).filter(visible);
  if (inputs.length !== 1 || saves.length !== 1 || saves[0].disabled)
    throw new Error("APP_BATCH_TITLE_FORM_UNPROVEN");
  setNativeTextValue(inputs[0],title);
  await sleep(400);
  if (inputs[0].value !== title) throw new Error("APP_BATCH_TITLE_VALUE_DRIFT");
  saves[0].click();
  await sleep(1500);
  return {action:"resume_create_inspected",state:"RESUME_CREATE_INSPECTED",
    route:location.pathname.replaceAll(match[1],"{batch_fork}"),
    navigation_query_mode:"CANONICAL_NO_QUERY",navigation_query_keys:[],
    validation_messages:Array.from(document.querySelectorAll('[data-qa="form-helper-error"]')).filter(visible).map(el=>(el.innerText||"").trim().slice(0,500)).slice(0,12),
    form_count:0,forms:[],control_names:[],relevant_data_qa_tokens:[],
    headings:resumeCreateHeadings(document.body),
    all_data_qa_tokens:resumeCreateQaTokens(document.body).filter(value=>!/resume-card-link-/.test(value)),
    interactive_controls:resumeCreateInteractiveControls(document.body).filter(item=>["resume-edit-title-suggest","resume-partial-edit-save"].includes(item.data_qa))};
}

async function advanceIssue130VerifiedDraft(operation, batchFingerprint = null, batchTitle = null) {
  const u = new URL(location.href), id = u.searchParams.get("resume");
  const isBatch = ["BATCH_INSPECT_FORK","BATCH_ADVANCE_FORK"].includes(operation);
  const isFork = operation.endsWith("_FORK");
  const expectedFingerprint = isBatch ? batchFingerprint : isFork ? "sha256:ba55b1566d73e2aef4d192c2fba707464021ee72af5d7d64c67d60464567c442" : "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b";
  const expectedTitle = isBatch ? batchTitle : isFork ? "Руководитель ит-проектов (реферальная программа)" : "Delivery Manager — master";
  if (u.origin !== "https://hh.ru" || !id ||
      (isBatch && (!/^sha256:[a-f0-9]{64}$/.test(batchFingerprint || "") ||
         ["sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b",
          "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62"].includes(batchFingerprint) ||
         typeof batchTitle !== "string" || !batchTitle.trim() || batchTitle.length > 120 ||
         batchTitle !== batchTitle.replaceAll("\u00a0", " ").trim())) ||
      await sha256Ref(id) !== expectedFingerprint ||
      !["INSPECT","ADVANCE","INSPECT_FORK","ADVANCE_FORK","BATCH_INSPECT_FORK","BATCH_ADVANCE_FORK"].includes(operation))
    throw new Error("APP_CANONICAL_DRAFT_AUTHORITY_INVALID");
  const select = Array.from(document.querySelectorAll('[data-qa="resume-profile-card-select-job"]')).filter(visible);
  if (select.length === 1) {select[0].click(); await sleep(500);}
  if (operation.startsWith("ADVANCE") || operation === "BATCH_ADVANCE_FORK") {
    if (location.pathname !== "/profile/resume/professional_role") throw new Error("APP_CANONICAL_DRAFT_STEP_UNPROVEN");
    let titleReady = false;
    for (let attempt = 0; attempt < 40; attempt++) {
      const chosen = Array.from(document.querySelectorAll('input[data-qa="resume-profile-position-chip-popular"]')).filter(node => node.checked);
      const input = document.querySelector('input[data-qa="resume-profile-position-input"]');
      if ((chosen.length === 1 && chosen[0].value === expectedTitle && (!input || !input.value)) || (chosen.length === 0 && input && input.value === expectedTitle)) { titleReady = true; break; }
      await sleep(100);
    }
    if (!titleReady) throw new Error("APP_CANONICAL_EXISTING_TITLE_UNPROVEN");
    const next = Array.from(document.querySelectorAll('button[data-qa="resume-profile-next-screen"]')).filter(node => visible(node) && !node.disabled);
    if (next.length !== 1) throw new Error("APP_CANONICAL_NEXT_UNPROVEN");
    next[0].click();
    await sleep(800);
    const work = Array.from(document.querySelectorAll('textarea[data-qa="resume-profile-work-important-input"]')).filter(visible);
    const workNext = Array.from(document.querySelectorAll('button[data-qa="resume-profile-work-important-submit"]')).filter(node => visible(node) && !node.disabled);
    if (work.length === 1 && workNext.length === 1) {
      if (work[0].value.trim()) throw new Error("APP_CANONICAL_UNSUPPORTED_PREFERENCE_TEXT");
      workNext[0].click();
      await sleep(1500);
    }
  }
  const controls = resumeCreateInteractiveControls(document.body).map(item => {
    if (item.tag === "input" && item.data_qa) {
      const node = document.querySelector('[data-qa="'+item.data_qa+'"]');
      if (node && !["password","hidden"].includes(node.type)) return {...item,text:"VALUE:"+node.value+";CHECKED:"+node.checked};
    }
    return item;
  });
  return {action:"resume_create_inspected", state:"RESUME_CREATE_INSPECTED", route:location.pathname, navigation_query_mode:"CANONICAL_QUERY_VARIANT", navigation_query_keys:Array.from(u.searchParams.keys()), form_count:0,forms:[],control_names:[], relevant_data_qa_tokens:[], headings:resumeCreateHeadings(document.body), all_data_qa_tokens:resumeCreateQaTokens(document.body), interactive_controls:controls};
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message.type === "jsos-issue130-verified-draft") {
    advanceIssue130VerifiedDraft(message.operation).then(sendResponse).catch(error => sendResponse({action:"rejected", error_code:safeCode(error.message)}));
    return true;
  }
  if (message.type === "jsos-batch-verified-draft") {
    advanceIssue130VerifiedDraft(message.operation,message.targetFingerprint,message.expectedTitle).then(sendResponse).catch(error => sendResponse({action:"rejected", error_code:safeCode(error.message)}));
    return true;
  }
  if (message.type === "jsos-issue130-canonical-title") {
    writeIssue130CanonicalTitle(message.title).then(sendResponse).catch(error => sendResponse({action:"rejected", error_code:safeCode(error.message)}));
    return true;
  }
  if (message.type === "jsos-issue130-opp0119-title") {
    writeIssue130Opp0119Title(message.title, message.targetFingerprint).then(sendResponse).catch(error => sendResponse({action:"rejected", error_code:safeCode(error.message)}));
    return true;
  }
  if (message.type === "jsos-batch-exact-title") {
    writeBatchExactTitle(message.title, message.targetFingerprint).then(sendResponse).catch(error => sendResponse({action:"rejected", error_code:safeCode(error.message)}));
    return true;
  }
  return false;
});
