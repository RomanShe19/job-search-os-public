param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Run
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Run) {
    throw "EXPLICIT_WAVE_B_UNIFIED_OPERATOR_ACCEPTANCE_RUN_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$RootScript = Join-Path $RepoRoot "jobsearch.ps1"
$HhScript = Join-Path $RepoRoot "hh.ps1"
$SetkaScript = Join-Path $RepoRoot "setka.ps1"
$JobSyncScript = Join-Path $RepoRoot "jobsync.ps1"
$LinkedInOwner = Join-Path $RepoRoot "research\linkedin\README.md"

function Assert-LastExitCode {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Step
    )
    if ($LASTEXITCODE -ne 0) {
        throw ($Step + " failed with exit code " + $LASTEXITCODE)
    }
}

function Assert-Contains {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Text,

        [Parameter(Mandatory = $true)]
        [string]$Expected,

        [Parameter(Mandatory = $true)]
        [string]$Step
    )
    if ($Text -notmatch [regex]::Escape($Expected)) {
        throw ($Step + " missing expected token: " + $Expected)
    }
}

$powerShellCommand = Get-Command powershell.exe -ErrorAction SilentlyContinue
if ($null -eq $powerShellCommand) {
    $powerShellCommand = Get-Command pwsh.exe -ErrorAction SilentlyContinue
}
if ($null -eq $powerShellCommand) {
    $powerShellCommand = Get-Command pwsh -ErrorAction SilentlyContinue
}
if ($null -eq $powerShellCommand) {
    throw "POWERSHELL_CHILD_PROCESS_NOT_FOUND"
}
$PowerShellExe = $powerShellCommand.Source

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
    throw ("TRACKED_WORKTREE_DIRTY before Wave B acceptance: " + $status)
}

foreach ($requiredPath in @(
    $RootScript,
    $HhScript,
    $SetkaScript,
    $JobSyncScript,
    $LinkedInOwner
)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw ("MISSING_REQUIRED_PATH " + $requiredPath)
    }
}

$tokens = $null
$parseErrors = $null
$null = [System.Management.Automation.Language.Parser]::ParseFile(
    $RootScript,
    [ref]$tokens,
    [ref]$parseErrors
)
if ($parseErrors.Count -ne 0) {
    $messages = (($parseErrors | ForEach-Object { $_.Message }) -join "; ")
    throw ("JOBSEARCH_POWERSHELL_PARSE_FAILED " + $messages)
}

$rootText = Get-Content -LiteralPath $RootScript -Raw
foreach ($forbiddenToken in @(
    "ApplicationLog",
    "SOURCE_SWEEP_LOG",
    "record_submission",
    "Invoke-WebRequest",
    "Invoke-RestMethod"
)) {
    if ($rootText -match [regex]::Escape($forbiddenToken)) {
        throw ("UNIFIED_OPERATOR_FORBIDDEN_DIRECT_SURFACE " + $forbiddenToken)
    }
}

$statusDryOutput = & $PowerShellExe -NoProfile -ExecutionPolicy Bypass -File $RootScript status -DryRun 2>&1
Assert-LastExitCode -Step "jobsearch status dry-run"
$statusDryText = ($statusDryOutput -join "`n")
Assert-Contains -Text $statusDryText -Expected "DRY_RUN HeadHunter -> .\hh.ps1 status" -Step "status dry-run"
Assert-Contains -Text $statusDryText -Expected "DRY_RUN Setka -> .\setka.ps1 status" -Step "status dry-run"
Assert-Contains -Text $statusDryText -Expected "DRY_RUN Corporate JobSync -> .\jobsync.ps1 status" -Step "status dry-run"
Assert-Contains -Text $statusDryText -Expected "[MANUAL_SELECTIVE] LinkedIn" -Step "status dry-run"
Assert-Contains -Text $statusDryText -Expected "JOBSEARCH_STATUS_DRY_RUN_PASS" -Step "status dry-run"

$dailyDryOutput = & $PowerShellExe -NoProfile -ExecutionPolicy Bypass -File $RootScript daily -DryRun 2>&1
Assert-LastExitCode -Step "jobsearch daily dry-run"
$dailyDryText = ($dailyDryOutput -join "`n")
Assert-Contains -Text $dailyDryText -Expected "DRY_RUN HeadHunter -> .\hh.ps1 process" -Step "daily dry-run"
Assert-Contains -Text $dailyDryText -Expected "DRY_RUN Setka -> .\setka.ps1 daily" -Step "daily dry-run"
Assert-Contains -Text $dailyDryText -Expected "DRY_RUN Corporate JobSync -> .\jobsync.ps1 status" -Step "daily dry-run"
Assert-Contains -Text $dailyDryText -Expected "[MANUAL_SELECTIVE] LinkedIn" -Step "daily dry-run"
Assert-Contains -Text $dailyDryText -Expected "JOBSEARCH_DAILY_DRY_RUN_PASS" -Step "daily dry-run"

$tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("jobsearch-wave-b-fail-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tempRoot | Out-Null
try {
    $isolatedScript = Join-Path $tempRoot "jobsearch.ps1"
    Copy-Item -LiteralPath $RootScript -Destination $isolatedScript

    $failureOutput = & $PowerShellExe -NoProfile -ExecutionPolicy Bypass -File $isolatedScript status 2>&1
    $failureExitCode = $LASTEXITCODE
    $failureText = ($failureOutput -join "`n")

    if ($failureExitCode -ne 2) {
        throw ("failure propagation returned unexpected exit code " + $failureExitCode)
    }
    Assert-Contains -Text $failureText -Expected "JOBSEARCH_STATUS_FAILED" -Step "failure propagation"
    Assert-Contains -Text $failureText -Expected "HeadHunter" -Step "failure propagation"
    Assert-Contains -Text $failureText -Expected "Setka" -Step "failure propagation"
    Assert-Contains -Text $failureText -Expected "Corporate JobSync" -Step "failure propagation"
}
finally {
    Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
}

$statusOutput = & $PowerShellExe -NoProfile -ExecutionPolicy Bypass -File $RootScript status 2>&1
Assert-LastExitCode -Step "jobsearch read-only status"
$statusText = ($statusOutput -join "`n")
Assert-Contains -Text $statusText -Expected "=== HeadHunter ===" -Step "read-only status"
Assert-Contains -Text $statusText -Expected "=== Setka ===" -Step "read-only status"
Assert-Contains -Text $statusText -Expected "=== Corporate JobSync ===" -Step "read-only status"
Assert-Contains -Text $statusText -Expected "[MANUAL_SELECTIVE] LinkedIn" -Step "read-only status"
Assert-Contains -Text $statusText -Expected "JOBSEARCH_STATUS_PASS_WITH_MANUAL_LINKEDIN" -Step "read-only status"

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after Wave B acceptance: " + $status)
}

Write-Output '{"state":"PASS_WAVE_B_UNIFIED_OPERATOR_V1","exact_head":true,"dry_run_daily":true,"read_only_status":true,"failure_propagation":true,"direct_pipeline_write_authority":false,"direct_application_log_write_authority":false,"record_submission_authority":false,"auto_apply_authority":false}'
