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
$ReceiptPath = Join-Path $RuntimeDir "m11_effective_readiness_exact_head_receipt.json"
$ReportPath = Join-Path $RuntimeDir "m11_effective_readiness_report.json"
$M10ReceiptPath = Join-Path $RuntimeDir "m10_presentation_semantics_exact_head_receipt.json"
$M10ReportPath = Join-Path $RuntimeDir "m10_presentation_semantics_report.json"
$M10Runner = Join-Path $PSScriptRoot "verify_m10_presentation_semantics.ps1"
$RepositoryName = "RomanShe19/job-search-os"
$ExpectedM10ReportSha256 = "fb002d017c881595797de4815f216c1ee438b70e99b50fe2ea030f8a7a0d2680"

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

function Invoke-M10Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M10Runner,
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
        throw "M11_M10_REGRESSION_GATE_FAILED:$($process.ExitCode)"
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
        m10_regression_state = $null
        source_m10_report_sha256 = $null
        effective_candidate_count = $null
        semantic_identity_proven_count = $null
        coverage_gate_clear_count = $null
        source_projection_ready_count = $null
        current_freshness_ready_count = $null
        native_content_identity_ready_count = $null
        inventory_version_identity_ready_count = $null
        materialization_ready_count = $null
        report_sha256 = $null
        external_write_count = $null
        materialization_authority = $false
        steps = @()
        note = "M11 integrates accepted semantic/readiness gates only. It performs no live HH call, invents no freshness/content/inventory identity and creates no write authority."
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
            throw "M11_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M11_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M11_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        Invoke-M10Runner
        if (-not (Test-Path -LiteralPath $M10ReceiptPath -PathType Leaf)) {
            throw "M11_M10_RECEIPT_MISSING"
        }
        if (-not (Test-Path -LiteralPath $M10ReportPath -PathType Leaf)) {
            throw "M11_M10_REPORT_MISSING"
        }
        $m10Receipt = Get-Content -LiteralPath $M10ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m10Receipt.state -ne "PASS" -or
            $m10Receipt.head_sha -ne $headSha -or
            -not [bool]$m10Receipt.worktree_clean -or
            $m10Receipt.m9_regression_state -ne "PASS" -or
            [int]$m10Receipt.effective_candidate_count -ne 39 -or
            [int]$m10Receipt.source_projection_resolved_count -ne 39 -or
            [int]$m10Receipt.native_content_identity_ready_count -ne 0 -or
            [int]$m10Receipt.unresolved_expected_content_hash_count -ne 39 -or
            [int]$m10Receipt.external_write_count -ne 0 -or
            [bool]$m10Receipt.materialization_authority
        ) {
            throw "M11_M10_RECEIPT_INVALID"
        }
        $actualM10Hash = (
            Get-FileHash -LiteralPath $M10ReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        if ($actualM10Hash -ne $ExpectedM10ReportSha256) {
            throw "M11_ACCEPTED_M10_REPORT_HASH_MISMATCH:$actualM10Hash"
        }
        if ([string]$m10Receipt.report_sha256 -ne $ExpectedM10ReportSha256) {
            throw "M11_M10_RECEIPT_REPORT_HASH_MISMATCH"
        }
        $receipt.m10_regression_state = "PASS"
        $receipt.source_m10_report_sha256 = $actualM10Hash
        $receipt.steps += New-Step `
            -Name "m10_exact_head_regression" `
            -Passed $true `
            -Detail "M10 + M9 + M7 + M6 + M5 + M3 + M2 + M1 exact-head regression PASS; accepted M10 report hash matched; no live HH"

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M11_EXACT_HEAD_VENV_MISSING"
        }

        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.effective_readiness_cli `
            $M10ReportPath `
            --expected-m10-report-sha256 $ExpectedM10ReportSha256 `
            --output $ReportPath
        if ($LASTEXITCODE -ne 0) {
            throw "M11_EFFECTIVE_READINESS_CLI_FAILED:$LASTEXITCODE"
        }
        if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
            throw "M11_READINESS_REPORT_MISSING"
        }

        $reportRaw = Get-Content -LiteralPath $ReportPath -Raw
        $report = $reportRaw | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "effective-materialization-readiness-v1" -or
            $report.write_mode -ne "READ_ONLY" -or
            $report.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$report.external_write_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [int]$report.effective_candidate_count -ne 39 -or
            [int]$report.semantic_identity_proven_count -ne 39 -or
            [int]$report.coverage_gate_clear_count -ne 39 -or
            [int]$report.coverage_gate_satisfied_count -ne 4 -or
            [int]$report.coverage_gate_not_required_count -ne 35 -or
            [int]$report.source_projection_ready_count -ne 39 -or
            [int]$report.current_freshness_ready_count -ne 0 -or
            [int]$report.native_content_identity_ready_count -ne 0 -or
            [int]$report.inventory_version_identity_ready_count -ne 0 -or
            [int]$report.reusable_variant_approved_count -ne 0 -or
            [int]$report.write_surface_ready_count -ne 0 -or
            [int]$report.post_write_readback_ready_count -ne 0 -or
            [int]$report.materialization_ready_count -ne 0 -or
            [string]$report.m4_dependency_state -ne "M4_NOT_ACCEPTED_EXTERNAL_BLOCKER" -or
            [string]$report.source_m10_report_sha256 -ne $ExpectedM10ReportSha256
        ) {
            throw "M11_READINESS_REPORT_INVALID"
        }

        $items = @($report.items)
        if ($items.Count -ne 39) {
            throw "M11_ITEM_COUNT_INVALID:$($items.Count)"
        }
        $seen = @{}
        $expectedBlockers = @(
            "CURRENT_FRESHNESS_UNPROVEN",
            "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
            "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
            "HH_POST_WRITE_READBACK_UNPROVEN",
            "HH_WRITE_SURFACE_UNPROVEN"
        ) | Sort-Object
        foreach ($item in $items) {
            $opportunityId = [string]$item.opportunity_id
            if ([string]::IsNullOrWhiteSpace($opportunityId)) {
                throw "M11_ITEM_OPPORTUNITY_EMPTY"
            }
            if ($seen.ContainsKey($opportunityId)) {
                throw "M11_DUPLICATE_OPPORTUNITY:$opportunityId"
            }
            $seen[$opportunityId] = $true
            if (
                [string]$item.semantic_identity_state -ne "PROVEN_BY_ACCEPTED_M10" -or
                [string]$item.source_projection_state -ne "PROVEN_BY_ACCEPTED_M10" -or
                [string]$item.current_freshness_state -ne "UNPROVEN_CURRENT" -or
                [string]$item.native_content_identity_state -ne "UNPROVEN" -or
                [string]$item.inventory_version_identity_state -ne "UNPROVEN_M4_BLOCKED" -or
                [string]$item.reusable_variant_state -ne "NOT_APPROVED" -or
                [string]$item.write_surface_state -ne "UNPROVEN" -or
                [string]$item.post_write_readback_state -ne "UNPROVEN" -or
                [string]$item.materialization_state -ne "BLOCKED" -or
                [int]$item.external_write_count -ne 0 -or
                [bool]$item.materialization_authority
            ) {
                throw "M11_ITEM_STATE_INVALID:$opportunityId"
            }
            if ([string]$item.coverage_gate_state -notin @("SATISFIED", "NOT_REQUIRED")) {
                throw "M11_ITEM_COVERAGE_STATE_INVALID:$opportunityId"
            }
            $actualBlockers = @($item.blockers | ForEach-Object { [string]$_ } | Sort-Object)
            if (($actualBlockers -join ",") -ne ($expectedBlockers -join ",")) {
                throw "M11_ITEM_BLOCKERS_INVALID:$opportunityId"
            }
        }

        foreach ($forbidden in @(
            '"text"',
            '"rationale"',
            '"fact_refs"',
            '"requirement"',
            '"description"',
            '"company_name"',
            '"vacancy_title"',
            '"material_gaps"',
            '"checklist"',
            '"hh_resume_id"',
            '"version_token"'
        )) {
            if ($reportRaw.Contains($forbidden)) {
                throw "M11_SAFE_REPORT_SCHEMA_LEAK:$forbidden"
            }
        }

        $receipt.effective_candidate_count = 39
        $receipt.semantic_identity_proven_count = 39
        $receipt.coverage_gate_clear_count = 39
        $receipt.source_projection_ready_count = 39
        $receipt.current_freshness_ready_count = 0
        $receipt.native_content_identity_ready_count = 0
        $receipt.inventory_version_identity_ready_count = 0
        $receipt.materialization_ready_count = 0
        $receipt.external_write_count = 0
        $receipt.materialization_authority = $false
        $receipt.report_sha256 = (
            Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.steps += New-Step `
            -Name "m11_effective_readiness" `
            -Passed $true `
            -Detail "39/39 accepted M10 semantic identities, coverage gates and source projections integrated; 0/39 materialization-ready; freshness/native-content/M4-inventory/write/readback remain explicit blockers; external_write_count=0"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M11_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M11_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "M11 effective readiness integration passed. Accepted M10 semantic/coverage/source-projection gates are clear for all 39 effective plans, while current freshness, HH-native content identity, M4 inventory/version identity, write surface and post-write readback remain unproven; no external write occurred."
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
        Write-Host "STOPPED_SAFE: $($receipt.note). Receipt: $ReceiptPath"
        exit 2
    }
}
finally {
    Pop-Location
}
