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
$ReceiptPath = Join-Path $RuntimeDir "m13_materialization_freshness_exact_head_receipt.json"
$ReportPath = Join-Path $RuntimeDir "m13_materialization_freshness_report.json"
$M12ReceiptPath = Join-Path $RuntimeDir "m12_reusable_variant_proposals_exact_head_receipt.json"
$M12ReportPath = Join-Path $RuntimeDir "m12_reusable_variant_proposals_report.json"
$M11ReportPath = Join-Path $RuntimeDir "m11_effective_readiness_report.json"
$M12Runner = Join-Path $PSScriptRoot "verify_m12_reusable_variant_proposals.ps1"
$ExpectedM12ReportSha256 = "78642323f5f6f192e9ab22e599b87da754ea5ba6a1d129bc2ece27c17bd861ed"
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

function Invoke-M12 {
    $args = @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $M12Runner,
        "-M1ReportPath", $M1ReportPath,
        "-P1InputPath", $P1InputPath,
        "-VerificationRoot", $VerificationRoot,
        "-M8SafeReportPath", $M8SafeReportPath
    )
    $process = Start-Process -FilePath "powershell.exe" -ArgumentList $args -Wait -PassThru -NoNewWindow
    if ($process.ExitCode -ne 0) {
        throw "M13_M12_REGRESSION_GATE_FAILED:$($process.ExitCode)"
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
        m12_regression_state = $null
        source_m12_report_sha256 = $null
        source_m11_report_sha256 = $null
        source_m1_report_sha256 = $null
        as_of = $null
        effective_candidate_count = $null
        loaded_current_evidence_count = $null
        current_freshness_ready_count = $null
        current_freshness_blocked_count = $null
        materialization_ready_count = 0
        report_sha256 = $null
        external_write_count = 0
        materialization_authority = $false
        steps = @()
        note = "M13 resolves current vacancy freshness only; no network request, external write or materialization authority is created."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M13_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M13_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M13_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Detail $headSha

        Invoke-M12
        $m12 = Get-Content -LiteralPath $M12ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m12.state -ne "PASS" -or
            $m12.head_sha -ne $headSha -or
            -not [bool]$m12.worktree_clean -or
            $m12.m11_regression_state -ne "PASS" -or
            [int]$m12.effective_candidate_count -ne 39 -or
            [int]$m12.grouped_opportunity_count -ne 39 -or
            [int]$m12.human_review_candidate_group_count -ne 0 -or
            [int]$m12.reusable_variant_approved_count -ne 0 -or
            [int]$m12.external_write_count -ne 0 -or
            [bool]$m12.materialization_authority -or
            [bool]$m12.human_variant_approval_authority
        ) { throw "M13_M12_RECEIPT_INVALID" }

        $receipt.source_m12_report_sha256 = Assert-Hash -Path $M12ReportPath -Expected $ExpectedM12ReportSha256 -Label "M12_REPORT"
        $receipt.source_m11_report_sha256 = Assert-Hash -Path $M11ReportPath -Expected $ExpectedM11ReportSha256 -Label "M11_REPORT"
        $receipt.source_m1_report_sha256 = Assert-Hash -Path $M1ReportPath -Expected $ExpectedM1ReportSha256 -Label "M1_REPORT"
        if ([string]$m12.report_sha256 -ne $ExpectedM12ReportSha256) { throw "M13_M12_RECEIPT_REPORT_HASH_MISMATCH" }
        $receipt.m12_regression_state = "PASS"
        $receipt.steps += New-Step -Name "m12_exact_head_regression" -Detail "M12→M1 accepted offline chain PASS; no M4/live HH"

        $shortSha = $headSha.Substring(0, 12)
        $venvPython = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha\Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) { throw "M13_EXACT_HEAD_VENV_MISSING" }

        $asOf = [DateTimeOffset]::UtcNow.ToString("o")
        $receipt.as_of = $asOf
        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.materialization_freshness_cli `
            $M11ReportPath $M1ReportPath `
            --verification-root $VerificationRoot `
            --expected-m11-report-sha256 $ExpectedM11ReportSha256 `
            --expected-m1-report-sha256 $ExpectedM1ReportSha256 `
            --as-of $asOf `
            --output $ReportPath
        if ($LASTEXITCODE -ne 0) { throw "M13_FRESHNESS_CLI_FAILED:$LASTEXITCODE" }

        $raw = Get-Content -LiteralPath $ReportPath -Raw
        $report = $raw | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "current-materialization-freshness-v1" -or
            $report.write_mode -ne "READ_ONLY" -or
            $report.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$report.external_write_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [string]$report.source_m11_report_sha256 -ne $ExpectedM11ReportSha256 -or
            [string]$report.source_m1_report_sha256 -ne $ExpectedM1ReportSha256 -or
            [int]$report.effective_candidate_count -ne 39 -or
            [int]$report.materialization_ready_count -ne 0
        ) { throw "M13_FRESHNESS_REPORT_INVALID" }

        $ready = [int]$report.current_freshness_ready_count
        $blocked = [int]$report.current_freshness_blocked_count
        if ($ready -lt 0 -or $blocked -lt 0 -or ($ready + $blocked) -ne 39) { throw "M13_FRESHNESS_COUNT_MISMATCH" }
        $expectedRemaining = @(
            "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
            "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
            "HH_POST_WRITE_READBACK_UNPROVEN",
            "HH_WRITE_SURFACE_UNPROVEN"
        ) | Sort-Object
        $declaredRemaining = @($report.remaining_universal_materialization_blockers | ForEach-Object { [string]$_ }) | Sort-Object
        if (($declaredRemaining -join "|") -ne ($expectedRemaining -join "|")) { throw "M13_REMAINING_UNIVERSAL_BLOCKERS_DRIFT" }

        $items = @($report.items)
        if ($items.Count -ne 39) { throw "M13_ITEM_COUNT_INVALID:$($items.Count)" }
        $seen = @{}
        foreach ($item in $items) {
            $opportunityId = [string]$item.opportunity_id
            if ([string]::IsNullOrWhiteSpace($opportunityId) -or $seen.ContainsKey($opportunityId)) {
                throw "M13_OPPORTUNITY_ID_INVALID:$opportunityId"
            }
            $seen[$opportunityId] = $true
            if ([int]$item.external_write_count -ne 0 -or [bool]$item.materialization_authority) {
                throw "M13_ITEM_AUTHORITY_INVALID:$opportunityId"
            }
            $state = [string]$item.current_freshness_state
            $freshnessBlockers = @($item.freshness_blockers | ForEach-Object { [string]$_ })
            $remaining = @($item.remaining_materialization_blockers | ForEach-Object { [string]$_ })
            $withoutFreshness = @($remaining | Where-Object { $_ -ne "CURRENT_FRESHNESS_UNPROVEN" }) | Sort-Object
            if (($withoutFreshness -join "|") -ne ($expectedRemaining -join "|")) {
                throw "M13_ITEM_REMAINING_BLOCKERS_DRIFT:$opportunityId"
            }
            if ($state -eq "PROVEN_CURRENT") {
                if ($freshnessBlockers.Count -ne 0 -or $remaining -contains "CURRENT_FRESHNESS_UNPROVEN") {
                    throw "M13_PROVEN_ITEM_STATE_INVALID:$opportunityId"
                }
            }
            elseif ($state -eq "UNPROVEN_CURRENT") {
                if ($freshnessBlockers.Count -eq 0 -or $remaining -notcontains "CURRENT_FRESHNESS_UNPROVEN") {
                    throw "M13_BLOCKED_ITEM_STATE_INVALID:$opportunityId"
                }
            }
            else {
                throw "M13_ITEM_FRESHNESS_STATE_INVALID:${opportunityId}:$state"
            }
        }

        $forbidden = '"(hh_resume_id|version_token|vacancy_source_url|exact_url|title|company_name|requirement|description|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi)"\s*:'
        if ($raw -match $forbidden) { throw "M13_SAFE_REPORT_FORBIDDEN_KEY:$($Matches[1])" }

        $receipt.effective_candidate_count = 39
        $receipt.loaded_current_evidence_count = [int]$report.loaded_current_evidence_count
        $receipt.current_freshness_ready_count = $ready
        $receipt.current_freshness_blocked_count = $blocked
        $receipt.report_sha256 = (Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.steps += New-Step -Name "m13_materialization_freshness" -Detail "39/39 classified; only current freshness may be resolved; four independent materialization blockers remain"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) { throw "M13_HEAD_MOVED_DURING_GATE" }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) { throw "M13_WORKTREE_MUTATED_DURING_GATE" }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Detail $headAfter

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "Receipt: $ReceiptPath"
        Write-Host "Safe report: $ReportPath"
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.note = [string]$_.Exception.Message
        Write-Receipt -Receipt $receipt
        [Console]::Error.WriteLine("STOPPED_SAFE: $($_.Exception.Message). Receipt: $ReceiptPath")
        exit 2
    }
}
finally {
    Pop-Location
}
