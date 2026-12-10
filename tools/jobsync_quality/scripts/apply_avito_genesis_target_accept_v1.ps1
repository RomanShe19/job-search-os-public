param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Apply
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Apply) {
    throw "EXPLICIT_APPLY_SWITCH_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$BasisPath = Join-Path $QualityRoot "fixtures\avito_br_candidate_basis_v3.json"
$ContractPath = Join-Path $QualityRoot "fixtures\avito_candidate_handoff_contract.json"
$PassAnchorPath = Join-Path $QualityRoot "fixtures\avito_v3_validation_pass_anchor.json"
$ReadinessAnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_genesis_target_accept_readiness_anchor_v2.json"
$ApplyAnchorPath = Join-Path $QualityRoot `
    "fixtures\avito_v3_genesis_target_accept_apply_anchor_v1.json"
$PilotRuntimeRoot = Join-Path $QualityRoot ".runtime\avito_pilot"
$BrRuntimeRoot = Join-Path $QualityRoot ".runtime\avito_br"
$ReadinessReceiptPath = Join-Path $BrRuntimeRoot `
    "cv-avito-public-career-catalog-20260918-v3\genesis_target_accept_readiness_v2\readiness_receipt.json"
$ProposalPath = Join-Path $BrRuntimeRoot `
    "cv-avito-public-career-catalog-20260918-v3\genesis_target_accept_readiness_v2\proposed_target_accept.json"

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
    throw ("TRACKED_WORKTREE_DIRTY before apply verification: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $BasisPath,
    $ContractPath,
    $PassAnchorPath,
    $ReadinessAnchorPath,
    $ApplyAnchorPath,
    $ReadinessReceiptPath,
    $ProposalPath
)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw ("MISSING_REQUIRED_FILE " + $requiredFile)
    }
}

foreach ($requiredDir in @($PilotRuntimeRoot, $BrRuntimeRoot)) {
    if (-not (Test-Path -LiteralPath $requiredDir -PathType Container)) {
        throw ("MISSING_RUNTIME_DIRECTORY " + $requiredDir)
    }
}

Push-Location $QualityRoot
try {
    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "pytest"

    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"

    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"

    & $PythonExe -m jobsync_quality.avito_target_accept_apply `
        --repo-root $RepoRoot `
        --basis $BasisPath `
        --contract $ContractPath `
        --pass-anchor $PassAnchorPath `
        --readiness-anchor $ReadinessAnchorPath `
        --apply-anchor $ApplyAnchorPath `
        --pilot-runtime-root $PilotRuntimeRoot `
        --br-runtime-root $BrRuntimeRoot `
        --apply
    Assert-LastExitCode -Step "Avito Gate BR genesis TARGET_ACCEPT apply"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after TARGET_ACCEPT apply: " + $status)
}
