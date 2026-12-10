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
$ExpectationPath = Join-Path $QualityRoot "fixtures\avito_reconciliation_expectation.json"
$RuntimeRoot = Join-Path $QualityRoot ".runtime\avito_pilot"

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
    throw ("TRACKED_WORKTREE_DIRTY before reconciliation: " + $status)
}

if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw ("MISSING_VENV_PYTHON " + $PythonExe)
}
if (-not (Test-Path -LiteralPath $RuffExe -PathType Leaf)) {
    throw ("MISSING_VENV_RUFF " + $RuffExe)
}
if (-not (Test-Path -LiteralPath $ExpectationPath -PathType Leaf)) {
    throw ("MISSING_RECONCILIATION_EXPECTATION " + $ExpectationPath)
}

Push-Location $QualityRoot
try {
    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "pytest"
    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"
    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"

    & $PythonExe -m jobsync_quality.avito_reconcile `
        --runtime-root $RuntimeRoot `
        --expectation $ExpectationPath
    Assert-LastExitCode -Step "Avito independent reconciliation"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after reconciliation: " + $status)
}
