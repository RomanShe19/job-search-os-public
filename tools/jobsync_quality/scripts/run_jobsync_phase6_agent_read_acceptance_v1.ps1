param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Run
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Run) {
    throw "EXPLICIT_PHASE6_AGENT_READ_ACCEPTANCE_RUN_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$RootScript = Join-Path $RepoRoot "jobsync.ps1"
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

function ConvertFrom-CodePoints {
    param(
        [Parameter(Mandatory = $true)]
        [int[]]$CodePoints
    )
    return (-join ($CodePoints | ForEach-Object { [char]$_ }))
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
    throw ("TRACKED_WORKTREE_DIRTY before Phase 6 agent-read acceptance: " + $status)
}

foreach ($requiredPath in @(
    $PythonExe,
    $RuffExe,
    $RootScript,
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
        tests/test_phase6_agent_read_interface.py `
        tests/test_phase5_corporate_status_view.py `
        tests/test_corporate_source_health_read_model.py
    Assert-LastExitCode -Step "targeted Phase 6 pytest"

    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "full pytest"
}
finally {
    Pop-Location
}

$statusOutput = & $RootScript status 2>&1
$statusText = ($statusOutput -join "`n")
$corporateToken = ConvertFrom-CodePoints @(0x043A,0x043E,0x0440,0x043F,0x043E,0x0440,0x0430,0x0442,0x0438,0x0432,0x043D,0x044B,0x0435)
$sberToken = ConvertFrom-CodePoints @(0x0421,0x0431,0x0435,0x0440)
$yandexToken = ConvertFrom-CodePoints @(0x042F,0x043D,0x0434,0x0435,0x043A,0x0441)
if ($statusText -notmatch [regex]::Escape($corporateToken)) {
    throw "Phase 5 status regression lost readable corporate token"
}
if ($statusText -notmatch [regex]::Escape($sberToken)) {
    throw "Phase 5 status regression lost readable Sber token"
}
if ($statusText -notmatch [regex]::Escape($yandexToken)) {
    throw "Phase 5 status regression lost readable Yandex token"
}

$agentOutput = & $RootScript agent-status 2>&1
$agentText = ($agentOutput -join "`n").Trim()
try {
    $agent = $agentText | ConvertFrom-Json
}
catch {
    throw ("Phase 6 agent-status JSON is invalid: " + $_.Exception.Message)
}

if ($agent.schema_version -ne 1) {
    throw "Phase 6 schema_version is invalid"
}
if ($agent.interface_id -ne "jobsync-agent-read-v1") {
    throw "Phase 6 interface_id is invalid"
}
if ($agent.state -ne "PASS_PHASE6_READ_ONLY_AGENT_STATUS") {
    throw ("Phase 6 state is invalid: " + $agent.state)
}
if ($agent.read_only -ne $true) {
    throw "Phase 6 interface is not read-only"
}
if ($agent.projection_digest -notmatch '^[0-9a-f]{64}$') {
    throw "Phase 6 projection digest is invalid"
}
if ($agent.payload_digest -notmatch '^[0-9a-f]{64}$') {
    throw "Phase 6 payload digest is invalid"
}

$sources = @($agent.sources)
if ($sources.Count -ne 3) {
    throw ("Phase 6 source count is invalid: " + $sources.Count)
}
$sourceIds = @($sources | ForEach-Object { $_.source_id })
foreach ($requiredSourceId in @("corp-avito", "corp-sber", "corp-yandex")) {
    if ($sourceIds -notcontains $requiredSourceId) {
        throw ("Phase 6 missing source: " + $requiredSourceId)
    }
}

foreach ($source in $sources) {
    if ($source.manual_fallback_available -ne $true) {
        throw ("Phase 6 source lost manual fallback: " + $source.source_id)
    }
    if ($source.automated_batch_coverage_authority -ne $false) {
        throw ("Phase 6 source gained batch coverage authority: " + $source.source_id)
    }
}

$yandex = @($sources | Where-Object { $_.source_id -eq "corp-yandex" })
if ($yandex.Count -ne 1) {
    throw "Phase 6 Yandex identity is ambiguous"
}
if ($yandex[0].current_effective_trust_status -ne "PILOT_ONLY") {
    throw "Phase 6 Yandex is not pilot-only"
}

foreach ($field in @(
    "source_sweep_log_authority",
    "pipeline_authority",
    "application_log_authority",
    "eligibility_fit_ready_authority",
    "employer_site_write_authority",
    "auto_apply_authority"
)) {
    if ($agent.authority_boundary.$field -ne $false) {
        throw ("Phase 6 unexpected authority: " + $field)
    }
}

foreach ($field in @(
    "source_sweep_log_mutation_count",
    "pipeline_mutation_count",
    "application_log_mutation_count",
    "employer_site_write_count",
    "external_write_count"
)) {
    if ($agent.mutation_counts.$field -ne 0) {
        throw ("Phase 6 unexpected mutation count: " + $field)
    }
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after Phase 6 agent-read acceptance: " + $status)
}

Write-Output '{"state":"PASS_PHASE6_READ_ONLY_AGENT_INTERFACE","read_only":true,"network_request_count":0,"source_sweep_log_mutation_count":0,"pipeline_mutation_count":0,"application_log_mutation_count":0,"employer_site_write_count":0,"external_write_count":0}'
