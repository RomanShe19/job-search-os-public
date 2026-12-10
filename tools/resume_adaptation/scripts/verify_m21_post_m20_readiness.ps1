[CmdletBinding()]
param(
    [string]$P1InputPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$M18ReportPath = Join-Path $RuntimeDir "m18_post_m17_current_readiness_report.json"
$M17PrivateReportPath = Join-Path $RuntimeDir "m17_current_hh_reconciliation.local.json"
$M19SafeReportPath = Join-Path $RuntimeDir "m19_current_coverage_review_safe_report.json"
$M20DecisionPath = Join-Path $RepoRoot "research\process\RESUME_ADAPTATION_RUNTIME_M20_CURRENT_COVERAGE_DECISIONS_2026-09-15.json"
$M21ReportPath = Join-Path $RuntimeDir "m21_post_m20_current_readiness_report.json"
$ReceiptPath = Join-Path $RuntimeDir "m21_post_m20_current_readiness_exact_head_receipt.json"

$ExpectedM18ReportSha256 = "38ce6796fb006b9843109212bfa07b409a1bebdf9d5d694e3b96b392a16c13d7"
$ExpectedM17PrivateReportSha256 = "85d22c8f761587325e1cf50a953a97a91f87ea84495416491d9fa50a65ea79ba"
$ExpectedM19SafeReportSha256 = "ea500a5d5a4340138b378ad6e99940d85227a3e3525c41c5f892b64665290944"
$AcceptedM19ImplementationHead = "c7464484d0db5966a9b3ee35b878778a419e9491"

if ([string]::IsNullOrWhiteSpace($P1InputPath)) {
    $P1InputPath = Join-Path $env:LOCALAPPDATA "JobSearchOS\resume-adaptation-eval\p1-input-2026-09-10.json"
}

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = @(& git @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw ("GIT_COMMAND_FAILED: git " + ($Arguments -join " "))
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function Assert-Hash {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Expected,
        [Parameter(Mandatory = $true)][string]$Label
    )
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw ($Label + "_MISSING:" + $Path)
    }
    $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Expected) {
        throw ($Label + "_SHA256_MISMATCH:" + $actual)
    }
    return $actual
}

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    [System.IO.File]::WriteAllText(
        $ReceiptPath,
        ($Receipt | ConvertTo-Json -Depth 12) + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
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
        accepted_m19_implementation_head = $AcceptedM19ImplementationHead
        source_m18_report_sha256 = $null
        source_m17_private_report_sha256 = $null
        source_m19_safe_report_sha256 = $null
        source_m20_decision_manifest_sha256 = $null
        report_sha256 = $null
        candidate_count = $null
        current_planning_ready_count = $null
        current_not_plannable_count = $null
        current_coverage_review_required_count = $null
        current_source_projection_ready_count = $null
        recomputed_after_m20_approval_count = $null
        ready_for_explicit_authorization_count = 0
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M21 integrates exact M20 coverage approvals into current readiness only; it performs no external write and grants no materialization or mutation authority."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M21_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M21_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M21_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m18_report_sha256 = Assert-Hash -Path $M18ReportPath -Expected $ExpectedM18ReportSha256 -Label "M21_M18_REPORT"
        $receipt.source_m17_private_report_sha256 = Assert-Hash -Path $M17PrivateReportPath -Expected $ExpectedM17PrivateReportSha256 -Label "M21_M17_PRIVATE_REPORT"
        $receipt.source_m19_safe_report_sha256 = Assert-Hash -Path $M19SafeReportPath -Expected $ExpectedM19SafeReportSha256 -Label "M21_M19_SAFE_REPORT"
        if (-not (Test-Path -LiteralPath $M20DecisionPath -PathType Leaf)) {
            throw ("M21_M20_DECISION_MANIFEST_MISSING:" + $M20DecisionPath)
        }
        if (-not (Test-Path -LiteralPath $P1InputPath -PathType Leaf)) {
            throw ("M21_P1_INPUT_MISSING:" + $P1InputPath)
        }
        $receipt.source_m20_decision_manifest_sha256 = (Get-FileHash -LiteralPath $M20DecisionPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.steps += [ordered]@{ name = "accepted_source_binding"; passed = $true; detail = "Accepted M18, M17 private, M19 safe identities pinned; exact M20 decision manifest bound from current head." }

        $qualityPythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $qualityPython = $qualityPythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $RepoRoot "tools\hh_retrieval\src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        & $qualityPython -m compileall -q src tests
        if ($LASTEXITCODE -ne 0) { throw ("M21_COMPILEALL_FAILED:" + $LASTEXITCODE) }
        & $qualityPython -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw ("M21_PYTEST_FAILED:" + $LASTEXITCODE) }
        & $qualityPython -m ruff check .
        if ($LASTEXITCODE -ne 0) { throw ("M21_RUFF_FAILED:" + $LASTEXITCODE) }
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "compileall + full pytest + ruff PASS" }

        Remove-Item -LiteralPath $M21ReportPath -Force -ErrorAction SilentlyContinue
        & $qualityPython -m resume_adaptation.post_m20_readiness_cli `
            $M18ReportPath $M17PrivateReportPath $M19SafeReportPath $M20DecisionPath $P1InputPath `
            --expected-m18-report-sha256 $ExpectedM18ReportSha256 `
            --expected-m17-private-report-sha256 $ExpectedM17PrivateReportSha256 `
            --expected-m19-safe-report-sha256 $ExpectedM19SafeReportSha256 `
            --output $M21ReportPath
        if ($LASTEXITCODE -ne 0) { throw ("M21_READINESS_CLI_FAILED:" + $LASTEXITCODE) }
        if (-not (Test-Path -LiteralPath $M21ReportPath -PathType Leaf)) { throw "M21_REPORT_MISSING" }

        $rawReport = Get-Content -LiteralPath $M21ReportPath -Raw -Encoding UTF8
        $report = $rawReport | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "post-m20-current-readiness-v1" -or
            $report.write_mode -ne "READ_ONLY" -or
            $report.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$report.candidate_count -ne 39 -or
            [int]$report.current_planning_ready_count -ne 38 -or
            [int]$report.current_not_plannable_count -ne 1 -or
            [int]$report.current_coverage_review_required_count -ne 0 -or
            [int]$report.m20_approved_coverage_count -ne 3 -or
            [int]$report.current_source_projection_ready_count -ne 38 -or
            [int]$report.recomputed_after_m20_approval_count -ne 3 -or
            [int]$report.ready_for_explicit_authorization_count -ne 0 -or
            [int]$report.external_write_count -ne 0 -or
            [int]$report.pipeline_write_count -ne 0 -or
            [int]$report.hh_mutation_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [bool]$report.mutation_authority
        ) { throw "M21_REPORT_INVALID" }

        $items = @($report.items)
        if ($items.Count -ne 39) { throw ("M21_ITEM_COUNT_INVALID:" + $items.Count) }
        $approvedIds = @("OPP-0039", "OPP-0050", "OPP-0071")
        foreach ($opportunityId in $approvedIds) {
            $item = @($items | Where-Object { [string]$_.opportunity_id -eq $opportunityId })
            if ($item.Count -ne 1) { throw ("M21_APPROVED_ITEM_MISSING_OR_DUPLICATE:" + $opportunityId) }
            $row = $item[0]
            if (
                $row.current_coverage_gate_state -ne "SATISFIED_BY_M20_EXPLICIT_APPROVAL" -or
                $row.current_source_projection_state -ne "RECOMPUTED_AFTER_M20_APPROVAL" -or
                [string]::IsNullOrWhiteSpace([string]$row.current_source_projection_hash) -or
                $row.m20_coverage_decision -ne "APPROVE_COVERAGE" -or
                -not [bool]$row.m20_coverage_decision_bound
            ) { throw ("M21_APPROVED_ITEM_INVALID:" + $opportunityId) }
            if (@($row.blockers) -contains "CURRENT_COVERAGE_REVIEW_REQUIRED") {
                throw ("M21_COVERAGE_BLOCKER_NOT_CLEARED:" + $opportunityId)
            }
        }

        $notPlannable = @($items | Where-Object { [string]$_.opportunity_id -eq "OPP-0037" })
        if (
            $notPlannable.Count -ne 1 -or
            $notPlannable[0].current_planning_state -ne "BLOCKED_NOT_PLANNABLE" -or
            -not (@($notPlannable[0].blockers) -contains "CURRENT_NOT_PLANNABLE")
        ) { throw "M21_OPP0037_STATE_DRIFT" }

        $forbidden = '"(exact_url|vacancy_title|company_name|requirement|rationale|targeted_facts|non_targeted_baseline_facts|text|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi)"\s*:'
        if ($rawReport -match $forbidden) { throw ("M21_SAFE_REPORT_FORBIDDEN_KEY:" + $Matches[1]) }

        $receipt.report_sha256 = (Get-FileHash -LiteralPath $M21ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.candidate_count = [int]$report.candidate_count
        $receipt.current_planning_ready_count = [int]$report.current_planning_ready_count
        $receipt.current_not_plannable_count = [int]$report.current_not_plannable_count
        $receipt.current_coverage_review_required_count = [int]$report.current_coverage_review_required_count
        $receipt.current_source_projection_ready_count = [int]$report.current_source_projection_ready_count
        $receipt.recomputed_after_m20_approval_count = [int]$report.recomputed_after_m20_approval_count
        $receipt.steps += [ordered]@{ name = "m21_post_m20_readiness"; passed = $true; detail = "Three exact M20 approvals cleared only current coverage blockers and recomputed three source projections; all first-write blockers remain." }

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) { throw "M21_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) { throw "M21_WORKTREE_DIRTY_AFTER" }
        $receipt.steps += [ordered]@{ name = "clean_exact_head_readback"; passed = $true; detail = $headAfter }

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host ($receipt | ConvertTo-Json -Compress -Depth 12)
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.note = [string]$_.Exception.Message
        Write-Receipt -Receipt $receipt
        Write-Host ($receipt | ConvertTo-Json -Compress -Depth 12)
        exit 2
    }
}
finally {
    Pop-Location
}
