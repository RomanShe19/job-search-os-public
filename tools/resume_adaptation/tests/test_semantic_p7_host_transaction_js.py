"""Adversarial production JS host transaction tests; fake connector, zero HH sends."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("defect", [
    "none", "first_party", "default_deny", "no_log", "bad_basis", "wrong_scope",
    "wrong_cover", "historical", "bad_q", "bad_ref", "readback_drift",
    "wrong_serial", "duplicate_append", "wrong_vacancy", "bad_sent_row",
    "missing_gate", "denied_append", "denied_pipeline", "gate_exception",
    "append_ambiguous", "pipeline_ambiguous", "pipeline_readback_drift",
    "cover_hash_tampered", "unicode_cover", "q_formula_corrupted_after_sent",
    "replayed_host_sequence", "child_process_nonzero",
])
def test_real_connected_host_log_first_guards(defect):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node required")
    source = (Path(__file__).resolve().parents[1] / "scripts" /
              "semantic_connected_host_pump.js").read_text(encoding="utf-8")
    fixture = r'''
const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const workbook = "EXAMPLE_PIPELINE_SPREADSHEET_ID";
const opp = "OPP-0099", sub = "SUB-0099", vacancy_id = "123456789";
const target = {opportunity_id:opp, vacancy_id, company:"Synthetic Corp",
                vacancy_title:"Synthetic Project Manager"};
const cover = DEFECT === "unicode_cover" ?
 "Здравствуйте!\n\nПроверка SHA-256 письма.\n\nС уважением." :
 "Synthetic approved and reviewed cover.";
const ref = `resume-snapshot:v2:${opp}:RSNAP2-${"a".repeat(64)}:sha256:${"b".repeat(64)}`;
const now = new Date().toISOString();
const digest = createHash("sha256").update(cover, "utf8").digest("hex");
const extra = `vacancy_id=${vacancy_id}; cover_sha256=sha256:${
 DEFECT === "cover_hash_tampered" ? "d".repeat(64) : digest}; no_retry=true`;
const logRecord = [sub, opp, now, "HEADHUNTER", ref, cover, extra, "CONFIRMED_EXACT", ""];
if (DEFECT === "bad_basis") logRecord[7] = "HH_AUTHENTICATED_CONFIRMED";
if (DEFECT === "wrong_scope") logRecord[1] = "OPP-0800";
if (DEFECT === "bad_ref") logRecord[4] = ref.replace(opp, "OPP-0800");
const data = Array(39).fill("");
data[1] = target.company; data[2] = target.vacancy_title;
data[6] = "https://hh.ru/vacancy/" + vacancy_id;
if (DEFECT === "wrong_vacancy") data[6] = "https://hh.ru/vacancy/100000000";
data[16] = "Готова"; data[19] = DEFECT === "wrong_cover" ? "unrelated" : cover;
data[20] = "К отклику"; data[24] = opp; data[38] = "FALSE";
const items = Array.from({length:156}, (_, i) => i === 155 ? [opp] : []);
const dateFields = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
 timeZone:"Europe/Moscow", year:"numeric", month:"2-digit", day:"2-digit"
}).formatToParts(new Date(now)).map(x=>[x.type,x.value]));
const serial = Date.UTC(Number(dateFields.year), Number(dateFields.month)-1,
 Number(dateFields.day)) / 86400000 + 25569;
const append = {appendCells:{sheetId:1621650586,
 rows:[{values:logRecord.map(x=>({userEnteredValue:{stringValue:x}}))}],
 fields:"userEnteredValue"}};
const sent = {updateCells:{start:{sheetId:860219,rowIndex:156,
 columnIndex:20},rows:[{values:[
 {userEnteredValue:{stringValue:"Отклик отправлен"}},
 {userEnteredValue:{numberValue: DEFECT === "wrong_serial" ? serial-1 : serial}},
 {userEnteredValue:{stringValue:`Ожидать ответа работодателя (HH ${sub})`}}
 ]}],fields:"userEnteredValue"}};
if (DEFECT === "bad_sent_row") sent.updateCells.start.rowIndex = 155;
const request = (sequence, req) => ({host_request:sequence,
 operation:"batch_update", args:{spreadsheet_id:workbook,requests:[req]}});
let requests = DEFECT === "no_log" ? [request(1,sent)] :
 DEFECT === "duplicate_append" ? [request(1,append),request(2,append)] :
 [request(1,append),request(2,sent)];
let writes = 0, acknowledgements = 0, gateCalls = [], appLog = DEFECT === "historical" ?
  [["SUB-0001",opp]] : [];
const tools = {
 exec_command: async ({cmd}) => {
  const match = /request-(\d+)\.json/.exec(cmd);
  assert.ok(match);
  const idx = Number(match[1]);
  return {exit_code:0,output:JSON.stringify(requests[idx-1])};
 },
 mcp__codex_apps__google_drive_get_spreadsheet_range: async ({sheet_name,range,value_render_option}) => {
  let values = [];
  if (sheet_name === "Pipeline" && range === "Y2:Y996") values = items;
  else if (sheet_name === "Pipeline" && range === "A157:AM157") values = [data];
  else if (sheet_name === "Pipeline" && range === "A156:AM156") values = [data];
  else if (sheet_name === "Pipeline" && range === "Q157:Q157") values =
    [[DEFECT === "bad_q" ||
      (DEFECT === "q_formula_corrupted_after_sent" && writes === 2) ?
      "=SUM(1,2)" : '=IF(Y157="","","Готова")']];
  else if (sheet_name === "Pipeline" && range === "V157:V157" &&
           value_render_option === "UNFORMATTED_VALUE") values = [[data[21]]];
  else if (sheet_name === "ApplicationLog" && range === "A2:I1000") values = appLog;
  else throw Error("Unexpected read " + sheet_name + "!" + range);
  return {structuredContent:{values}};
 },
 mcp__codex_apps__google_drive_batch_update_spreadsheet: async ({requests:r}) => {
  writes++;
  if (DEFECT === "append_ambiguous" && r[0].appendCells)
   throw Error("provider timed out after dispatch");
  if (DEFECT === "pipeline_ambiguous" && r[0].updateCells)
   throw Error("provider timed out after dispatch");
  if (r[0].appendCells) {
   appLog = [logRecord.slice(0,8)]; // Google Sheets may trim trailing I="".
   if (DEFECT === "readback_drift") appLog[0][5] = "other cover";
  } else if (r[0].updateCells) {
   data[20] = "Отклик отправлен";
   data[21] = serial; data[22] = DEFECT === "pipeline_readback_drift" ?
    "DRIFTED" : `Ожидать ответа работодателя (HH ${sub})`;
  }
  return {structuredContent:{spreadsheetId:workbook}};
 },
 apply_patch: async () => {acknowledgements++;return {};},
 write_stdin: async () => {
  if (DEFECT === "child_process_nonzero")
   return {output:"FAILED",exit_code:1};
  if (acknowledgements < requests.length) {
   return {output:JSON.stringify({host_request:DEFECT === "replayed_host_sequence" ?
      1 : acknowledgements+1})};
  }
  return {output:"FINISHED",exit_code:0};
 }
};
if (DEFECT === "first_party") {
 const oldReader = tools.mcp__codex_apps__google_drive_get_spreadsheet_range;
 const oldWriter = tools.mcp__codex_apps__google_drive_batch_update_spreadsheet;
 tools.mcp__Google_Drive__get_spreadsheet_range = async args =>
  ({result:(await oldReader(args)).structuredContent});
 tools.mcp__Google_Drive__batch_update_spreadsheet = async args =>
  ({result:(await oldWriter(args)).structuredContent});
 delete tools.mcp__codex_apps__google_drive_get_spreadsheet_range;
 delete tools.mcp__codex_apps__google_drive_batch_update_spreadsheet;
}
(async () => {
 const execute = () => driveSemanticHost({tools,sessionId:1,
  rpcDirectory:"C:/private/p7", initialOutput:'{"host_request":1}',
  allowedOpps:[opp], confirmedWrites: DEFECT !== "default_deny",
  approvedTargets:[target],
  authorizeConfirmedWrite: DEFECT === "missing_gate" ? null : async claim => {
   gateCalls.push(claim);
   assert.equal(claim.opportunity_id,opp);
   assert.equal(claim.vacancy_id,vacancy_id);
   assert.equal(claim.submission_id,sub);
   assert.equal(claim.snapshot_reference,ref);
   if (DEFECT === "gate_exception") throw Error("revoked");
   if (DEFECT === "denied_append" && claim.phase === "APPLOG_APPEND") return false;
   if (DEFECT === "denied_pipeline" && claim.phase === "PIPELINE_SENT") return false;
   return true;
  }});
 if (DEFECT === "none" || DEFECT === "first_party" ||
     DEFECT === "unicode_cover") {
  const result = await execute();
  assert.equal(result.state,"FINISHED");
  assert.equal(result.writes,2);
  assert.equal(writes,2);
  assert.equal(acknowledgements,2);
  assert.deepEqual(gateCalls.map(x => x.phase),["APPLOG_APPEND","PIPELINE_SENT"]);
 } else {
  await assert.rejects(execute());
  const prewrite = ["default_deny","no_log","bad_basis","wrong_scope","wrong_cover",
    "historical","bad_q","bad_ref","wrong_vacancy", "missing_gate",
    "denied_append", "gate_exception", "cover_hash_tampered"];
  if (prewrite.includes(DEFECT)) assert.equal(writes,0);
  if (["readback_drift","wrong_serial","bad_sent_row","duplicate_append",
       "denied_pipeline","append_ambiguous","replayed_host_sequence",
       "child_process_nonzero"].includes(DEFECT))
   assert.equal(writes,1); // at most one append; no Pipeline attempt
  if (["pipeline_ambiguous","pipeline_readback_drift",
       "q_formula_corrupted_after_sent"].includes(DEFECT))
   assert.equal(writes,2); // one append and one sent write, no retries
 }
})().catch(e => {console.error(e);process.exitCode=1});
'''
    result = subprocess.run([node, "-e", "const DEFECT=" + repr(defect) + ";\n" +
                             source + fixture], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_existing_prepare_only_hst_unchanged():
    """Existing three-cell prepare path remains permitted without submit consent."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required")
    source = (Path(__file__).resolve().parents[1] / "scripts" /
              "semantic_connected_host_pump.js").read_text(encoding="utf-8")
    code = r'''
const assert = require("node:assert/strict");
const workbook = "EXAMPLE_PIPELINE_SPREADSHEET_ID";
const row = Array(39).fill("");
row[24] = "OPP-0099"; row[20] = "К отклику"; row[38] = "FALSE";
const requests = [7,18,19].map(column => ({updateCells:{
 start:{sheetId:860219,rowIndex:156,columnIndex:column},
 rows:[{values:[{userEnteredValue:column === 7 ? {numberValue:46308} :
  {stringValue:column === 18 ? "HH_POOL | test" : "Synthetic approved cover"}}]}],
 fields:"userEnteredValue"}}));
let writes = 0;
const tools = {
 exec_command: async () => ({exit_code:0,output:JSON.stringify({host_request:1,
  operation:"batch_update",args:{spreadsheet_id:workbook,requests}})}),
 mcp__codex_apps__google_drive_get_spreadsheet_range: async ({sheet_name,range}) => {
  let values=[];
  if (sheet_name === "Pipeline" && range === "A157:AM157") values=[row];
  else if (sheet_name === "Pipeline" && range === "Y2:Y996")
   values=[...Array(155).fill([]),["OPP-0099"]];
  else if (sheet_name === "ApplicationLog" && range === "A2:B1000") values=[];
  else throw Error("Unexpected read");
  return {structuredContent:{values}};
 },
 mcp__codex_apps__google_drive_batch_update_spreadsheet: async () => {
  writes++;return {structuredContent:{spreadsheetId:workbook}};
 },
 apply_patch: async () => ({}),
 write_stdin: async () => ({output:"ok",exit_code:0}),
};
(async()=>{
 const result=await driveSemanticHost({tools,sessionId:1,rpcDirectory:"C:/private/test",
  initialOutput:'{"host_request":1}',allowedOpps:["OPP-0099"]});
 assert.equal(result.writes,1);assert.equal(writes,1);
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run([node, "-e", source + code], capture_output=True,
                            text=True, timeout=10)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("defect", [
    "none", "bad_ack", "append_ambiguous", "log_readback_drift",
])
def test_real_python_stdio_file_rpc_through_js_host(tmp_path, defect):
    """Python production StdioSheetsPort ↔ JS pump ↔ synthetic connector.

    Tests the real request/response file protocol and ACK path. Never connects
    to HH or production Sheets. Consent callback is synthetic, not authority.
    """
    import os
    import sys

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node required")
    tools_dir = Path(__file__).resolve().parents[1]
    host_source = (tools_dir / "scripts" / "semantic_connected_host_pump.js").read_text(
        encoding="utf-8"
    )
    port_source = tools_dir / "src" / "resume_adaptation" / "connected_sheets_stdio.py"
    if not port_source.exists():
        pytest.skip("Source-only overlay fixture has no original repository port")

    # Load the REAL StdioSheetsPort source in a separate Python process, with
    # only its two unrelated imports stubbed so native transport stays intact.
    worker = r'''
