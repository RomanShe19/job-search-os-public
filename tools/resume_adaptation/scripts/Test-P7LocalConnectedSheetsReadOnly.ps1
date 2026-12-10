$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Push-Location -LiteralPath $root
$oldPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = @(
        (Resolve-Path '.\src').Path
        (Resolve-Path '..\hh_retrieval\src').Path
        (Resolve-Path '..\jobsync_quality').Path
    ) -join [System.IO.Path]::PathSeparator
    & python -m resume_adaptation.semantic_p7_local_sheets_preflight
    if ($LASTEXITCODE -ne 0) { throw 'P7_LOCAL_CONNECTED_SHEETS_READONLY_NOT_READY' }
} finally {
    $env:PYTHONPATH = $oldPythonPath
    Pop-Location
}
