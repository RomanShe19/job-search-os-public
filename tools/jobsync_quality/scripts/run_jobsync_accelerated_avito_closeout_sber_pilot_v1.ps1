param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Run
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Run) {
    throw "EXPLICIT_ACCELERATED_BLOCK_RUN_SWITCH_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$AvitoAnchor = Join-Path $QualityRoot "fixtures\avito_source_closeout_anchor_v1.json"
$AvitoRuntime = Join-Path $QualityRoot ".runtime\avito_br"
$SberIntent = Join-Path $QualityRoot "fixtures\sber_bounded_pilot_intent_v1.json"
$SberRuntime = Join-Path $QualityRoot ".runtime\sber_pilot"

function Assert-LastExitCode {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Step
    )
    if ($LASTEXITCODE -ne 0) {
        throw ($Step + " failed with exit code " + $LASTEXITCODE)
    }
}

$headLines = & git -C $RepoRoot rev-parse HEAD 2>&1
Assert-LastExitCode -Step "git rev-parse HEAD"
$Head = ($headLines -join "").Trim()
if ($Head -ne $ExpectedHead) {
    throw ("WRONG_HEAD expected=" + $ExpectedHead + " actual=" + $Head)
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status preflight"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY before accelerated block: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $AvitoAnchor,
    $SberIntent
)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw ("MISSING_REQUIRED_FILE " + $requiredFile)
    }
}

if (-not (Test-Path -LiteralPath $AvitoRuntime -PathType Container)) {
    throw ("MISSING_AVITO_RUNTIME_DIRECTORY " + $AvitoRuntime)
}

Push-Location $QualityRoot
try {
    # Cheap checks first so formatting/static defects never waste a full regression run.
    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"

    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"

    & $PythonExe -m pytest -q `
        tests/test_avito_source_closeout.py `
        tests/test_sber_pilot.py
    Assert-LastExitCode -Step "targeted accelerated-block pytest"

    # One full regression run at the large block boundary.
    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "full pytest"

    & $PythonExe -m jobsync_quality.avito_source_closeout `
        --repo-root $RepoRoot `
        --anchor $AvitoAnchor `
        --br-runtime-root $AvitoRuntime `
        --record
    Assert-LastExitCode -Step "Avito source closeout"

    # First and only network stage in this block. It is bounded to one public GET.
    & $PythonExe -m jobsync_quality.sber_pilot `
        --repo-root $RepoRoot `
        --intent $SberIntent `
        --runtime-root $SberRuntime
    Assert-LastExitCode -Step "Sber bounded pilot"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after accelerated block: " + $status)
}