import importlib.util, json, sys, types, hashlib
from pathlib import Path
from datetime import datetime, timezone, date
from zoneinfo import ZoneInfo
pkg = types.ModuleType("p7isolated")
pkg.__path__ = []
sys.modules["p7isolated"] = pkg
b = types.ModuleType("p7isolated.batch_execution")
b.BatchSystemicStop = type("BatchSystemicStop", (RuntimeError,), {})
sys.modules[b.__name__] = b
s = types.ModuleType("p7isolated.semantic_sheets_host")
s.SPREADSHEET_ID = "EXAMPLE_PIPELINE_SPREADSHEET_ID"
sys.modules[s.__name__] = s
spec = importlib.util.spec_from_file_location("p7isolated.connected_sheets_stdio", sys.argv[2])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
port = module.StdioSheetsPort(sys.stdin, sys.stdout, directory=Path(sys.argv[1]))
id = s.SPREADSHEET_ID
cover = "Здравствуйте!\n\nТестовое письмо.\n\nС уважением."
opp, sub, vacancy = "OPP-0099", "SUB-0099", "123456789"
ref = "resume-snapshot:v2:OPP-0099:RSNAP2-" + "a" * 64 + ":sha256:" + "b" * 64
at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
hashval = hashlib.sha256(cover.encode("utf-8")).hexdigest()
values = (sub, opp, at, "HEADHUNTER", ref, cover,
          f"vacancy_id={vacancy}; cover_sha256=sha256:{hashval}; no_retry=true",
          "CONFIRMED_EXACT", "")
