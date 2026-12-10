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
$ReceiptPath = Join-Path $RuntimeDir "m6_hh_field_ownership_exact_head_receipt.json"
$ReportPath = Join-Path $RuntimeDir "m6_hh_field_ownership_report.json"
$M5ReceiptPath = Join-Path $RuntimeDir "m5_render_contract_exact_head_receipt.json"
$M5Runner = Join-Path $PSScriptRoot "verify_m5_render_contract.ps1"
$RepositoryName = "RomanShe19/job-search-os"
$ExpectedM1ReportSha256 = "427ac0fa6028be427fc2088430fc78996110742730708ea9b0d072a86707851d"
$ExpectedP1InputSha256 = "8b41400863fd4b798783efa880df630a9bfb0e320a7f25ff143b45c910d3a722"

if ([string]::IsNullOrWhiteSpace($M1ReportPath)) {
    $M1ReportPath = Join-Path $RuntimeDir "p1-dry-run-v5.json"
}
if ([string]::IsNullOrWhiteSpace($P1InputPath)) {
    $P1InputPath = Join-Path $env:LOCALAPPDATA "JobSearchOS\resume-adaptation-eval\p1-input-2026-09-10.json"
}
if ([string]::IsNullOrWhiteSpace($VerificationRoot)) {
    $VerificationRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\hh_verification"
}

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
        [int]$Depth = 14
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

function Invoke-M5Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M5Runner,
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
        throw "M6_M5_REGRESSION_GATE_FAILED:$($process.ExitCode)"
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
        m5_regression_state = $null
        candidate_count = $null
        baseline_section_count = $null
        baseline_unresolved_section_count = $null
        baseline_field_key_unproven_section_count = $null
        operation_count = $null
        shared_profile_operation_count = $null
        unresolved_target_operation_count = $null
        field_key_unproven_operation_count = $null
        report_sha256 = $null
        external_write_count = $null
        materialization_authority = $false
        steps = @()
        note = "M6 is offline conceptual HH field ownership/isolation analysis only; it performs no live HH call or external write."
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
            throw "M6_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M6_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M6_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        Invoke-M5Runner
        if (-not (Test-Path -LiteralPath $M5ReceiptPath -PathType Leaf)) {
            throw "M6_M5_RECEIPT_MISSING"
        }
        $m5Receipt = Get-Content -LiteralPath $M5ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m5Receipt.state -ne "PASS" -or
            $m5Receipt.head_sha -ne $headSha -or
            -not [bool]$m5Receipt.worktree_clean -or
            [int]$m5Receipt.candidate_count -ne 39 -or
            [int]$m5Receipt.external_write_count -ne 0 -or
            [bool]$m5Receipt.materialization_authority
        ) {
            throw "M6_M5_RECEIPT_INVALID"
        }
        $receipt.m5_regression_state = "PASS"
        $receipt.steps += New-Step `
            -Name "m5_exact_head_regression" `
            -Passed $true `
            -Detail "M5 + M3 + M2 + M1 exact-head regression PASS; no live HH"

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M6_EXACT_HEAD_VENV_MISSING"
        }

        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.hh_native_field_contract_cli `
            $M1ReportPath `
            $P1InputPath `
            --expected-candidates 39 `
            --expected-m1-report-sha256 $ExpectedM1ReportSha256 `
            --expected-p1-input-sha256 $ExpectedP1InputSha256 `
            --output $ReportPath
        if ($LASTEXITCODE -ne 0) {
            throw "M6_FIELD_CONTRACT_CLI_FAILED:$LASTEXITCODE"
        }
        if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
            throw "M6_FIELD_CONTRACT_REPORT_MISSING"
        }

        $reportRaw = Get-Content -LiteralPath $ReportPath -Raw
        $report = $reportRaw | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.write_mode -ne "READ_ONLY" -or
            $report.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$report.external_write_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [int]$report.candidate_count -ne 39 -or
            [int]$report.baseline_section_count -le 0 -or
            [int]$report.baseline_unresolved_section_count -le 0 -or
            [int]$report.operation_count -le 0 -or
            [int]$report.shared_profile_operation_count -le 0
        ) {
            throw "M6_FIELD_CONTRACT_REPORT_INVALID"
        }

        $expectedSectionCount = [int]$report.baseline_section_count
        foreach ($item in @($report.items)) {
            if ($null -ne $item.expected_content_hash) {
                throw "M6_EXPECTED_CONTENT_HASH_PREMATURE:$($item.opportunity_id)"
            }
            if ([bool]$item.materialization_authority) {
                throw "M6_ITEM_MATERIALIZATION_AUTHORITY_TRUE:$($item.opportunity_id)"
            }
            if ([int]$item.external_write_count -ne 0) {
                throw "M6_ITEM_EXTERNAL_WRITE_NONZERO:$($item.opportunity_id)"
            }
            if ($item.source_contract_ref -ne "hh-native-field-ownership-v1") {
                throw "M6_ITEM_CONTRACT_REF_INVALID:$($item.opportunity_id)"
            }
            if ([int]$item.section_count -ne $expectedSectionCount) {
                throw "M6_ITEM_BASELINE_SECTION_COUNT_DRIFT:$($item.opportunity_id)"
            }
            $blockers = @($item.blockers | ForEach-Object { [string]$_ })
            if ($blockers -notcontains "HH_WRITE_SURFACE_UNPROVEN") {
                throw "M6_ITEM_WRITE_SURFACE_NOT_BLOCKED:$($item.opportunity_id)"
            }
            if ($blockers -notcontains "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN") {
                throw "M6_ITEM_CONTENT_IDENTITY_NOT_BLOCKED:$($item.opportunity_id)"
            }
            if ($blockers -notcontains "HH_FIELD_TARGET_UNRESOLVED") {
                throw "M6_ITEM_UNRESOLVED_BASELINE_MAPPING_HIDDEN:$($item.opportunity_id)"
            }
        }

        if (
            $reportRaw.Contains('"text"') -or
            $reportRaw.Contains('"proposed_text"') -or
            $reportRaw.Contains('"rationale"') -or
            $reportRaw.Contains('"fact_refs"')
        ) {
            throw "M6_REPORT_RESUME_CONTENT_SCHEMA_LEAK"
        }

        $receipt.candidate_count = [int]$report.candidate_count
        $receipt.baseline_section_count = [int]$report.baseline_section_count
        $receipt.baseline_unresolved_section_count = [int]$report.baseline_unresolved_section_count
        $receipt.baseline_field_key_unproven_section_count = [int]$report.baseline_field_key_unproven_section_count
        $receipt.operation_count = [int]$report.operation_count
        $receipt.shared_profile_operation_count = [int]$report.shared_profile_operation_count
        $receipt.unresolved_target_operation_count = [int]$report.unresolved_target_operation_count
        $receipt.field_key_unproven_operation_count = [int]$report.field_key_unproven_operation_count
        $receipt.external_write_count = 0
        $receipt.report_sha256 = (
            Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.steps += New-Step `
            -Name "m6_field_ownership_dry_run" `
            -Passed $true `
            -Detail "39/39 assessed; baseline + operation field ownership bound; unresolved mappings and shared-profile isolation explicit; external_write_count=0"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M6_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M6_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "M6 zero-write HH field ownership/isolation foundation passed. No live HH call or external write occurred. Baseline unresolved targets, exact machine field keys, write surfaces and native content identity remain intentionally unproven."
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
