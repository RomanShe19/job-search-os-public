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
$ReceiptPath = Join-Path $RuntimeDir "m5_render_contract_exact_head_receipt.json"
$ReportPath = Join-Path $RuntimeDir "m5_render_contract_report.json"
$M3ReceiptPath = Join-Path $RuntimeDir "m3_inventory_foundation_exact_head_receipt.json"
$M3Runner = Join-Path $PSScriptRoot "verify_m3_inventory_foundation.ps1"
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

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    $json = $Receipt | ConvertTo-Json -Depth 12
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

function Invoke-M3Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M3Runner,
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
        throw "M5_M3_REGRESSION_GATE_FAILED:$($process.ExitCode)"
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
        m3_regression_state = $null
        source_m1_report_sha256 = $null
        source_p1_input_sha256 = $null
        render_contract_report_sha256 = $null
        candidate_count = $null
        canonical_projection_resolved_count = $null
        channel_content_identity_ready_count = $null
        hh_native_field_mapping_unresolved_count = $null
        unresolved_expected_content_hash_count = $null
        external_write_count = $null
        materialization_authority = $false
        steps = @()
        note = "M5 is zero-write render/content-identity analysis only; it does not call live HH or authorize materialization."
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
            throw "M5_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M5_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M5_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        Invoke-M3Runner
        if (-not (Test-Path -LiteralPath $M3ReceiptPath -PathType Leaf)) {
            throw "M5_M3_RECEIPT_MISSING"
        }
        $m3Receipt = Get-Content -LiteralPath $M3ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m3Receipt.state -ne "PASS" -or
            $m3Receipt.head_sha -ne $headSha -or
            -not [bool]$m3Receipt.worktree_clean -or
            [int]$m3Receipt.external_write_count -ne 0
        ) {
            throw "M5_M3_RECEIPT_INVALID"
        }
        $receipt.m3_regression_state = "PASS"
        $receipt.steps += New-Step `
            -Name "m3_exact_head_regression" `
            -Passed $true `
            -Detail "M3 + M2 + M1 exact-head compile/full-pytest/Ruff regression PASS"

        $m1Hash = (Get-FileHash -LiteralPath $M1ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $inputHash = (Get-FileHash -LiteralPath $P1InputPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($m1Hash -ne $ExpectedM1ReportSha256) {
            throw "M5_M1_REPORT_SHA256_MISMATCH:$m1Hash"
        }
        if ($inputHash -ne $ExpectedP1InputSha256) {
            throw "M5_P1_INPUT_SHA256_MISMATCH:$inputHash"
        }
        $receipt.source_m1_report_sha256 = $m1Hash
        $receipt.source_p1_input_sha256 = $inputHash
        $receipt.steps += New-Step `
            -Name "accepted_source_hashes" `
            -Passed $true `
            -Detail "accepted M1 report + P1 input hashes matched"

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M5_EXACT_HEAD_VENV_MISSING"
        }
        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.render_contract_cli `
            $M1ReportPath `
            $P1InputPath `
            --expected-candidates 39 `
            --expected-m1-report-sha256 $ExpectedM1ReportSha256 `
            --expected-p1-input-sha256 $ExpectedP1InputSha256 `
            --output $ReportPath
        if ($LASTEXITCODE -ne 0) {
            throw "M5_RENDER_CONTRACT_CLI_FAILED:$LASTEXITCODE"
        }
        if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
            throw "M5_RENDER_CONTRACT_REPORT_MISSING"
        }
        $report = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.write_mode -ne "READ_ONLY" -or
            $report.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$report.external_write_count -ne 0 -or
            [int]$report.candidate_count -ne 39 -or
            [int]$report.channel_content_identity_ready_count -ne 0
        ) {
            throw "M5_RENDER_CONTRACT_REPORT_INVALID"
        }
        $mappingBlockers = [int]$report.summary.blocker_hh_native_field_mapping_unresolved
        if ($mappingBlockers -ne 39) {
            throw "M5_HH_NATIVE_FIELD_MAPPING_BLOCKER_COUNT_INVALID:$mappingBlockers"
        }
        $items = @($report.items)
        if ($items.Count -ne 39) {
            throw "M5_RENDER_CONTRACT_ITEM_COUNT_INVALID:$($items.Count)"
        }
        $unresolvedExpectedContentHashCount = 0
        foreach ($item in $items) {
            if ($null -ne $item.expected_content_hash) {
                throw "M5_EXPECTED_CONTENT_HASH_PREMATURELY_RESOLVED:$($item.opportunity_id)"
            }
            $unresolvedExpectedContentHashCount += 1
            if ([bool]$item.materialization_authority) {
                throw "M5_ITEM_MATERIALIZATION_AUTHORITY_TRUE:$($item.opportunity_id)"
            }
            if ([int]$item.external_write_count -ne 0) {
                throw "M5_ITEM_EXTERNAL_WRITE_COUNT_NONZERO:$($item.opportunity_id)"
            }
            if (-not ([string]$item.render_input_hash).StartsWith("sha256:")) {
                throw "M5_RENDER_INPUT_HASH_INVALID:$($item.opportunity_id)"
            }
            if ([string]$item.source_contract_ref -ne "hh-native-render-contract-v1") {
                throw "M5_SOURCE_CONTRACT_REF_INVALID:$($item.opportunity_id)"
            }
        }
        $receipt.candidate_count = [int]$report.candidate_count
        $receipt.canonical_projection_resolved_count = [int]$report.canonical_projection_resolved_count
        $receipt.channel_content_identity_ready_count = [int]$report.channel_content_identity_ready_count
        $receipt.hh_native_field_mapping_unresolved_count = $mappingBlockers
        $receipt.unresolved_expected_content_hash_count = $unresolvedExpectedContentHashCount
        $receipt.external_write_count = 0
        $receipt.render_contract_report_sha256 = (
            Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.steps += New-Step `
            -Name "m5_render_contract_dry_run" `
            -Passed $true `
            -Detail "39/39 assessed; exact render-input identities emitted; all expected_content_hash values remain null; HH-native content identity remains blocked; external_write_count=0"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M5_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M5_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "M5 zero-write render-contract foundation passed. No live HH call or external write occurred. The assessment intentionally leaves HH-native expected_content_hash unresolved until an accepted field/template mapping exists."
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