assert port.read(spreadsheet_id=id, range_a1="Pipeline!Y2:Y996",
                 value_render_option="FORMATTED_VALUE")[155] == [opp]
assert port.read(spreadsheet_id=id, range_a1="ApplicationLog!A2:I1000",
                 value_render_option="FORMATTED_VALUE") == []
port.batch_update(spreadsheet_id=id, requests=[{"appendCells":{
    "sheetId": 1621650586,
    "rows": [{"values": [{"userEnteredValue":{"stringValue":x}} for x in values]}],
    "fields": "userEnteredValue"}}])
log = port.read(spreadsheet_id=id, range_a1="ApplicationLog!A2:I1000",
                value_render_option="FORMATTED_VALUE")
assert tuple(log[0]) == values[:8] or tuple(log[0]) == values
serial = (datetime.fromisoformat(at.replace("Z", "+00:00"))
          .astimezone(ZoneInfo("Europe/Moscow")).date() - date(1899, 12, 30)).days
port.batch_update(spreadsheet_id=id, requests=[{"updateCells":{
    "start": {"sheetId": 860219, "rowIndex": 156, "columnIndex": 20},
    "rows": [{"values": [
        {"userEnteredValue": {"stringValue": "Отклик отправлен"}},
        {"userEnteredValue": {"numberValue": serial}},
        {"userEnteredValue": {"stringValue":f"Ожидать ответа работодателя (HH {sub})"}}
    ]}], "fields": "userEnteredValue"}}])
