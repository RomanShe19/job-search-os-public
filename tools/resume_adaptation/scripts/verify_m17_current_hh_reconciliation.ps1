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
$ReceiptPath = Join-Path $RuntimeDir "m17_current_hh_reconciliation_exact_head_receipt.json"
$PrivateReportPath = Join-Path $RuntimeDir "m17_current_hh_reconciliation.local.json"
$SafeReportPath = Join-Path $RuntimeDir "m17_current_hh_reconciliation_safe_report.json"
$M11ReportPath = Join-Path $RuntimeDir "m11_effective_readiness_report.json"
$M16ReceiptPath = Join-Path $RuntimeDir "m16_first_write_foundations_exact_head_receipt.json"
$M16Runner = Join-Path $PSScriptRoot "verify_m16_first_write_foundations.ps1"
$ExpectedM11ReportSha256 = "d992e6db2b5636b70fbf1368d81c52014def01765f3f61b71d5951f7a6abb548"
$ExpectedM1ReportSha256 = "427ac0fa6028be427fc2088430fc78996110742730708ea9b0d072a86707851d"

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
    [System.IO.File]::WriteAllText(
        $ReceiptPath,
        ($Receipt | ConvertTo-Json -Depth 14) + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
}

function New-Step {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Detail
    )
    return [ordered]@{
        name = $Name
        passed = $true
        detail = $Detail
        completed_at = [DateTimeOffset]::UtcNow.ToString("o")
    }
}

function Assert-Hash {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Expected,
        [Parameter(Mandatory = $true)][string]$Label
    )
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "${Label}_MISSING:$Path"
    }
    $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Expected) {
        throw "${Label}_SHA256_MISMATCH:$actual"
    }
    return $actual
}

function Invoke-M16 {
    $args = @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $M16Runner,
        "-M1ReportPath", $M1ReportPath,
        "-P1InputPath", $P1InputPath,
        "-VerificationRoot", $VerificationRoot,
        "-M8SafeReportPath", $M8SafeReportPath
    )
    $process = Start-Process -FilePath "powershell.exe" -ArgumentList $args -Wait -PassThru -NoNewWindow
    if ($process.ExitCode -ne 0) {
        throw "M17_M16_REGRESSION_GATE_FAILED:$($process.ExitCode)"
    }
}

