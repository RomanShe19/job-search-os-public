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
$ContractPath = Join-Path $QualityRoot "fixtures\avito_production_handoff_contract_v1.json"
$SeedDir = Join-Path $QualityRoot (
    ".runtime\avito_br\cv-avito-public-career-catalog-20260918-v3\" +
    "handoff_baseline_seed"
)
$CandidatePacketPath = Join-Path $SeedDir "candidate_handoff_packet.json"
$SeedReceiptPath = Join-Path $SeedDir "handoff_validation_receipt.json"
$OutputDir = Join-Path $QualityRoot (
    ".runtime\avito_br\cv-avito-public-career-catalog-20260918-v3\" +
    "production_handoff_acceptance_v1"
)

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
    $ContractPath,
    $CandidatePacketPath,
    $SeedReceiptPath
)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw ("MISSING_REQUIRED_FILE " + $requiredFile)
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

    & $PythonExe -m jobsync_quality.avito_production_handoff_gate `
        --repo-root $RepoRoot `
        --contract $ContractPath `
        --candidate-packet $CandidatePacketPath `
        --seed-receipt $SeedReceiptPath `
        --output-dir $OutputDir
    Assert-LastExitCode -Step "Avito production handoff acceptance proof"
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