row = port.read(spreadsheet_id=id, range_a1="Pipeline!A157:AM157",
                value_render_option="FORMATTED_VALUE")[0]
assert row[20] == "Отклик отправлен"
assert row[22] == f"Ожидать ответа работодателя (HH {sub})"
assert port.confirmed_batch_updates == 2
print("REAL_STDIO_FILE_RPC_TWO_WRITES_PASS", flush=True)
'''
    # Only the fake connector is permitted: no Google Drive tool, no HH module.
    runner = r'''
const assert = require("node:assert/strict");
const fs = require("node:fs");
const cp = require("node:child_process");
const readline = require("node:readline");
const path = require("node:path");
const workbook = "EXAMPLE_PIPELINE_SPREADSHEET_ID";
const opp = "OPP-0099", sub = "SUB-0099", vacancy = "123456789";
const target = {opportunity_id:opp, vacancy_id:vacancy,
 company:"Synthetic Corp", vacancy_title:"Synthetic Project Manager"};
const cover = "Здравствуйте!\n\nТестовое письмо.\n\nС уважением.";
const ref = `resume-snapshot:v2:${opp}:RSNAP2-${"a".repeat(64)}:sha256:${"b".repeat(64)}`;
const dir = process.env.P7_TEST_RPC_DIR;
const DEFECT = process.env.P7_TEST_DEFECT;
const python = process.env.P7_TEST_PYTHON;
const child = cp.spawn(python,["-c",process.env.P7_TEST_WORKER,dir,
 process.env.P7_TEST_PORT_SOURCE],{stdio:["pipe","pipe","pipe"]});
