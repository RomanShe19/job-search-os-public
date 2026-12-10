// Connected Google Drive host adapter. No credentials, direct HH requests, or
// profile mutation. The caller MUST independently verify local user consent
// before enabling post-confirmation writes. Default is read / HST only.
async function driveSemanticHost({tools, sessionId, rpcDirectory, initialOutput,
  allowedOpps, maxRequests = 30, confirmedWrites = false, approvedTargets = [],
  authorizeConfirmedWrite = null}) {
  const workbook = "EXAMPLE_PIPELINE_SPREADSHEET_ID";
  const logSheet = 1621650586;
  const pipelineSheet = 860219;
  if (!/^[A-Za-z]:[\\/][A-Za-z0-9_./\\-]+$/.test(rpcDirectory) ||
      !Array.isArray(allowedOpps) || !allowedOpps.length || allowedOpps.length > 13 ||
      allowedOpps.some(x => !/^OPP-\d{4,}$/.test(x)) ||
      new Set(allowedOpps).size !== allowedOpps.length ||
      !Number.isInteger(maxRequests) || maxRequests < 1 || maxRequests > 100 ||
      typeof confirmedWrites !== "boolean") throw Error("HOST_SCOPE_INVALID");
  if (confirmedWrites && (
      !Array.isArray(approvedTargets) || approvedTargets.length !== allowedOpps.length ||
      approvedTargets.some((x, i) => !x || x.opportunity_id !== allowedOpps[i] ||
        !/^[1-9][0-9]{5,15}$/.test(x.vacancy_id) ||
        typeof x.company !== "string" || !x.company.trim() ||
        typeof x.vacancy_title !== "string" || !x.vacancy_title.trim()) ||
      new Set(approvedTargets.map(x => x.vacancy_id)).size !== approvedTargets.length)) {
    throw Error("HOST_CONFIRMED_WRITE_AUTHORITY_SCOPE_INVALID");
  }
  // The Boolean is a mode switch, not an authorization. The orchestrating
  // trusted host must supply an independently verified, live callback bound
  // to the Windows user decision AND factual HH confirmation for this SUB.
  // A packet, CLI flag, or this adapter cannot mint that callback.
  if (confirmedWrites && typeof authorizeConfirmedWrite !== "function")
    throw Error("HOST_CONFIRMED_WRITE_TRUSTED_CALLBACK_REQUIRED");
  const verifyWrite = async (phase, target, submissionId, snapshotReference) => {
    // No fallback or implicit truthiness: only literal true grants this step.
    // Evaluate again before Pipeline; approval may have expired/revoked.
    let granted = false;
    try {
      granted = await authorizeConfirmedWrite(Object.freeze({
        phase, opportunity_id: target.opportunity_id,
        vacancy_id: target.vacancy_id,
        company: target.company, vacancy_title: target.vacancy_title,
        submission_id: submissionId, snapshot_reference: snapshotReference
      }));
    } catch (_error) {
      throw Error("HOST_CONFIRMED_WRITE_TRUSTED_CALLBACK_DENIED");
    }
    if (granted !== true)
      throw Error("HOST_CONFIRMED_WRITE_TRUSTED_CALLBACK_DENIED");
  };
  let output = initialOutput;
  let writes = 0;
  let previousSequence = null;
  const appendSeen = new Set();
  const pipelineSeen = new Set();
  const confirmedLog = new Map();
  const read = async (sheet, range, rendering = "FORMATTED_VALUE") => {
    const reader = tools.mcp__codex_apps__google_drive_get_spreadsheet_range ||
      tools.mcp__Google_Drive__get_spreadsheet_range;
    if (typeof reader !== "function") throw Error("HOST_CONNECTOR_UNAVAILABLE");
    const value = await reader({
      spreadsheet_id: workbook, sheet_name: sheet, range, value_render_option: rendering});
    const cells = value.structuredContent?.values ?? value.result?.values ?? [];
    if (value.isError || !Array.isArray(cells) ||
        cells.some(row => !Array.isArray(row))) {
      throw Error("HOST_CONNECTOR_READ_FAILED");
    }
    return cells;
  };
  const writeOnce = async requests => {
    // A provider timeout/error is ambiguous; do NOT repeat it automatically.
    const writer = tools.mcp__codex_apps__google_drive_batch_update_spreadsheet ||
      tools.mcp__Google_Drive__batch_update_spreadsheet;
    if (typeof writer !== "function") throw Error("HOST_CONNECTOR_UNAVAILABLE");
    const response = await writer({spreadsheet_id: workbook, requests});
    const result = response.structuredContent ?? response.result;
    if (response.isError || result?.spreadsheetId !== workbook)
      throw Error("HOST_WRITE_UNCONFIRMED_STOP_NO_RETRY");
    writes++;
    return result;
  };
  const uniqueTarget = async opp => {
    const ids = await read("Pipeline", "Y2:Y996");
    if (ids.filter(x => x[0] === opp).length !== 1)
      throw Error("HOST_OPP_NOT_UNIQUE");
  };
  const pipelineRow = async row => {
    if (!Number.isInteger(row) || row < 1 || row > 995)
      throw Error("HOST_PIPELINE_ROW_OUTSIDE_SCOPE");
    const before = await read("Pipeline", `A${row + 1}:AM${row + 1}`);
    if (before.length !== 1 || before[0].length < 25) throw Error("HOST_PIPELINE_ROW_UNVERIFIED");
    return before[0];
  };
  const assertTarget = (b, row, target) => {
    if (!b || b[24] !== target.opportunity_id ||
        b[1] !== target.company || b[2] !== target.vacancy_title ||
        b[6] !== `https://hh.ru/vacancy/${target.vacancy_id}` ||
        !["", "К отклику"].includes(b[20] || "") || b[21] ||
        ![false, "FALSE", ""].includes(b[38] ?? "") || b[16] !== "Готова") {
      throw Error("HOST_CONFIRMED_TARGET_OR_PIPELINE_DRIFT");
    }
  };
  const assertQ = async row => {
    const formulas = await read("Pipeline", `Q${row + 1}:Q${row + 1}`, "FORMULA");
    const q = formulas[0]?.[0];
    if (typeof q !== "string" || !q.startsWith("=IF(") ||
        !q.includes(`Y${row + 1}`)) throw Error("HOST_Q_FORMULA_UNVERIFIED");
  };
  // Self-contained SHA-256: the trusted host has no Node crypto/HTTP requirement.
  // UTF-8 is derived without TextEncoder so this executes in restricted V8 hosts.
  const sha256 = value => {
    const utf8 = encodeURIComponent(value);
    const bytes = [];
    for (let i = 0; i < utf8.length; i++) {
      if (utf8[i] === "%") {
        bytes.push(parseInt(utf8.slice(i + 1, i + 3), 16));
        i += 2;
      } else bytes.push(utf8.charCodeAt(i));
    }
    const bits = bytes.length * 8;
    bytes.push(0x80);
    while (bytes.length % 64 !== 56) bytes.push(0);
    const hi = Math.floor(bits / 4294967296);
    const lo = bits >>> 0;
    for (const v of [hi, lo]) {
      bytes.push((v >>> 24) & 255, (v >>> 16) & 255, (v >>> 8) & 255, v & 255);
    }
    const k = [
      0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
      0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
      0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
      0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
      0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
      0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
      0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
      0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
    ];
    const h = [0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,
      0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
    const rot = (x, n) => (x >>> n) | (x << (32 - n));
    for (let offset = 0; offset < bytes.length; offset += 64) {
      const w = Array(64);
      for (let j = 0; j < 16; j++) {
        const n = offset + j * 4;
        w[j] = (bytes[n] << 24 | bytes[n+1] << 16 |
          bytes[n+2] << 8 | bytes[n+3]) >>> 0;
      }
      for (let j = 16; j < 64; j++) {
        const x = w[j-15], y = w[j-2];
        const s0 = rot(x,7) ^ rot(x,18) ^ (x >>> 3);
        const s1 = rot(y,17) ^ rot(y,19) ^ (y >>> 10);
        w[j] = (w[j-16] + s0 + w[j-7] + s1) >>> 0;
      }
      let [a,b,c,d,e,f,g,hh] = h;
      for (let j = 0; j < 64; j++) {
        const s1 = rot(e,6) ^ rot(e,11) ^ rot(e,25);
        const ch = (e & f) ^ (~e & g);
        const t1 = (hh + s1 + ch + k[j] + w[j]) >>> 0;
        const s0 = rot(a,2) ^ rot(a,13) ^ rot(a,22);
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const t2 = (s0 + maj) >>> 0;
        hh=g; g=f; f=e; e=(d+t1) >>> 0;
        d=c; c=b; b=a; a=(t1+t2) >>> 0;
      }
      for (const [i,v] of [a,b,c,d,e,f,g,hh].entries()) h[i] = (h[i] + v) >>> 0;
    }
    return h.map(x => x.toString(16).padStart(8,"0")).join("");
  };
  const rowsEqual = (a, b) => Array.isArray(a) && a.length <= 9 &&
    b.every((x, i) => (a[i] ?? "") === x);
  const readMatchingLog = async (opp, sub) => {
    const records = await read("ApplicationLog", "A2:I1000");
    return records.filter(row => row[0] === sub || row[1] === opp);
  };
  const moscowDateSerial = timestamp => {
    const date = new Date(timestamp);
    const fields = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
      timeZone: "Europe/Moscow", year: "numeric", month: "2-digit", day: "2-digit"
    }).formatToParts(date).map(x => [x.type, x.value]));
    return Date.UTC(Number(fields.year), Number(fields.month) - 1,
      Number(fields.day)) / 86400000 + 25569;
  };
  for (let i = 0; i < maxRequests; i++) {
    const matches = [...output.matchAll(/"host_request":\s*(\d+)/g)];
    if (!matches.length) return {sessionId, output, writes, state: "WAIT_OR_FINISHED"};
    const sequence = Number(matches.at(-1)[1]);
    if (!Number.isSafeInteger(sequence) || sequence < 1 ||
        (previousSequence !== null && sequence !== previousSequence + 1))
      throw Error("HOST_SEQUENCE_INVALID_OR_REPLAYED");
    previousSequence = sequence;
    const file = await tools.exec_command({cmd: "if (Test-Path -LiteralPath '" + rpcDirectory +
      "/response-" + sequence + ".json') { throw 'HOST_RESPONSE_EXISTS_NO_REDISPATCH' }\n" +
      "Get-Content -LiteralPath '" + rpcDirectory + "/request-" + sequence + ".json' -Raw",
      max_output_tokens: 6500});
    if (file.exit_code !== 0) throw Error("HOST_REQUEST_FILE_UNAVAILABLE");
    const request = JSON.parse(file.output), args = request.args;
    if (request.host_request !== sequence || args?.spreadsheet_id !== workbook)
      throw Error("HOST_REQUEST_IDENTITY_INVALID");
    let result;
    if (request.operation === "read") {
      const match = /^(Pipeline|ApplicationLog)!([A-Z]{1,2})(\d+):([A-Z]{1,2})(\d+)$/.exec(args.range_a1);
      if (!match || Number(match[3]) < 1 || Number(match[5]) > 1000 ||
          Number(match[5]) < Number(match[3]) ||
          !["FORMATTED_VALUE", "UNFORMATTED_VALUE", "FORMULA"].includes(args.value_render_option))
        throw Error("HOST_READ_OUTSIDE_SCOPE");
      result = await read(match[1], `${match[2]}${match[3]}:${match[4]}${match[5]}`,
        args.value_render_option);
    } else if (request.operation === "batch_update") {
      if (!Array.isArray(args.requests)) throw Error("HOST_WRITE_SHAPE_INVALID");
      const reqs = args.requests;
      if (reqs.length === 3 && reqs.every(x => x?.updateCells)) {
        // Existing PREPARE_ONLY path: only H/S/T, exactly one unsent Pipeline row.
        const cells = reqs.map(x => x.updateCells);
        const row = cells[0]?.start?.rowIndex;
        if (!Number.isInteger(row) || row < 1 || row > 995 ||
            cells.some(c => !c || c.start.sheetId !== pipelineSheet || c.start.rowIndex !== row ||
              ![7, 18, 19].includes(c.start.columnIndex) || c.fields !== "userEnteredValue" ||
              c.rows.length !== 1 || c.rows[0].values.length !== 1) ||
            new Set(cells.map(c => c.start.columnIndex)).size !== 3)
          throw Error("HOST_WRITE_OUTSIDE_HST");
        const payload = column => cells.find(c => c.start.columnIndex === column)
          .rows[0].values[0].userEnteredValue;
        const b = await pipelineRow(row);
        const version = payload(18).stringValue, cover = payload(19).stringValue;
        if (!allowedOpps.includes(b[24]) ||
            !["", "К отклику"].includes(b[20] || "") || b[21] ||
            ![false, "FALSE"].includes(b[38]) || typeof version !== "string" ||
            !version.startsWith("HH_POOL | ") || typeof cover !== "string" || !cover.trim() ||
            (b[18] && b[18] !== version && !version.endsWith(" | prior=" + b[18])) ||
            (b[19] && b[19] !== cover) || !Number.isInteger(payload(7).numberValue))
          throw Error("HOST_PRE_WRITE_IDENTITY_OR_PAYLOAD_DRIFT");
        await uniqueTarget(b[24]);
        const log = await read("ApplicationLog", "A2:B1000");
        if (log.some(x => x.includes(b[24]))) throw Error("HOST_HISTORICAL_OPP");
        result = await writeOnce(reqs);
      } else if (confirmedWrites && reqs.length === 1 && reqs[0]?.appendCells) {
        const append = reqs[0].appendCells;
        if (append.sheetId !== logSheet || append.fields !== "userEnteredValue" ||
            append.rows?.length !== 1 || append.rows[0]?.values?.length !== 9)
          throw Error("HOST_APPLOG_APPEND_SHAPE_INVALID");
        const values = append.rows[0].values.map(cell => cell?.userEnteredValue?.stringValue);
        if (values.some(x => typeof x !== "string"))
          throw Error("HOST_APPLOG_CELL_TYPE_INVALID");
        const [sub, opp, at, channel, ref, cover, extra, basis, supersedes] = values;
        const target = approvedTargets.find(t => t.opportunity_id === opp);
        const date = new Date(at);
        if (!target || !/^SUB-\d{4,}$/.test(sub) ||
            !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z$/.test(at) ||
            !Number.isFinite(date.getTime()) ||
            Math.abs(Date.now() - date.getTime()) > 30 * 60 * 1000 ||
            channel !== "HEADHUNTER" || basis !== "CONFIRMED_EXACT" || supersedes !== "" ||
            !/^resume-snapshot:v2:OPP-\d{4,}:RSNAP2-[a-f0-9]{64}:sha256:[a-f0-9]{64}$/.test(ref) ||
            ref.split(":")[2] !== opp || !cover || cover.length > 4500 ||
            !new RegExp(`^vacancy_id=${target.vacancy_id}; cover_sha256=sha256:[a-f0-9]{64}; no_retry=true$`).test(extra) ||
            extra.split("; ")[1] !== `cover_sha256=sha256:${sha256(cover)}` ||
            appendSeen.has(opp) || confirmedLog.has(opp))
          throw Error("HOST_APPLOG_CANONICAL_OR_AUTHORITY_REJECTED");
        // The caller has already checked the real v2 resolver and complete
        // canonical row; this host independently enforces identity and order.
        const ids = await read("Pipeline", "Y2:Y996");
        const matchingRows = ids.flatMap((r, index) => r[0] === opp ? [index + 1] : []);
        if (matchingRows.length !== 1) throw Error("HOST_OPP_NOT_UNIQUE");
        const row = matchingRows[0];
        const b = await pipelineRow(row);
        assertTarget(b, row, target);
        if (b[19] !== cover) throw Error("HOST_APPLOG_COVER_NOT_PREPARED");
        await assertQ(row);
        if ((await readMatchingLog(opp, sub)).length !== 0)
          throw Error("HOST_APPLOG_HISTORICAL_DUPLICATE");
        // A live host-owned authority and HH receipt must authorize this exact
        // SUB and phase; plain confirmedWrites=true can never grant a write.
        await verifyWrite("APPLOG_APPEND", target, sub, ref);
        // Intent is consumed BEFORE the externally observable write attempt.
        appendSeen.add(opp);
        result = await writeOnce(reqs);
        const actual = await readMatchingLog(opp, sub);
        if (actual.length !== 1 || !rowsEqual(actual[0], values))
          throw Error("HOST_APPLOG_READBACK_UNVERIFIED_STOP_NO_RETRY");
        confirmedLog.set(opp, {sub, target, row, values});
      } else if (confirmedWrites && reqs.length === 1 && reqs[0]?.updateCells) {
        const update = reqs[0].updateCells;
        const row = update.start?.rowIndex;
        const cells = update.rows?.[0]?.values;
        if (!Number.isInteger(row) || row < 1 || row > 995 ||
            update.start?.sheetId !== pipelineSheet ||
            update.start?.columnIndex !== 20 || update.fields !== "userEnteredValue" ||
            update.rows?.length !== 1 || cells?.length !== 3)
          throw Error("HOST_SENT_WRITE_SHAPE_INVALID");
        const stage = cells[0]?.userEnteredValue?.stringValue;
        const serial = cells[1]?.userEnteredValue?.numberValue;
        const nextAction = cells[2]?.userEnteredValue?.stringValue;
        const matched = [...confirmedLog.entries()].filter(([, item]) => item.row === row);
        if (matched.length !== 1 || pipelineSeen.has(matched[0][0]))
          throw Error("HOST_SENT_REQUIRES_SAME_SESSION_LOG_READBACK");
        const [opp, receipt] = matched[0];
        if (stage !== "Отклик отправлен" ||
            serial !== moscowDateSerial(receipt.values[2]) ||
            nextAction !== `Ожидать ответа работодателя (HH ${receipt.sub})`)
          throw Error("HOST_SENT_PAYLOAD_INVALID");
        const b = await pipelineRow(row);
        assertTarget(b, row, receipt.target);
        await assertQ(row);
        await uniqueTarget(opp);
        const actual = await readMatchingLog(opp, receipt.sub);
        if (actual.length !== 1 || !rowsEqual(actual[0], receipt.values))
          throw Error("HOST_SENT_LOG_CHANGED");
        await verifyWrite("PIPELINE_SENT", receipt.target, receipt.sub, receipt.values[4]);
        pipelineSeen.add(opp); // Never retry an ambiguous write.
        result = await writeOnce(reqs);
        const verify = await pipelineRow(row);
        const dateSerial = await read("Pipeline", `V${row + 1}:V${row + 1}`, "UNFORMATTED_VALUE");
        if (verify[20] !== stage || verify[22] !== nextAction ||
            dateSerial.length !== 1 || dateSerial[0][0] !== serial)
          throw Error("HOST_SENT_READBACK_UNVERIFIED_STOP_NO_RETRY");
        // Q is formula-owned and must stay intact after the U/V/W write.
        await assertQ(row);
      } else throw Error("HOST_OPERATION_FORBIDDEN");
    } else throw Error("HOST_OPERATION_FORBIDDEN");
    const responseText = JSON.stringify({host_response: sequence, ok: true, result});
    const written = await tools.apply_patch("*** Begin Patch\n*** Add File: " + rpcDirectory +
      "/response-" + sequence + ".json\n+" + responseText + "\n*** End Patch");
    if (written?.isError) throw Error("HOST_RESPONSE_FILE_FAILED");
    const next = await tools.write_stdin({session_id: sessionId,
      chars: String(sequence) + "\n", yield_time_ms: 1000, max_output_tokens: 1500});
    output = next.output;
    if (next.exit_code !== undefined) {
      if (next.exit_code !== 0) throw Error("HOST_CHILD_PROCESS_FAILED_STOP");
      return {sessionId, output, writes, state: "FINISHED", exitCode: 0};
    }
  }
  return {sessionId, output, writes, state: "BOUNDED_YIELD"};
}
