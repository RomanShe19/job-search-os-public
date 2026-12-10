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
$RuntimeDir = Join-Path $QualityRoot ".runtime"
$ReceiptPath = Join-Path $RuntimeDir "gate_bp_offline_acceptance_receipt.json"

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
    throw ("TRACKED_WORKTREE_DIRTY before acceptance: " + $status)
}

if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw ("MISSING_VENV_PYTHON " + $PythonExe)
}
if (-not (Test-Path -LiteralPath $RuffExe -PathType Leaf)) {
    throw ("MISSING_VENV_RUFF " + $RuffExe)
}

$pythonVersionLines = & $PythonExe -VV 2>&1
Assert-LastExitCode -Step "python -VV"
$pythonVersion = ($pythonVersionLines -join " ").Trim()
$pytestVersionLines = & $PythonExe -m pytest --version 2>&1
Assert-LastExitCode -Step "pytest --version"
$pytestVersion = ($pytestVersionLines -join " ").Trim()
$ruffVersionLines = & $RuffExe --version 2>&1
Assert-LastExitCode -Step "ruff --version"
$ruffVersion = ($ruffVersionLines -join " ").Trim()

Push-Location $QualityRoot
try {
    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "pytest"
    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"
    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after acceptance: " + $status)
}

New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
$receipt = [ordered]@{
    schema_version = 1
    state = "PASS_OFFLINE_FOUNDATION"
    gate_bp_state = "HOLD_LIVE_ROUTE_SMOKE"
    head_sha = $Head
    python_version = $pythonVersion
    pytest_version = $pytestVersion
    ruff_version = $ruffVersion
    external_write_count = 0
    pipeline_write_count = 0
    application_log_write_count = 0
    source_sweep_log_write_count = 0
    employer_site_write_count = 0
}
$receiptJson = $receipt | ConvertTo-Json -Depth 4
$receiptJson | Out-File -LiteralPath $ReceiptPath -Encoding utf8
$receiptSha256 = (Get-FileHash -LiteralPath $ReceiptPath -Algorithm SHA256).Hash.ToLowerInvariant()

$result = [ordered]@{
    state = "PASS_OFFLINE_FOUNDATION"
    gate_bp_state = "HOLD_LIVE_ROUTE_SMOKE"
    head_sha = $Head
    receipt_path = $ReceiptPath
    receipt_sha256 = $receiptSha256
    python_version = $pythonVersion
    pytest_version = $pytestVersion
    ruff_version = $ruffVersion
    external_write_count = 0
}
$result | ConvertTo-Json -Compress