Push-Location $PackageRoot
try {
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    $receipt = [ordered]@{
        schema_version = 1
        repository = "RomanShe19/job-search-os"
        generated_at = [DateTimeOffset]::UtcNow.ToString("o")
        state = "STARTED"
        head_sha = $null
        worktree_clean = $false
        m16_regression_state = $null
        source_m11_report_sha256 = $null
        source_m1_report_sha256 = $null
        target_count = $null
        live_unchanged_reused_count = $null
        live_changed_count = $null
        live_changed_replanned_count = $null
        live_changed_not_plannable_count = $null
        terminal_count = $null
        current_planning_ready_count = $null
        replacement_review_required_count = $null
        replacement_no_review_required_count = $null
        safe_report_sha256 = $null
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M17 reconciles the already-acquired targeted exact HH evidence; it performs no HH request, Pipeline write, HH mutation or materialization."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M17_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M17_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M17_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Detail $headSha

        Invoke-M16
        $m16 = Get-Content -LiteralPath $M16ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m16.state -ne "PASS" -or
            $m16.head_sha -ne $headSha -or
            -not [bool]$m16.worktree_clean -or
            $m16.m13_regression_state -ne "PASS" -or
            [int]$m16.effective_candidate_count -ne 39 -or
            [int]$m16.external_write_count -ne 0 -or
            [bool]$m16.materialization_authority -or
            [bool]$m16.mutation_authority
        ) { throw "M17_M16_RECEIPT_INVALID" }
        $receipt.m16_regression_state = "PASS"
        $receipt.steps += New-Step -Name "m16_exact_head_regression" -Detail "M16→M1 regression and full Python quality gates PASS; no M4/live HH"

        $receipt.source_m11_report_sha256 = Assert-Hash -Path $M11ReportPath -Expected $ExpectedM11ReportSha256 -Label "M11_REPORT"
        $receipt.source_m1_report_sha256 = Assert-Hash -Path $M1ReportPath -Expected $ExpectedM1ReportSha256 -Label "M1_REPORT"

        $shortSha = $headSha.Substring(0, 12)
        $venvPython = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha\Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) { throw "M17_EXACT_HEAD_VENV_MISSING" }

        $asOf = [DateTimeOffset]::UtcNow.ToString("o")
        Remove-Item -LiteralPath $PrivateReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.current_hh_reconciliation_cli `
            $M11ReportPath $M1ReportPath $P1InputPath `
            --verification-root $VerificationRoot `
            --expected-m11-report-sha256 $ExpectedM11ReportSha256 `
            --expected-m1-report-sha256 $ExpectedM1ReportSha256 `
            --expected-unchanged-count 34 `
            --expected-changed-count 5 `
            --as-of $asOf `
            --private-output $PrivateReportPath `
            --safe-output $SafeReportPath
        if ($LASTEXITCODE -ne 0) { throw "M17_RECONCILIATION_CLI_FAILED:$LASTEXITCODE" }

        if (-not (Test-Path -LiteralPath $PrivateReportPath -PathType Leaf)) { throw "M17_PRIVATE_REPORT_MISSING" }
        if (-not (Test-Path -LiteralPath $SafeReportPath -PathType Leaf)) { throw "M17_SAFE_REPORT_MISSING" }
        $raw = Get-Content -LiteralPath $SafeReportPath -Raw
        $safe = $raw | ConvertFrom-Json
        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "current-hh-plan-reconciliation-v1" -or
            $safe.write_mode -ne "READ_ONLY" -or
            $safe.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$safe.target_count -ne 39 -or
            [int]$safe.live_unchanged_reused_count -ne 34 -or
            [int]$safe.live_changed_count -ne 5 -or
            ([int]$safe.live_changed_replanned_count + [int]$safe.live_changed_not_plannable_count) -ne 5 -or
            [int]$safe.terminal_count -ne 0 -or
            [int]$safe.external_write_count -ne 0 -or
            [int]$safe.pipeline_write_count -ne 0 -or
            [int]$safe.hh_mutation_count -ne 0 -or
            [bool]$safe.materialization_authority -or
            [bool]$safe.mutation_authority
        ) { throw "M17_SAFE_REPORT_INVALID" }
        $items = @($safe.items)
        if ($items.Count -ne 39) { throw "M17_SAFE_ITEM_COUNT_INVALID:$($items.Count)" }
        $seen = @{}
        foreach ($item in $items) {
            $opportunityId = [string]$item.opportunity_id
            if ([string]::IsNullOrWhiteSpace($opportunityId) -or $seen.ContainsKey($opportunityId)) {
                throw "M17_SAFE_OPPORTUNITY_ID_INVALID:$opportunityId"
            }
            $seen[$opportunityId] = $true
            if ([int]$item.external_write_count -ne 0 -or [bool]$item.materialization_authority) {
                throw "M17_SAFE_ITEM_AUTHORITY_INVALID:$opportunityId"
            }
        }
        $forbidden = '"(vacancy_id|vacancy_source_url|exact_url|title|company_name|requirement|description|cover_letter|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi)"\s*:'
        if ($raw -match $forbidden) { throw "M17_SAFE_REPORT_FORBIDDEN_KEY:$($Matches[1])" }

        $receipt.target_count = 39
        $receipt.live_unchanged_reused_count = [int]$safe.live_unchanged_reused_count
        $receipt.live_changed_count = [int]$safe.live_changed_count
        $receipt.live_changed_replanned_count = [int]$safe.live_changed_replanned_count
        $receipt.live_changed_not_plannable_count = [int]$safe.live_changed_not_plannable_count
        $receipt.terminal_count = [int]$safe.terminal_count
        $receipt.current_planning_ready_count = [int]$safe.current_planning_ready_count
        $receipt.replacement_review_required_count = [int]$safe.replacement_review_required_count
        $receipt.replacement_no_review_required_count = [int]$safe.replacement_no_review_required_count
        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.steps += New-Step -Name "m17_current_hh_reconciliation" -Detail "34 compatible plans rebound to fresh exact evidence; 5 changed vacancies independently re-evaluated, with replacement specs only where current planning remains valid"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) { throw "M17_HEAD_MOVED_DURING_GATE" }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) { throw "M17_WORKTREE_MUTATED_DURING_GATE" }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Detail $headAfter

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host (($receipt | ConvertTo-Json -Compress -Depth 8))
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.note = [string]$_.Exception.Message
        Write-Receipt -Receipt $receipt
        [Console]::Error.WriteLine(($receipt | ConvertTo-Json -Compress -Depth 8))
        exit 2
    }
}
finally {
    Pop-Location
}
