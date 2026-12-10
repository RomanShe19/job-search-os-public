param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Run
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Run) {
    throw "EXPLICIT_ACCELERATED_WAVE_RUN_SWITCH_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$AvitoAnchor = Join-Path $QualityRoot "fixtures\avito_source_closeout_anchor_v1.json"
$AvitoRuntime = Join-Path $QualityRoot ".runtime\avito_br"
$SberIntent = Join-Path $QualityRoot "fixtures\sber_bounded_pilot_intent_v1.json"
$SberRuntime = Join-Path $QualityRoot ".runtime\sber_pilot"
$YandexIntent = Join-Path $QualityRoot "fixtures\yandex_bounded_pilot_intent_v1.json"
$YandexRuntime = Join-Path $QualityRoot ".runtime\yandex_pilot"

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
    throw ("TRACKED_WORKTREE_DIRTY before accelerated wave: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $AvitoAnchor,
    $SberIntent,
    $YandexIntent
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
    # Cheap static checks first. Do not waste a full suite on formatting/import defects.
    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"

    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"

    & $PythonExe -m pytest -q `
        tests/test_avito_source_closeout.py `
        tests/test_sber_pilot.py `
        tests/test_yandex_pilot.py
    Assert-LastExitCode -Step "targeted accelerated-wave pytest"

    # Exactly one full regression run at this large implementation boundary.
    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "full pytest"

    & $PythonExe -m jobsync_quality.avito_source_closeout `
        --repo-root $RepoRoot `
        --anchor $AvitoAnchor `
        --br-runtime-root $AvitoRuntime `
        --record
    Assert-LastExitCode -Step "Avito source closeout"

    # Source order is explicit: Sber first, then Yandex.
    & $PythonExe -m jobsync_quality.sber_pilot `
        --repo-root $RepoRoot `
        --intent $SberIntent `
        --runtime-root $SberRuntime
    Assert-LastExitCode -Step "Sber bounded pilot"

    & $PythonExe -m jobsync_quality.yandex_pilot `
        --repo-root $RepoRoot `
        --intent $YandexIntent `
        --runtime-root $YandexRuntime
    Assert-LastExitCode -Step "Yandex bounded pilot"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after accelerated wave: " + $status)
}
