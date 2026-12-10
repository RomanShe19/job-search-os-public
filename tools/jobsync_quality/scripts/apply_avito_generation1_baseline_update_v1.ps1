param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Apply
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Apply) {
    throw "EXPLICIT_BASELINE_UPDATE_APPLY_SWITCH_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$AnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_generation1_baseline_update_anchor_v1.json"
$BrRuntimeRoot = Join-Path $QualityRoot ".runtime\avito_br"

$PacketPath = Join-Path $BrRuntimeRoot `
    "accepted_generations\corp-avito\avito-public-career-catalog\1\composite_sweeps\artifacts\composite-sweep-g1-468543a3e4c53e94\observation_packet.json"
$ReconciliationPath = Join-Path $BrRuntimeRoot `
    "accepted_generations\corp-avito\avito-public-career-catalog\1\composite_sweeps\artifacts\composite-sweep-g1-468543a3e4c53e94\independent_reconciliation_receipt.json"
$TerminalPath = Join-Path $BrRuntimeRoot `
    "accepted_generations\corp-avito\avito-public-career-catalog\1\composite_sweeps\terminals\composite-sweep-g1-468543a3e4c53e94.json"
$ParentBaselinePath = Join-Path $BrRuntimeRoot `
    "cv-avito-public-career-catalog-20260918-v3\handoff_baseline_seed\candidate_baseline.json"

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
    throw ("TRACKED_WORKTREE_DIRTY before baseline update: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $AnchorPath,
    $PacketPath,
    $ReconciliationPath,
    $TerminalPath,
    $ParentBaselinePath
)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw ("MISSING_REQUIRED_FILE " + $requiredFile)
    }
}

if (-not (Test-Path -LiteralPath $BrRuntimeRoot -PathType Container)) {
    throw ("MISSING_RUNTIME_DIRECTORY " + $BrRuntimeRoot)
}

Push-Location $QualityRoot
try {
    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "pytest"

    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"

    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"

    & $PythonExe -m jobsync_quality.avito_generation_baseline_update `
        --repo-root $RepoRoot `
        --anchor $AnchorPath `
        --br-runtime-root $BrRuntimeRoot `
        --apply
    Assert-LastExitCode -Step "Avito generation-1 baseline update"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after baseline update: " + $status)
}
