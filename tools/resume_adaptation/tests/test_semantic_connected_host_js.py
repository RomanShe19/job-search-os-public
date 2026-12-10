"""Execute production host callback guards without real connector writes."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("defect", ["none", "wrong_column", "wrong_opp", "old_cover", "duplicate", "logged"])
def test_host_only_stages_exact_unsent_opp_hst(defect):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for host adapter regression")
    source = (Path(__file__).resolve().parents[1] / "scripts" /
              "semantic_connected_host_pump.js").read_text(encoding="utf-8")
    fixture = r'''
const assert = require("node:assert/strict");
const workbook = "EXAMPLE_PIPELINE_SPREADSHEET_ID";
let writes = 0, responses = 0;
const row = Array(39).fill("");
row[24] = DEFECT === "wrong_opp" ? "OPP-0099" : "OPP-0064";
row[20] = "К отклику"; row[38] = false;
if (DEFECT === "old_cover") row[19] = "Previous cover";
const requests = [7,18,19].map(column => ({updateCells:{
 start:{sheetId:860219,rowIndex:156,columnIndex:DEFECT === "wrong_column" ? 16 : column},
 rows:[{values:[{userEnteredValue:column === 7 ? {numberValue:46306} :
  {stringValue:column === 18 ? "HH_POOL | version" : "Reviewed exact cover"}}]}],
 fields:"userEnteredValue"}}));
const tools = {
 exec_command: async () => ({exit_code:0,output:JSON.stringify({host_request:1,
  operation:"batch_update",args:{spreadsheet_id:workbook,requests}})}),
 mcp__codex_apps__google_drive_get_spreadsheet_range: async args => {
  let values;
  if (args.sheet_name === "ApplicationLog") values = DEFECT === "logged" ? [["SUB-0001","OPP-0064"]] : [];
  else if (args.range === "Y2:Y996") values = DEFECT === "duplicate" ? [["OPP-0064"],["OPP-0064"]] : [["OPP-0064"]];
  else { assert.equal(args.range,"A157:AM157"); values = [row]; }
  return {structuredContent:{values}};
 },
 mcp__codex_apps__google_drive_batch_update_spreadsheet: async () => {
  writes++;return {structuredContent:{spreadsheetId:workbook}};
 },
 apply_patch: async () => {responses++;return {};},
 write_stdin: async () => ({exit_code:0,output:"finished"})
};
(async () => {
 const run = () => driveSemanticHost({tools,sessionId:1,rpcDirectory:"C:/private/rpc",
  initialOutput:'{"host_request":1}',allowedOpps:["OPP-0064"]});
 if (DEFECT === "none") {
  assert.equal((await run()).exitCode,0);assert.equal(writes,1);assert.equal(responses,1);
 } else {await assert.rejects(run());assert.equal(writes,0);assert.equal(responses,0);}
})().catch(error => {console.error(error);process.exit(1);});
'''
    result = subprocess.run([node, "-e", "const DEFECT=" + repr(defect) + ";\n" +
                             source + fixture], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
