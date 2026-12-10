$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$repo = Split-Path -Parent (Split-Path -Parent $root)
$env:PYTHONPATH = "$root\src;$repo\tools\hh_retrieval\src"
$env:PYTHONIOENCODING = "utf-8"
py -3.11 "$PSScriptRoot\run_hh_target_reconciliation_issue119.py"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
