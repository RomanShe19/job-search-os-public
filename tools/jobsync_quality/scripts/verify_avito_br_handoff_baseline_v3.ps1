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
$BasisPath = Join-Path $QualityRoot "fixtures\avito_br_candidate_basis_v3.json"
$ContractPath = Join-Path $QualityRoot "fixtures\avito_candidate_handoff_contract.json"
$BindingPath = Join-Path $QualityRoot "fixtures\avito_reconciled_packet_binding.json"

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
    $BasisPath,
    $ContractPath,
    $BindingPath
)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw ("MISSING_REQUIRED_FILE " + $requiredFile)
    }
}

$binding = Get-Content -LiteralPath $BindingPath -Raw | ConvertFrom-Json
$basis = Get-Content -LiteralPath $BasisPath -Raw | ConvertFrom-Json
$RunDir = Join-Path $QualityRoot (".runtime\avito_pilot\" + $binding.pilot_run_id)
$PacketPath = Join-Path $RunDir "candidate_packet.json"
$ReconciliationPath = Join-Path $RunDir ($binding.reconciliation_id + ".json")
$OutputDir = Join-Path $QualityRoot (
    ".runtime\avito_br\" + $basis.candidate_validation_id + "\handoff_baseline_seed"
)

foreach ($runtimeFile in @($PacketPath, $ReconciliationPath)) {
    if (-not (Test-Path -LiteralPath $runtimeFile -PathType Leaf)) {
        throw ("MISSING_RUNTIME_EVIDENCE " + $runtimeFile)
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

    & $PythonExe -m jobsync_quality.br_handoff_v3 `
        --repo-root $RepoRoot `
        --basis $BasisPath `
        --contract $ContractPath `
        --binding $BindingPath `
        --candidate-packet $PacketPath `
        --reconciliation-receipt $ReconciliationPath `
        --output-dir $OutputDir
    Assert-LastExitCode -Step "Avito Gate BR v3 handoff/baseline seed"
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
