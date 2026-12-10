[CmdletBinding()]
param(
    [string]$M1ReportPath,
    [string]$P1InputPath,
    [string]$VerificationRoot
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$ReceiptPath = Join-Path $RuntimeDir "m3_inventory_foundation_exact_head_receipt.json"
$M2ReceiptPath = Join-Path $RuntimeDir "m2_foundation_exact_head_receipt.json"
$M2Runner = Join-Path $PSScriptRoot "verify_m2_foundation.ps1"
$SafeInputPath = Join-Path $RuntimeDir "m3_inventory_safe_input.json"
$SafeReportPath = Join-Path $RuntimeDir "m3_inventory_safe_report.json"
$UnboundInputPath = Join-Path $RuntimeDir "m3_inventory_unbound_input.json"
$UnboundReportPath = Join-Path $RuntimeDir "m3_inventory_unbound_report.json"
$RepositoryName = "RomanShe19/job-search-os"

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = @(& git @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw "GIT_COMMAND_FAILED: git $($Arguments -join ' ')"
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function Write-JsonFile {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][object]$Payload,
        [int]$Depth = 12
    )
    $json = $Payload | ConvertTo-Json -Depth $Depth
    [System.IO.File]::WriteAllText(
        $Path,
        $json + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
}

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    Write-JsonFile -Path $ReceiptPath -Payload $Receipt
}

function New-Step {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][bool]$Passed,
        [Parameter(Mandatory = $true)][string]$Detail
    )
    return [ordered]@{
        name = $Name
        passed = $Passed
        detail = $Detail
        completed_at = [DateTimeOffset]::UtcNow.ToString("o")
    }
}

