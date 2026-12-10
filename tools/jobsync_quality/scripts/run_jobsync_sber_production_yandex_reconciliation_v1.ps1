param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Run
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Run) {
    throw "EXPLICIT_SBER_PRODUCTION_YANDEX_RECONCILIATION_RUN_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$SberContract = Join-Path $QualityRoot `
    "fixtures\sber_gate_br_production_bundle_contract_v1.json"
$SberRuntime = Join-Path $QualityRoot ".runtime\sber_br"
$YandexContract = Join-Path $QualityRoot `
    "fixtures\yandex_pagination_probe_contract_v1.json"
$YandexRuntime = Join-Path $QualityRoot ".runtime\yandex_pagination_probe"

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
    throw ("TRACKED_WORKTREE_DIRTY before large block: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $SberContract,
    $YandexContract
)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw ("MISSING_REQUIRED_FILE " + $requiredFile)
    }
}

Push-Location $QualityRoot
try {
    # Cheap failures first. Never wait through a network window for lint/test failures.
    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"

    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"

    & $PythonExe -m pytest -q `
        tests/test_sber_candidate_bundle.py `
        tests/test_sber_generation_bundle.py `
        tests/test_sber_production_wave.py `
        tests/test_yandex_pagination_probe.py `
        tests/test_sber_pilot.py `
        tests/test_yandex_pilot.py
    Assert-LastExitCode -Step "targeted Sber-Yandex pytest"

    # One full regression suite at this material authority/network boundary.
    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "full pytest"

    # One guarded Sber wave: two counted candidate shadow windows with committed
    # >=300 second separation, exact cross-window stability checks, serialized
    # TARGET_ACCEPT, generation-1 retrieval, baseline update, delivery, exact
    # downstream read-back and contiguous CONSUME_PASS. No SOURCE_SWEEP_LOG write.
    & $PythonExe -m jobsync_quality.sber_production_wave `
        --repo-root $RepoRoot `
        --contract $SberContract `
        --br-runtime-root $SberRuntime `
        --apply
    Assert-LastExitCode -Step "guarded Sber production wave"

    # Yandex follows only pagination URLs actually present in the source response.
    # PILOT_PARTIAL is a valid terminal result when exhaustive pagination remains unproven.
    & $PythonExe -m jobsync_quality.yandex_pagination_probe `
        --repo-root $RepoRoot `
        --contract $YandexContract `
        --runtime-root $YandexRuntime
    Assert-LastExitCode -Step "Yandex source-derived pagination reconciliation"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after large block: " + $status)
}