let stderr="", output=[], summary=[];
child.stderr.setEncoding("utf8");
child.stderr.on("data", part=>stderr+=part);
let queued=[], readers=[], ended=false;
readline.createInterface({input:child.stdout}).on("line", line => {
 if (readers.length) readers.shift()(line); else queued.push(line);
});
child.on("exit",()=>{
 ended=true;while(readers.length)readers.shift()(null);
});
async function nextLine() {
 if (queued.length) return queued.shift();
 if (ended) return null;
 return await new Promise(resolve=>readers.push(resolve));
}
const row=Array(39).fill("");
row[1]=target.company; row[2]=target.vacancy_title;
row[6]="https://hh.ru/vacancy/"+vacancy;
row[16]="Готова";row[19]=cover;row[20]="К отклику";
row[24]=opp;row[38]="FALSE";
const list=Array.from({length:156},(_,i)=>i===155?[opp]:[]);
let appLog=[],writes=0,gates=[];
const tools={
 exec_command:async ({cmd})=>{
  const match=/request-(\d+)\.json/.exec(cmd);
  assert.ok(match);const seq=Number(match[1]);
  return {exit_code:0,output:fs.readFileSync(path.join(dir,`request-${seq}.json`),"utf8")};
 },
 mcp__Google_Drive__get_spreadsheet_range:async ({sheet_name,range,value_render_option})=>{
  let values=[];
  if(sheet_name==="Pipeline"&&range==="Y2:Y996")values=list;
  else if(sheet_name==="Pipeline"&&range==="A157:AM157")values=[row];
  else if(sheet_name==="Pipeline"&&range==="Q157:Q157")values=[['=IF(Y157="","","Готова")']];
  else if(sheet_name==="Pipeline"&&range==="V157:V157"&&value_render_option==="UNFORMATTED_VALUE")values=[[row[21]]];
  else if(sheet_name==="ApplicationLog"&&range==="A2:I1000")values=appLog;
  else throw Error("UNEXPECTED_RANGE:"+sheet_name+"!"+range);
  return {result:{values}};
 },
 mcp__Google_Drive__batch_update_spreadsheet:async ({requests})=>{
  writes++;
  if(requests[0].appendCells){
   if (DEFECT === "append_ambiguous") throw Error("synthetic provider ambiguous");
   appLog=[requests[0].appendCells.rows[0].values.map(x=>x.userEnteredValue.stringValue).slice(0,8)];
   if (DEFECT === "log_readback_drift") appLog[0][5]="DRIFT";
  }else if(requests[0].updateCells){
   const c=requests[0].updateCells.rows[0].values;
   row[20]=c[0].userEnteredValue.stringValue;
   row[21]=c[1].userEnteredValue.numberValue;
   row[22]=c[2].userEnteredValue.stringValue;
  }else throw Error("UNEXPECTED_WRITE");
  return {result:{spreadsheetId:workbook}};
 },
 apply_patch:async patch=>{
  const match=/response-(\d+)\.json/.exec(patch);
  assert.ok(match);
  const line=patch.split("\n").filter(x=>x.startsWith("+"))[0];
  assert.ok(line);
  fs.writeFileSync(path.join(dir,`response-${match[1]}.json`),line.slice(1)+"\n");
  return {};
 },
 write_stdin:async ({chars})=>{
  child.stdin.write(DEFECT === "bad_ack" ? "999\n" : chars);
  const line=await nextLine();
  if (line && line.includes("REAL_STDIO_FILE_RPC_TWO_WRITES_PASS")) {
   summary.push(line);
   return {output:"COMPLETE",exit_code:0};
  }
  return line===null?{output:"",exit_code:child.exitCode ?? 1}: {output:line};
 }
};
(async()=>{
 try {
  const first=await nextLine();
  assert.match(first,/"host_request"/);
  const attempt=driveSemanticHost({tools,sessionId:5,
   rpcDirectory:"C:/private/synthetic", initialOutput:first,allowedOpps:[opp],
   confirmedWrites:true,approvedTargets:[target],maxRequests:20,
   authorizeConfirmedWrite:async claim=>{
    gates.push(claim);
    return claim.opportunity_id===opp&&claim.vacancy_id===vacancy&&
      claim.submission_id===sub&&claim.snapshot_reference===ref;
   }});
  if (DEFECT !== "none") {
   let message="";
   try {await attempt;throw Error("UNEXPECTED_HOST_SUCCESS");}
   catch (e) {message=String(e.message);}
   if (DEFECT === "bad_ack") {
    assert.match(message,/HOST_CHILD_PROCESS_FAILED_STOP/);
    assert.equal(writes,0);
   } else if (DEFECT === "append_ambiguous") {
    assert.match(message,/synthetic provider ambiguous/);
    assert.equal(writes,1);
   } else if (DEFECT === "log_readback_drift") {
    assert.match(message,/HOST_APPLOG_READBACK_UNVERIFIED_STOP_NO_RETRY/);
    assert.equal(writes,1);
   }
   return;
  }
  const output=await attempt;
  assert.equal(writes,2);
  assert.deepEqual(gates.map(x=>x.phase),["APPLOG_APPEND","PIPELINE_SENT"]);
  assert.equal(output.state,"FINISHED");
  if (!ended) await new Promise(resolve=>child.on("exit",resolve));
  assert.match(summary.join("\n"),/REAL_STDIO_FILE_RPC_TWO_WRITES_PASS/);
  assert.equal(child.exitCode,0,stderr);
  console.log("REAL_FILE_RPC_ROUNDTRIP_PASS");
 }finally{if(!ended)child.kill();}
})().catch(e=>{console.error(e,stderr);child.kill();process.exitCode=1});
'''
    env = os.environ.copy()
    env.update({
        "P7_TEST_RPC_DIR": str(tmp_path / "rpc"),
        "P7_TEST_PYTHON": sys.executable,
        "P7_TEST_PORT_SOURCE": str(port_source),
        "P7_TEST_WORKER": worker,
        "P7_TEST_DEFECT": defect,
    })
    result = subprocess.run(
        [node, "-e", host_source + runner], text=True, capture_output=True,
        env=env, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    if defect == "none":
        assert "REAL_FILE_RPC_ROUNDTRIP_PASS" in result.stdout
    else:
        assert "REAL_FILE_RPC_ROUNDTRIP_PASS" not in result.stdout
