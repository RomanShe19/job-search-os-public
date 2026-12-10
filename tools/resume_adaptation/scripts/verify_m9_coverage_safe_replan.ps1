[CmdletBinding()]
param(
    [string]$M1ReportPath,
    [string]$P1InputPath,
    [string]$VerificationRoot,
    [string]$M8SafeReportPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$PrivateDir = Join-Path $RuntimeDir "private"
$ReceiptPath = Join-Path $RuntimeDir "m9_coverage_safe_replan_exact_head_receipt.json"
$SafeReportPath = Join-Path $RuntimeDir "m9_coverage_safe_replan_report.json"
$PrivateReplanPath = Join-Path $PrivateDir "m9_coverage_safe_replan.local.json"
$M7ReceiptPath = Join-Path $RuntimeDir "m7_coverage_review_exact_head_receipt.json"
$M7Runner = Join-Path $PSScriptRoot "verify_m7_coverage_review_packet.ps1"
$RepositoryName = "RomanShe19/job-search-os"
$ExpectedM1ReportSha256 = "427ac0fa6028be427fc2088430fc78996110742730708ea9b0d072a86707851d"
$ExpectedP1InputSha256 = "8b41400863fd4b798783efa880df630a9bfb0e320a7f25ff143b45c910d3a722"
$ExpectedM8SafeReportSha256 = "5c73c2c1b9270fa3c0dcba6d694b08ff8170561b9d675dac7e3d7cd92f73c56a"
$ExpectedOpportunityId = "OPP-0047"
$ExpectedOriginalSpecId = "RAS-OPP-0047-331efc5aef80"
$ExpectedOriginalPlanSignature = "4b39f50fc3ad3699419f346ec38f476428ee7ddec06f5c23a9f7e44244ba34d8"

if ([string]::IsNullOrWhiteSpace($M1ReportPath)) {
    $M1ReportPath = Join-Path $RuntimeDir "p1-dry-run-v5.json"
}
if ([string]::IsNullOrWhiteSpace($P1InputPath)) {
    $P1InputPath = Join-Path $env:LOCALAPPDATA "JobSearchOS\resume-adaptation-eval\p1-input-2026-09-10.json"
}
if ([string]::IsNullOrWhiteSpace($VerificationRoot)) {
    $VerificationRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\hh_verification"
}
if ([string]::IsNullOrWhiteSpace($M8SafeReportPath)) {
    $M8SafeReportPath = Join-Path $RuntimeDir "m8_coverage_decisions_safe_report.json"
}

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = @(& git @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw "GIT_COMMAND_FAILED: git $($Arguments -join ' ')"
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    $json = $Receipt | ConvertTo-Json -Depth 14
    [System.IO.File]::WriteAllText(
        $ReceiptPath,
        $json + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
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

function Invoke-M7Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M7Runner,
        "-M1ReportPath", $M1ReportPath,
        "-P1InputPath", $P1InputPath,
        "-VerificationRoot", $VerificationRoot
    )
    $process = Start-Process `
        -FilePath "powershell.exe" `
        -ArgumentList $arguments `
        -Wait `
        -PassThru `
        -NoNewWindow
    if ($process.ExitCode -ne 0) {
        throw "M9_M7_REGRESSION_GATE_FAILED:$($process.ExitCode)"
    }
}

Push-Location $PackageRoot
try {
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    New-Item -ItemType Directory -Force -Path $PrivateDir | Out-Null
    $receipt = [ordered]@{
        schema_version = 1
        repository = $RepositoryName
        generated_at = [DateTimeOffset]::UtcNow.ToString("o")
        state = "STARTED"
        head_sha = $null
        worktree_clean = $false
        m7_regression_state = $null
        source_m8_safe_report_sha256 = $null
        replan_case_count = $null
        opportunity_id = $null
        original_spec_id = $null
        original_plan_signature = $null
        replanned_spec_id = $null
        replanned_spec_hash = $null
        replanned_plan_signature = $null
        transformed_coverage_operation_count = $null
        remaining_coverage_review_case_count = $null
        safe_report_sha256 = $null
        private_replan_artifact_sha256 = $null
        external_write_count = $null
        materialization_authority = $false
        steps = @()
        note = "M9 is deterministic coverage-safe replan only. It performs no live HH call, model call, approval reuse or external write."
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
            throw "M9_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M9_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M9_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        Invoke-M7Runner
        if (-not (Test-Path -LiteralPath $M7ReceiptPath -PathType Leaf)) {
            throw "M9_M7_RECEIPT_MISSING"
        }
        $m7Receipt = Get-Content -LiteralPath $M7ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m7Receipt.state -ne "PASS" -or
            $m7Receipt.head_sha -ne $headSha -or
            -not [bool]$m7Receipt.worktree_clean -or
            [int]$m7Receipt.review_case_count -ne 5 -or
            [int]$m7Receipt.external_write_count -ne 0
        ) {
            throw "M9_M7_RECEIPT_INVALID"
        }
        $receipt.m7_regression_state = "PASS"
        $receipt.steps += New-Step `
            -Name "m7_exact_head_regression" `
            -Passed $true `
            -Detail "M7 + M6 + M5 + M3 + M2 + M1 exact-head regression PASS; no live HH"

        if (-not (Test-Path -LiteralPath $M8SafeReportPath -PathType Leaf)) {
            throw "M9_ACCEPTED_M8_SAFE_REPORT_MISSING"
        }
        $m8Hash = (
            Get-FileHash -LiteralPath $M8SafeReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        if ($m8Hash -ne $ExpectedM8SafeReportSha256) {
            throw "M9_ACCEPTED_M8_SAFE_REPORT_SHA256_MISMATCH:$m8Hash"
        }
        $receipt.source_m8_safe_report_sha256 = $m8Hash
        $receipt.steps += New-Step `
            -Name "accepted_m8_decision_binding" `
            -Passed $true `
            -Detail "accepted M8 safe decision report hash matched; one REQUEST_REPLAN remains"

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M9_EXACT_HEAD_VENV_MISSING"
        }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivateReplanPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.coverage_safe_replan_cli `
            $M1ReportPath `
            $P1InputPath `
            $M8SafeReportPath `
            --expected-m1-report-sha256 $ExpectedM1ReportSha256 `
            --expected-p1-input-sha256 $ExpectedP1InputSha256 `
            --expected-m8-safe-report-sha256 $ExpectedM8SafeReportSha256 `
            --private-output $PrivateReplanPath `
            --output $SafeReportPath
        if ($LASTEXITCODE -ne 0) {
            throw "M9_REPLAN_CLI_FAILED:$LASTEXITCODE"
        }
        if (
            -not (Test-Path -LiteralPath $SafeReportPath -PathType Leaf) -or
            -not (Test-Path -LiteralPath $PrivateReplanPath -PathType Leaf)
        ) {
            throw "M9_REPLAN_ARTIFACTS_MISSING"
        }

        $safeRaw = Get-Content -LiteralPath $SafeReportPath -Raw
        $safe = $safeRaw | ConvertFrom-Json
        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "coverage-safe-replan-v1" -or
            $safe.write_mode -ne "READ_ONLY" -or
            $safe.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$safe.external_write_count -ne 0 -or
            [bool]$safe.materialization_authority -or
            [int]$safe.replan_case_count -ne 1 -or
            [int]$safe.remaining_coverage_review_case_count -ne 0
        ) {
            throw "M9_SAFE_REPORT_INVALID"
        }
        $items = @($safe.items)
        if ($items.Count -ne 1) {
            throw "M9_ITEM_COUNT_INVALID:$($items.Count)"
        }
        $item = $items[0]
        if ([string]$item.opportunity_id -ne $ExpectedOpportunityId) {
            throw "M9_OPPORTUNITY_ID_INVALID:$($item.opportunity_id)"
        }
        if ([string]$item.original_spec_id -ne $ExpectedOriginalSpecId) {
            throw "M9_ORIGINAL_SPEC_ID_INVALID:$($item.original_spec_id)"
        }
        if ([string]$item.original_plan_signature -ne $ExpectedOriginalPlanSignature) {
            throw "M9_ORIGINAL_PLAN_SIGNATURE_INVALID"
        }
        if ([int]$item.transformed_coverage_operation_count -ne 2) {
            throw "M9_TRANSFORMED_OPERATION_COUNT_INVALID:$($item.transformed_coverage_operation_count)"
        }
        if ([bool]$item.coverage_review_required) {
            throw "M9_REPLANNED_COVERAGE_REVIEW_STILL_REQUIRED"
        }
        if ([bool]$item.coverage_review_approval_reused) {
            throw "M9_OLD_COVERAGE_APPROVAL_REUSED"
        }
        if ([string]$item.replanned_spec_id -eq [string]$item.original_spec_id) {
            throw "M9_REPLANNED_SPEC_ID_UNCHANGED"
        }
        if ([string]$item.replanned_plan_signature -eq [string]$item.original_plan_signature) {
            throw "M9_REPLANNED_PLAN_SIGNATURE_UNCHANGED"
        }
        $replannedTypes = @($item.replanned_operation_type_counts.PSObject.Properties.Name)
        if ($replannedTypes -contains "SELECT" -or $replannedTypes -contains "OMIT") {
            throw "M9_COVERAGE_SENSITIVE_OPERATION_REMAINS"
        }

        foreach ($forbidden in @(
            '"text"',
            '"rationale"',
            '"requirement"',
            '"description"',
            '"company_name"',
            '"vacancy_title"',
            '"vacancy_protected_terms"'
        )) {
            if ($safeRaw.Contains($forbidden)) {
                throw "M9_SAFE_REPORT_CONTENT_SCHEMA_LEAK:$forbidden"
            }
        }

        $privateHash = (
            Get-FileHash -LiteralPath $PrivateReplanPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        if ([string]$safe.private_replan_artifact_sha256 -ne $privateHash) {
            throw "M9_PRIVATE_REPLAN_HASH_MISMATCH"
        }
        if (-not [bool]$safe.private_replan_artifact_persisted_under_runtime) {
            throw "M9_PRIVATE_RUNTIME_MARKER_FALSE"
        }

        $receipt.replan_case_count = 1
        $receipt.opportunity_id = $ExpectedOpportunityId
        $receipt.original_spec_id = $ExpectedOriginalSpecId
        $receipt.original_plan_signature = $ExpectedOriginalPlanSignature
        $receipt.replanned_spec_id = [string]$item.replanned_spec_id
        $receipt.replanned_spec_hash = [string]$item.replanned_spec_hash
        $receipt.replanned_plan_signature = [string]$item.replanned_plan_signature
        $receipt.transformed_coverage_operation_count = 2
        $receipt.remaining_coverage_review_case_count = 0
        $receipt.external_write_count = 0
        $receipt.safe_report_sha256 = (
            Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.private_replan_artifact_sha256 = $privateHash
        $receipt.steps += New-Step `
            -Name "m9_coverage_safe_replan" `
            -Passed $true `
            -Detail "OPP-0047 replanned deterministically; 2 coverage-sensitive operations converted to EMPHASIZE; no coverage approval reused; external_write_count=0"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M9_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M9_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "M9 deterministic coverage-safe replan passed for exact OPP-0047 REQUEST_REPLAN. New spec/plan identity created; no coverage approval reused, model/live HH call, materialization authority or external write occurred."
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
