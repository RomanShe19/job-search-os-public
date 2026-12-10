param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Run
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Run) {
    throw "EXPLICIT_NETWORK_RUN_SWITCH_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$AnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_generation1_production_retrieval_anchor_v1.json"
$StartApplyAnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_generation1_composite_start_apply_anchor_v1.json"
$ReadinessAnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_generation1_sweep_start_readiness_anchor_v1.json"
$BasisPath = Join-Path $QualityRoot "fixtures\avito_br_candidate_basis_v3.json"
$RefreshIntentPath = Join-Path $QualityRoot "fixtures\avito_candidate_refresh_intent.json"
$BrRuntimeRoot = Join-Path $QualityRoot ".runtime\avito_br"
$CompositeStartPath = Join-Path $BrRuntimeRoot `
    "accepted_generations\corp-avito\avito-public-career-catalog\1\composite_sweeps\starts\composite-sweep-g1-468543a3e4c53e94.json"
$CompositeStartReceiptPath = Join-Path $BrRuntimeRoot `
    "cv-avito-public-career-catalog-20260918-v3\generation1_composite_start_apply_v1\composite_start_apply_receipt.json"
$BaselinePath = Join-Path $BrRuntimeRoot `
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
    throw ("TRACKED_WORKTREE_DIRTY before production retrieval: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $AnchorPath,
    $StartApplyAnchorPath,
    $ReadinessAnchorPath,
    $BasisPath,
    $RefreshIntentPath,
    $CompositeStartPath,
    $CompositeStartReceiptPath,
    $BaselinePath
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

    & $PythonExe -m jobsync_quality.avito_generation_production_retrieval `
        --repo-root $RepoRoot `
        --anchor $AnchorPath `
        --start-apply-anchor $StartApplyAnchorPath `
        --readiness-anchor $ReadinessAnchorPath `
        --basis $BasisPath `
        --refresh-intent $RefreshIntentPath `
        --br-runtime-root $BrRuntimeRoot `
        --run-network
    Assert-LastExitCode -Step "Avito generation-1 production retrieval"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after production retrieval: " + $status)
}