function Invoke-M2Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M2Runner
    )
    if (-not [string]::IsNullOrWhiteSpace($M1ReportPath)) {
        $arguments += @("-M1ReportPath", $M1ReportPath)
    }
    if (-not [string]::IsNullOrWhiteSpace($P1InputPath)) {
        $arguments += @("-P1InputPath", $P1InputPath)
    }
    if (-not [string]::IsNullOrWhiteSpace($VerificationRoot)) {
        $arguments += @("-VerificationRoot", $VerificationRoot)
    }
    $process = Start-Process `
        -FilePath "powershell.exe" `
        -ArgumentList $arguments `
        -Wait `
        -PassThru `
        -NoNewWindow
    if ($process.ExitCode -ne 0) {
        throw "M3_M2_REGRESSION_GATE_FAILED:$($process.ExitCode)"
    }
}

function Assert-InventoryReportCommon {
    param([Parameter(Mandatory = $true)][object]$Report)
    if ($Report.write_mode -ne "READ_ONLY") {
        throw "M3_INVENTORY_WRITE_MODE_INVALID:$($Report.write_mode)"
    }
    if ($Report.authorization_state -ne "SANITIZED_LOCAL_INPUT_ONLY") {
        throw "M3_INVENTORY_AUTHORIZATION_STATE_INVALID:$($Report.authorization_state)"
    }
    if ([int]$Report.external_write_count -ne 0) {
        throw "M3_INVENTORY_EXTERNAL_WRITE_COUNT_NONZERO:$($Report.external_write_count)"
    }
}

Push-Location $PackageRoot
try {
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    $receipt = [ordered]@{
        schema_version = 1
        repository = $RepositoryName
        generated_at = [DateTimeOffset]::UtcNow.ToString("o")
        state = "STARTED"
        head_sha = $null
        worktree_clean = $false
        m2_regression_state = $null
        m2_bridge_report_sha256 = $null
        acquisition_mode = "SYNTHETIC_SANITIZED_LOCAL_ONLY"
        safe_inventory_report_sha256 = $null
        unbound_inventory_report_sha256 = $null
        safe_materialization_safe = $null
        unbound_materialization_safe = $null
        external_write_count = $null
        steps = @()
        note = "M3 inventory foundation runner performs no authenticated HH acquisition and no external application-state writes."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        if (-not [string]::Equals(
            (Resolve-Path $repoTop).Path,
            $RepoRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            throw "M3_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M3_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M3_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        Invoke-M2Runner
        if (-not (Test-Path -LiteralPath $M2ReceiptPath -PathType Leaf)) {
            throw "M3_M2_RECEIPT_MISSING"
        }
        $m2Receipt = Get-Content -LiteralPath $M2ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m2Receipt.state -ne "PASS" -or
            $m2Receipt.head_sha -ne $headSha -or
            -not [bool]$m2Receipt.worktree_clean -or
            [int]$m2Receipt.candidate_count -ne 39 -or
            [int]$m2Receipt.blocked_count -ne 39 -or
            [int]$m2Receipt.freshness_expired_count -ne 39 -or
            [int]$m2Receipt.external_write_count -ne 0
        ) {
            throw "M3_M2_RECEIPT_INVALID"
        }
        $receipt.m2_regression_state = "PASS"
        $receipt.m2_bridge_report_sha256 = [string]$m2Receipt.bridge_report_sha256
        $receipt.steps += New-Step `
            -Name "m2_exact_head_regression" `
            -Passed $true `
            -Detail "M2 exact-head compile/full-pytest/Ruff + 39-P1 zero-write bridge PASS"

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M3_EXACT_HEAD_VENV_MISSING"
        }

        $accountHash = "sha256:" + ("a" * 64)
        $contentHash = "sha256:" + ("c" * 64)
        $artifactKey = "e" * 64
        $masterHash = "f" * 64
        $record = [ordered]@{
            hh_resume_id = "synthetic-resume-1"
            version_token = "v1"
            availability = "ACTIVE"
            is_current = $true
            observed_at = "2026-09-11T08:59:00+00:00"
            content_hash = $contentHash
        }
        $binding = [ordered]@{
            account_scope_hash = $accountHash
            hh_resume_id = "synthetic-resume-1"
            version_token = "v1"
            artifact_identity_key = $artifactKey
            master_revision_id = "synthetic-rev-1"
            master_content_hash = $masterHash
            content_hash = $contentHash
            captured_at = "2026-09-11T08:30:00+00:00"
        }
        $submission = [ordered]@{
            account_scope_hash = $accountHash
            hh_resume_id = "synthetic-resume-1"
            version_token = "v1"
        }
        $common = [ordered]@{
            schema_version = 1
            captured_at = "2026-09-11T09:00:00+00:00"
            account_scope_hash = $accountHash
            records = @($record)
            submitted_versions = @($submission)
            current_master_revision_id = "synthetic-rev-1"
            current_master_content_hash = $masterHash
            now = "2026-09-11T09:05:00+00:00"
            max_age_seconds = 600
        }

        $safe = [ordered]@{}
        foreach ($entry in $common.GetEnumerator()) {
            $safe[$entry.Key] = $entry.Value
        }
        $safe["trusted_bindings"] = @($binding)
        Write-JsonFile -Path $SafeInputPath -Payload $safe
        $env:PYTHONPATH = $null
        $env:PYTHONNOUSERSITE = "1"
        & $venvPython -m resume_adaptation.hh_inventory_cli $SafeInputPath --output $SafeReportPath
        if ($LASTEXITCODE -ne 0) {
            throw "M3_SAFE_INVENTORY_CLI_FAILED:$LASTEXITCODE"
        }
        $safeReport = Get-Content -LiteralPath $SafeReportPath -Raw | ConvertFrom-Json
        Assert-InventoryReportCommon -Report $safeReport
        if (-not [bool]$safeReport.materialization_safe) {
            throw "M3_SAFE_INVENTORY_NOT_SAFE"
        }
        if (
            [int]$safeReport.current_record_count -ne 1 -or
            [int]$safeReport.mapped_current_count -ne 1 -or
            [int]$safeReport.mapped_inventory_count -ne 1 -or
            [int]$safeReport.submitted_locked_count -ne 1 -or
            [int]$safeReport.inventory_state_counts.ACTIVE -ne 1
        ) {
            throw "M3_SAFE_INVENTORY_COUNTS_INVALID"
        }
        $safeRaw = Get-Content -LiteralPath $SafeReportPath -Raw
        if ($safeRaw.Contains("synthetic-resume-1")) {
            throw "M3_SAFE_REPORT_RAW_RESUME_ID_LEAK"
        }
        $receipt.safe_materialization_safe = $true
        $receipt.safe_inventory_report_sha256 = (
            Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.steps += New-Step `
            -Name "synthetic_bound_inventory" `
            -Passed $true `
            -Detail "1/1 current version mapped ACTIVE + submitted_locked; external_write_count=0; report contains no raw resume ID"

        $unbound = [ordered]@{}
        foreach ($entry in $common.GetEnumerator()) {
            $unbound[$entry.Key] = $entry.Value
        }
        $unbound["trusted_bindings"] = @()
        $unbound["submitted_versions"] = @()
        Write-JsonFile -Path $UnboundInputPath -Payload $unbound
        & $venvPython -m resume_adaptation.hh_inventory_cli $UnboundInputPath --output $UnboundReportPath
        if ($LASTEXITCODE -ne 0) {
            throw "M3_UNBOUND_INVENTORY_CLI_FAILED:$LASTEXITCODE"
        }
        $unboundReport = Get-Content -LiteralPath $UnboundReportPath -Raw | ConvertFrom-Json
        Assert-InventoryReportCommon -Report $unboundReport
        if ([bool]$unboundReport.materialization_safe) {
            throw "M3_UNBOUND_INVENTORY_UNEXPECTEDLY_SAFE"
        }
        if (
            [int]$unboundReport.current_record_count -ne 1 -or
            [int]$unboundReport.mapped_current_count -ne 0 -or
            [int]$unboundReport.issue_counts.CURRENT_VERSION_UNBOUND -ne 1
        ) {
            throw "M3_UNBOUND_INVENTORY_COUNTS_INVALID"
        }
        $unboundRaw = Get-Content -LiteralPath $UnboundReportPath -Raw
        if ($unboundRaw.Contains("synthetic-resume-1")) {
            throw "M3_UNBOUND_REPORT_RAW_RESUME_ID_LEAK"
        }
        $receipt.unbound_materialization_safe = $false
        $receipt.unbound_inventory_report_sha256 = (
            Get-FileHash -LiteralPath $UnboundReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.steps += New-Step `
            -Name "synthetic_unbound_inventory" `
            -Passed $true `
            -Detail "unbound current version blocked by CURRENT_VERSION_UNBOUND; external_write_count=0; report contains no raw resume ID"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M3_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M3_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.external_write_count = 0
        $receipt.note = "M2 regression and synthetic sanitized HH inventory foundation passed on one clean exact head. No authenticated HH inventory read and no external application-state write occurred."
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "Receipt: $ReceiptPath"
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.note = [string]$_.Exception.Message
        try {
            $receipt.worktree_clean = [string]::IsNullOrWhiteSpace(
                (Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all"))
            )
        }
        catch {
            $receipt.worktree_clean = $false
        }
        Write-Receipt -Receipt $receipt
        [Console]::Error.WriteLine("STOPPED_SAFE: $($receipt.note). Receipt: $ReceiptPath")
        exit 2
    }
}
finally {
    Pop-Location
}
