param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Apply
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Apply) {
    throw "EXPLICIT_GENERATION1_DELIVERY_APPLY_SWITCH_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$AnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_generation1_delivery_apply_anchor_v1.json"
$BrRuntimeRoot = Join-Path $QualityRoot ".runtime\avito_br"

$ObservationPacketPath = Join-Path $BrRuntimeRoot `
    "accepted_generations\corp-avito\avito-public-career-catalog\1\composite_sweeps\artifacts\composite-sweep-g1-468543a3e4c53e94\observation_packet.json"
$BaselinePath = Join-Path $BrRuntimeRoot `
    "accepted_generations\corp-avito\avito-public-career-catalog\1\baseline_updates\candidates\baseline-update-g1-f9a29e8871492f15.baseline.json"
$BaselineEventPath = Join-Path $BrRuntimeRoot `
    "accepted_generations\corp-avito\avito-public-career-catalog\1\baseline_updates\events\baseline-update-g1-f9a29e8871492f15.json"
$BaselineReceiptPath = Join-Path $BrRuntimeRoot `
    "cv-avito-public-career-catalog-20260918-v3\generation1_baseline_update_apply_v1\baseline_update_apply_receipt.json"
$ProductionHandoffReceiptPath = Join-Path $BrRuntimeRoot `
    "cv-avito-public-career-catalog-20260918-v3\production_handoff_acceptance_v1\production_handoff_acceptance_receipt.json"
$TargetEventPath = Join-Path $BrRuntimeRoot `
    "target_transitions\corp-avito\avito-public-career-catalog\events\target-accept-g1-a0700a54160d656e.json"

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
    throw ("TRACKED_WORKTREE_DIRTY before delivery apply: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $AnchorPath,
    $ObservationPacketPath,
    $BaselinePath,
    $BaselineEventPath,
    $BaselineReceiptPath,
    $ProductionHandoffReceiptPath,
    $TargetEventPath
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

    & $PythonExe -m jobsync_quality.avito_generation_delivery_apply `
        --repo-root $RepoRoot `
        --anchor $AnchorPath `
        --br-runtime-root $BrRuntimeRoot `
        --apply
    Assert-LastExitCode -Step "Avito generation-1 delivery apply"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after delivery apply: " + $status)
}
