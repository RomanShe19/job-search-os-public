param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Run
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Run) {
    throw "EXPLICIT_PHASE5_STATUS_UX_ACCEPTANCE_RUN_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$RootStatusScript = Join-Path $RepoRoot "jobsync.ps1"
$AvitoRuntime = Join-Path $QualityRoot ".runtime\avito_br"
$SberRuntime = Join-Path $QualityRoot ".runtime\sber_br"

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
    throw ("TRACKED_WORKTREE_DIRTY before Phase 5 status UX acceptance: " + $status)
}

foreach ($requiredPath in @(
    $PythonExe,
    $RuffExe,
    $RootStatusScript,
    $AvitoRuntime,
    $SberRuntime
)) {
    if (-not (Test-Path -LiteralPath $requiredPath)) {
        throw ("MISSING_REQUIRED_PATH " + $requiredPath)
    }
}

Push-Location $QualityRoot
try {
    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"

    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"

    & $PythonExe -m pytest -q `
        tests/test_phase5_corporate_status_view.py `
        tests/test_corporate_source_health_read_model.py
    Assert-LastExitCode -Step "targeted Phase 5 pytest"

    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "full pytest"
}
finally {
    Pop-Location
}

$statusOutput = & $RootStatusScript status 2>&1
$statusOutput | ForEach-Object { Write-Output $_ }
$statusText = ($statusOutput -join "`n")
if ($statusText -notmatch "JobSync") {
    throw "Phase 5 status header is missing"
}
if ($statusText -notmatch "Milestone P") {
    throw "Phase 5 status lost historical Milestone P semantics"
}
if ($statusText -notmatch "Avito") {
    throw "Phase 5 Avito source is missing"
}
$currentStateCount = [regex]::Matches($statusText, "\[(OK|STALE)\]").Count
if ($currentStateCount -ne 2) {
    throw ("Phase 5 representative current-health count is invalid: " + $currentStateCount)
}
$pilotStateCount = [regex]::Matches($statusText, "\[PILOT\]").Count
if ($pilotStateCount -ne 1) {
    throw ("Phase 5 pilot-only source count is invalid: " + $pilotStateCount)
}
if ($statusText -notmatch "batch:") {
    throw "Phase 5 batch-coverage warning is missing"
}
if ($statusText -notmatch "SOURCE_SWEEP_LOG / Pipeline / ApplicationLog") {
    throw "Phase 5 write-authority warning is missing"
}
if ($statusText -match "evidence_digest") {
    throw "Phase 5 default view leaked provenance noise"
}

$expectedCorporate = -join @(
    [char]0x043A
    [char]0x043E
    [char]0x0440
    [char]0x043F
    [char]0x043E
    [char]0x0440
    [char]0x0430
    [char]0x0442
    [char]0x0438
    [char]0x0432
    [char]0x043D
    [char]0x044B
    [char]0x0435
)
$expectedSber = -join @(
    [char]0x0421
    [char]0x0431
    [char]0x0435
    [char]0x0440
)
$expectedYandex = -join @(
    [char]0x042F
    [char]0x043D
    [char]0x0434
    [char]0x0435
    [char]0x043A
    [char]0x0441
)
if ($statusText -notmatch ([regex]::Escape($expectedCorporate))) {
    throw "Phase 5 Russian header text is not Unicode-safe"
}
if ($statusText -notmatch ([regex]::Escape($expectedSber))) {
    throw "Phase 5 Sber label is not Unicode-safe"
}
if ($statusText -notmatch ([regex]::Escape($expectedYandex))) {
    throw "Phase 5 Yandex label is not Unicode-safe"
}

$detailsOutput = & $RootStatusScript status -Details 2>&1
$detailsText = ($detailsOutput -join "`n")
if ($detailsText -notmatch "corp-avito") {
    throw "Phase 5 details view is missing corp-avito provenance"
}
if ($detailsText -notmatch "corp-sber") {
    throw "Phase 5 details view is missing corp-sber provenance"
}
if ($detailsText -notmatch "corp-yandex") {
    throw "Phase 5 details view is missing corp-yandex provenance"
}
if ($detailsText -notmatch "evidence_digest=") {
    throw "Phase 5 details view does not expose provenance"
}
if ($detailsText -notmatch "projection_digest=") {
    throw "Phase 5 details view does not expose projection digest"
}
if ($detailsText -notmatch ([regex]::Escape($expectedSber))) {
    throw "Phase 5 details view lost Unicode-safe source labels"
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after Phase 5 status UX acceptance: " + $status)
}

Write-Output '{"state":"PASS_PHASE5_CORPORATE_STATUS_UX","read_only":true,"network_request_count":0,"source_sweep_log_mutation_count":0,"pipeline_mutation_count":0,"application_log_mutation_count":0,"employer_site_write_count":0,"external_write_count":0}'
