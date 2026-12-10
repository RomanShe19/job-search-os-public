param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$ReadinessAnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_generation1_sweep_start_readiness_anchor_v1.json"
$TrustAnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_generation1_trust_anchor_v1.json"
$ApplyAnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_genesis_target_accept_apply_anchor_v1.json"
$BasisPath = Join-Path $QualityRoot "fixtures\avito_br_candidate_basis_v3.json"
$CandidateContractPath = Join-Path $QualityRoot `
    "fixtures\avito_candidate_handoff_contract.json"
$PassAnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_validation_pass_anchor.json"
$TargetReadinessAnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_genesis_target_accept_readiness_anchor_v2.json"
$RefreshIntentPath = Join-Path $QualityRoot `
    "fixtures\avito_candidate_refresh_intent.json"
$BrRuntimeRoot = Join-Path $QualityRoot ".runtime\avito_br"
$ApplyReceiptPath = Join-Path $BrRuntimeRoot `
    "cv-avito-public-career-catalog-20260918-v3\genesis_target_accept_apply_v1\target_accept_apply_receipt.json"
$TargetAcceptEventPath = Join-Path $BrRuntimeRoot `
    "target_transitions\corp-avito\avito-public-career-catalog\events\target-accept-g1-a0700a54160d656e.json"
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
    throw ("TRACKED_WORKTREE_DIRTY before verification: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $ReadinessAnchorPath,
    $TrustAnchorPath,
    $ApplyAnchorPath,
    $BasisPath,
    $CandidateContractPath,
    $PassAnchorPath,
    $TargetReadinessAnchorPath,
    $RefreshIntentPath,
    $ApplyReceiptPath,
    $TargetAcceptEventPath,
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

    & $PythonExe -m jobsync_quality.avito_generation_sweep_start_readiness `
        --repo-root $RepoRoot `
        --readiness-anchor $ReadinessAnchorPath `
        --trust-anchor $TrustAnchorPath `
        --apply-anchor $ApplyAnchorPath `
        --basis $BasisPath `
        --candidate-contract $CandidateContractPath `
        --pass-anchor $PassAnchorPath `
        --target-readiness-anchor $TargetReadinessAnchorPath `
        --refresh-intent $RefreshIntentPath `
        --br-runtime-root $BrRuntimeRoot
    Assert-LastExitCode -Step "Avito generation-1 sweep start readiness"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after verification: " + $status)
}
