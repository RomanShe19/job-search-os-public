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
$ReceiptPath = Join-Path $RuntimeDir "m10_presentation_semantics_exact_head_receipt.json"
$ReportPath = Join-Path $RuntimeDir "m10_presentation_semantics_report.json"
$M9ReceiptPath = Join-Path $RuntimeDir "m9_coverage_safe_replan_exact_head_receipt.json"
$M9SafeReportPath = Join-Path $RuntimeDir "m9_coverage_safe_replan_report.json"
$M9PrivatePath = Join-Path $PrivateDir "m9_coverage_safe_replan.local.json"
$M9Runner = Join-Path $PSScriptRoot "verify_m9_coverage_safe_replan.ps1"
$RepositoryName = "RomanShe19/job-search-os"
$ExpectedM1ReportSha256 = "427ac0fa6028be427fc2088430fc78996110742730708ea9b0d072a86707851d"
$ExpectedP1InputSha256 = "8b41400863fd4b798783efa880df630a9bfb0e320a7f25ff143b45c910d3a722"
$ExpectedM8SafeReportSha256 = "5c73c2c1b9270fa3c0dcba6d694b08ff8170561b9d675dac7e3d7cd92f73c56a"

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

function Invoke-M9Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M9Runner,
        "-M1ReportPath", $M1ReportPath,
        "-P1InputPath", $P1InputPath,
        "-VerificationRoot", $VerificationRoot,
        "-M8SafeReportPath", $M8SafeReportPath
    )
    $process = Start-Process `
        -FilePath "powershell.exe" `
        -ArgumentList $arguments `
        -Wait `
        -PassThru `
        -NoNewWindow
    if ($process.ExitCode -ne 0) {
        throw "M10_M9_REGRESSION_GATE_FAILED:$($process.ExitCode)"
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
        m9_regression_state = $null
        effective_candidate_count = $null
        m9_replacement_count = $null
        coverage_approval_bound_count = $null
        source_projection_resolved_count = $null
        native_content_identity_ready_count = $null
        unresolved_expected_content_hash_count = $null
        operation_type_counts = $null
        report_sha256 = $null
        external_write_count = $null
        materialization_authority = $false
        steps = @()
        note = "M10 resolves source-presentation semantics only; no live HH call, external write or native content authority is created."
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
            throw "M10_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M10_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M10_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        if (-not (Test-Path -LiteralPath $M8SafeReportPath -PathType Leaf)) {
            throw "M10_M8_SAFE_REPORT_MISSING"
        }
        $actualM8Hash = (
            Get-FileHash -LiteralPath $M8SafeReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        if ($actualM8Hash -ne $ExpectedM8SafeReportSha256) {
            throw "M10_M8_SAFE_REPORT_HASH_MISMATCH:$actualM8Hash"
        }

        Invoke-M9Runner
        if (-not (Test-Path -LiteralPath $M9ReceiptPath -PathType Leaf)) {
            throw "M10_M9_RECEIPT_MISSING"
        }
        $m9Receipt = Get-Content -LiteralPath $M9ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m9Receipt.state -ne "PASS" -or
            $m9Receipt.head_sha -ne $headSha -or
            -not [bool]$m9Receipt.worktree_clean -or
            $m9Receipt.m7_regression_state -ne "PASS" -or
            [int]$m9Receipt.replan_case_count -ne 1 -or
            [string]$m9Receipt.opportunity_id -ne "OPP-0047" -or
            [int]$m9Receipt.transformed_coverage_operation_count -ne 2 -or
            [int]$m9Receipt.external_write_count -ne 0 -or
            [bool]$m9Receipt.materialization_authority
        ) {
            throw "M10_M9_RECEIPT_INVALID"
        }
        $receipt.m9_regression_state = "PASS"
        $receipt.steps += New-Step `
            -Name "m9_exact_head_regression" `
            -Passed $true `
            -Detail "M9 + M7 + M6 + M5 + M3 + M2 + M1 exact-head regression PASS; no M8 re-review and no live HH"

        foreach ($path in @($M9SafeReportPath, $M9PrivatePath)) {
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
                throw "M10_M9_ARTIFACT_MISSING:$path"
            }
        }

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M10_EXACT_HEAD_VENV_MISSING"
        }

        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.presentation_semantics_cli `
            $M1ReportPath `
            $P1InputPath `
            $M8SafeReportPath `
            $M9SafeReportPath `
            $M9PrivatePath `
            --expected-m1-report-sha256 $ExpectedM1ReportSha256 `
            --expected-p1-input-sha256 $ExpectedP1InputSha256 `
            --expected-m8-safe-report-sha256 $ExpectedM8SafeReportSha256 `
            --output $ReportPath
        if ($LASTEXITCODE -ne 0) {
            throw "M10_PRESENTATION_SEMANTICS_CLI_FAILED:$LASTEXITCODE"
        }
        if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
            throw "M10_PRESENTATION_REPORT_MISSING"
        }

        $reportRaw = Get-Content -LiteralPath $ReportPath -Raw
        $report = $reportRaw | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "fact-presentation-semantics-v1" -or
            $report.write_mode -ne "READ_ONLY" -or
            $report.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$report.external_write_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [int]$report.effective_candidate_count -ne 39 -or
            [int]$report.m9_replacement_count -ne 1 -or
            [int]$report.coverage_approval_bound_count -ne 4 -or
            [int]$report.source_projection_resolved_count -ne 39 -or
            [int]$report.native_content_identity_ready_count -ne 0 -or
            [int]$report.unresolved_expected_content_hash_count -ne 39
        ) {
            throw "M10_PRESENTATION_REPORT_INVALID"
        }

        $counts = $report.operation_type_counts
        if (
            [int]$counts.EMPHASIZE -ne 127 -or
            [int]$counts.SELECT -ne 4 -or
            [int]$counts.REORDER -ne 8
        ) {
            throw "M10_OPERATION_TYPE_COUNTS_UNEXPECTED"
        }
        $countKeys = @($counts.PSObject.Properties.Name | Sort-Object)
        if (($countKeys -join ",") -ne "EMPHASIZE,REORDER,SELECT") {
            throw "M10_OPERATION_TYPE_KEYS_UNEXPECTED:$($countKeys -join ',')"
        }

        $items = @($report.items)
        if ($items.Count -ne 39) {
            throw "M10_ITEM_COUNT_INVALID:$($items.Count)"
        }
        $seen = @{}
        $approvalBound = 0
        $replaced = 0
        foreach ($item in $items) {
            $opportunityId = [string]$item.opportunity_id
            if ([string]::IsNullOrWhiteSpace($opportunityId)) {
                throw "M10_ITEM_OPPORTUNITY_EMPTY"
            }
            if ($seen.ContainsKey($opportunityId)) {
                throw "M10_DUPLICATE_OPPORTUNITY:$opportunityId"
            }
            $seen[$opportunityId] = $true
            if ([bool]$item.coverage_approval_bound) {
                $approvalBound += 1
            }
            if ([string]$item.spec_origin -eq "M9_REPLANNED") {
                $replaced += 1
                if ($opportunityId -ne "OPP-0047") {
                    throw "M10_UNEXPECTED_M9_REPLACEMENT:$opportunityId"
                }
            } elseif ([string]$item.spec_origin -ne "M1_ACCEPTED") {
                throw "M10_SPEC_ORIGIN_INVALID:$opportunityId"
            }
            if ([string]$item.source_projection_hash -notmatch "^sha256:[0-9a-f]{64}$") {
                throw "M10_PROJECTION_HASH_INVALID:$opportunityId"
            }
            if ($null -ne $item.expected_content_hash) {
                throw "M10_EXPECTED_CONTENT_HASH_PREMATURE:$opportunityId"
            }
            if ([bool]$item.native_content_identity_ready) {
                throw "M10_NATIVE_CONTENT_IDENTITY_PREMATURE:$opportunityId"
            }
            if ([int]$item.external_write_count -ne 0) {
                throw "M10_ITEM_EXTERNAL_WRITE_NONZERO:$opportunityId"
            }
            if ([bool]$item.materialization_authority) {
                throw "M10_ITEM_MATERIALIZATION_AUTHORITY_TRUE:$opportunityId"
            }
            $blockers = @($item.native_blockers | ForEach-Object { [string]$_ } | Sort-Object)
            $expectedBlockers = @(
                "HH_NATIVE_FIELD_MAPPING_UNRESOLVED",
                "HH_NATIVE_PRESENTATION_MAPPING_UNRESOLVED",
                "HH_NATIVE_SERIALIZATION_UNRESOLVED"
            ) | Sort-Object
            if (($blockers -join ",") -ne ($expectedBlockers -join ",")) {
                throw "M10_NATIVE_BLOCKERS_INVALID:$opportunityId"
            }
        }
        if ($approvalBound -ne 4) {
            throw "M10_APPROVAL_BOUND_ITEM_COUNT_INVALID:$approvalBound"
        }
        if ($replaced -ne 1) {
            throw "M10_REPLACED_ITEM_COUNT_INVALID:$replaced"
        }

        foreach ($forbidden in @(
            '"text"',
            '"rationale"',
            '"fact_refs"',
            '"vacancy_requirement_refs"',
            '"proposed_text"',
            '"company_name"',
            '"vacancy_title"',
            '"requirement"',
            '"description"'
        )) {
            if ($reportRaw.Contains($forbidden)) {
                throw "M10_SAFE_REPORT_CONTENT_SCHEMA_LEAK:$forbidden"
            }
        }

        $receipt.effective_candidate_count = 39
        $receipt.m9_replacement_count = 1
        $receipt.coverage_approval_bound_count = 4
        $receipt.source_projection_resolved_count = 39
        $receipt.native_content_identity_ready_count = 0
        $receipt.unresolved_expected_content_hash_count = 39
        $receipt.operation_type_counts = $report.operation_type_counts
        $receipt.external_write_count = 0
        $receipt.materialization_authority = $false
        $receipt.report_sha256 = (
            Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.steps += New-Step `
            -Name "m10_presentation_semantics" `
            -Passed $true `
            -Detail "39/39 effective specs received deterministic source-presentation projection; 4 exact M8 approvals bound; OPP-0047 M9 replacement applied; native HH content identity remains unresolved; external_write_count=0"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M10_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M10_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "M10 deterministic source-presentation semantics passed for the effective 39-plan cohort. Source projection identity is proven, but HH-native field/presentation/serialization identity remains intentionally unresolved."
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "Receipt: $ReceiptPath"
        Write-Host "Safe report: $ReportPath"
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
        Write-Error "STOPPED_SAFE: $($receipt.note). Receipt: $ReceiptPath"
        exit 2
    }
}
finally {
    Pop-Location
}
