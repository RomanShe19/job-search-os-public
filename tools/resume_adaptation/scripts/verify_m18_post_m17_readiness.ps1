[CmdletBinding()]
param(
    [string]$P1InputPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$M11ReportPath = Join-Path $RuntimeDir "m11_effective_readiness_report.json"
$M17SafeReportPath = Join-Path $RuntimeDir "m17_current_hh_reconciliation_safe_report.json"
$M17PrivateReportPath = Join-Path $RuntimeDir "m17_current_hh_reconciliation.local.json"
$M17GuardReportPath = Join-Path $RuntimeDir "m17_current_hh_reuse_semantic_input_guard_report.json"
$M18ReportPath = Join-Path $RuntimeDir "m18_post_m17_current_readiness_report.json"
$ReceiptPath = Join-Path $RuntimeDir "m18_post_m17_current_readiness_exact_head_receipt.json"

$ExpectedM11ReportSha256 = "d992e6db2b5636b70fbf1368d81c52014def01765f3f61b71d5951f7a6abb548"
$ExpectedM17SafeReportSha256 = "bf34cbab755a830bdbb6565db1e343cfc65c2ad02138dd923ac72366d609342d"
$ExpectedM17GuardReportSha256 = "9aebc5810c2c8d257937ac60387a09fabb9feac8ecc040ad5c66c2c326100a2f"
$AcceptedM17ImplementationHead = "1ce38770a1b2d9a9178be44cb3dca6c3222e6ac1"

if ([string]::IsNullOrWhiteSpace($P1InputPath)) {
    $P1InputPath = Join-Path $env:LOCALAPPDATA "JobSearchOS\resume-adaptation-eval\p1-input-2026-09-10.json"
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
        ($Receipt | ConvertTo-Json -Depth 12) + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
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
    if ($actual -ne $Expected) { throw "${Label}_SHA256_MISMATCH:$actual" }
    return $actual
}

function Contains-Blocker {
    param(
        [Parameter(Mandatory = $true)]$Item,
        [Parameter(Mandatory = $true)][string]$Blocker
    )
    return @($Item.blockers) -contains $Blocker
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
        accepted_m17_implementation_head = $AcceptedM17ImplementationHead
        source_m11_report_sha256 = $null
        source_m17_safe_report_sha256 = $null
        source_m17_private_report_sha256 = $null
        source_m17_guard_report_sha256 = $null
        report_sha256 = $null
        candidate_count = $null
        current_planning_ready_count = $null
        current_not_plannable_count = $null
        current_coverage_review_required_count = $null
        current_source_projection_ready_count = $null
        ready_for_explicit_authorization_count = 0
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M18 integrates accepted M17 current planning into a new zero-write readiness ledger; historical M11/M13-M16 artifacts are read-only inputs and are not rewritten."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M18_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M18_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M18_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m11_report_sha256 = Assert-Hash -Path $M11ReportPath -Expected $ExpectedM11ReportSha256 -Label "M18_M11_REPORT"
        $receipt.source_m17_safe_report_sha256 = Assert-Hash -Path $M17SafeReportPath -Expected $ExpectedM17SafeReportSha256 -Label "M18_M17_SAFE_REPORT"
        $receipt.source_m17_guard_report_sha256 = Assert-Hash -Path $M17GuardReportPath -Expected $ExpectedM17GuardReportSha256 -Label "M18_M17_GUARD_REPORT"
        if (-not (Test-Path -LiteralPath $M17PrivateReportPath -PathType Leaf)) { throw "M18_M17_PRIVATE_REPORT_MISSING" }
        if (-not (Test-Path -LiteralPath $P1InputPath -PathType Leaf)) { throw "M18_P1_INPUT_MISSING" }
        $receipt.source_m17_private_report_sha256 = (Get-FileHash -LiteralPath $M17PrivateReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.steps += [ordered]@{ name = "accepted_source_binding"; passed = $true; detail = "M11 + accepted M17 safe/guard identities pinned; private report cross-validated by CLI" }

        $qualityPythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $qualityPython = $qualityPythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $RepoRoot "tools\hh_retrieval\src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        & $qualityPython -m compileall -q src tests
        if ($LASTEXITCODE -ne 0) { throw "M18_COMPILEALL_FAILED:$LASTEXITCODE" }
        & $qualityPython -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw "M18_PYTEST_FAILED:$LASTEXITCODE" }
        & $qualityPython -m ruff check .
        if ($LASTEXITCODE -ne 0) { throw "M18_RUFF_FAILED:$LASTEXITCODE" }
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "compileall + full pytest + ruff PASS" }

        Remove-Item -LiteralPath $M18ReportPath -Force -ErrorAction SilentlyContinue
        & $qualityPython -m resume_adaptation.post_m17_readiness_cli `
            $M11ReportPath $M17SafeReportPath $M17PrivateReportPath $M17GuardReportPath $P1InputPath `
            --expected-m11-report-sha256 $ExpectedM11ReportSha256 `
            --expected-m17-safe-report-sha256 $ExpectedM17SafeReportSha256 `
            --expected-m17-guard-report-sha256 $ExpectedM17GuardReportSha256 `
            --output $M18ReportPath
        if ($LASTEXITCODE -ne 0) { throw "M18_READINESS_CLI_FAILED:$LASTEXITCODE" }

        if (-not (Test-Path -LiteralPath $M18ReportPath -PathType Leaf)) { throw "M18_REPORT_MISSING" }
        $raw = Get-Content -LiteralPath $M18ReportPath -Raw
        $report = $raw | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "post-m17-current-readiness-v1" -or
            $report.write_mode -ne "READ_ONLY" -or
            $report.authorization_state -ne "ZERO_WRITE_ONLY" -or
            $report.accepted_m17_implementation_head -ne $AcceptedM17ImplementationHead -or
            [int]$report.candidate_count -ne 39 -or
            [int]$report.current_freshness_ready_count -ne 39 -or
            [int]$report.current_planning_ready_count -ne 38 -or
            [int]$report.current_not_plannable_count -ne 1 -or
            [int]$report.current_coverage_review_required_count -ne 3 -or
            [int]$report.current_coverage_clear_count -ne 35 -or
            [int]$report.current_source_projection_ready_count -ne 35 -or
            [int]$report.current_source_projection_pending_review_count -ne 3 -or
            [int]$report.native_content_identity_ready_count -ne 0 -or
            [int]$report.inventory_version_identity_ready_count -ne 0 -or
            [int]$report.write_surface_ready_count -ne 0 -or
            [int]$report.post_write_readback_ready_count -ne 0 -or
            [int]$report.materialization_ready_count -ne 0 -or
            [int]$report.ready_for_explicit_authorization_count -ne 0 -or
            [int]$report.external_write_count -ne 0 -or
            [int]$report.pipeline_write_count -ne 0 -or
            [int]$report.hh_mutation_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [bool]$report.mutation_authority
        ) { throw "M18_REPORT_SUMMARY_INVALID" }

        $items = @($report.items)
        if ($items.Count -ne 39) { throw "M18_ITEM_COUNT_INVALID:$($items.Count)" }
        $byId = @{}
        foreach ($item in $items) {
            $id = [string]$item.opportunity_id
            if ([string]::IsNullOrWhiteSpace($id) -or $byId.ContainsKey($id)) { throw "M18_OPPORTUNITY_ID_INVALID:$id" }
            $byId[$id] = $item
            if (
                [int]$item.external_write_count -ne 0 -or
                [int]$item.pipeline_write_count -ne 0 -or
                [int]$item.hh_mutation_count -ne 0 -or
                [bool]$item.materialization_authority -or
                [bool]$item.mutation_authority
            ) { throw "M18_ITEM_WRITE_BOUNDARY_INVALID:$id" }
        }
        foreach ($n in 33..71) {
            $expectedId = "OPP-{0:D4}" -f $n
            if (-not $byId.ContainsKey($expectedId)) { throw "M18_EXPECTED_OPPORTUNITY_MISSING:$expectedId" }
        }

        $notPlannable = $byId["OPP-0037"]
        if (
            $notPlannable.current_planning_state -ne "BLOCKED_NOT_PLANNABLE" -or
            $null -ne $notPlannable.current_effective_spec_id -or
            -not (Contains-Blocker -Item $notPlannable -Blocker "CURRENT_NOT_PLANNABLE")
        ) { throw "M18_OPP0037_STATE_INVALID" }

        $reviewIds = @("OPP-0039", "OPP-0050", "OPP-0071")
        foreach ($id in $reviewIds) {
            $item = $byId[$id]
            if (
                $item.current_plan_origin -ne "M17_REPLANNED" -or
                $item.current_coverage_gate_state -ne "REVIEW_REQUIRED" -or
                $item.current_source_projection_state -ne "PENDING_CURRENT_COVERAGE_REVIEW" -or
                $null -ne $item.current_source_projection_hash -or
                -not (Contains-Blocker -Item $item -Blocker "CURRENT_COVERAGE_REVIEW_REQUIRED")
            ) { throw "M18_REVIEW_REQUIRED_STATE_INVALID:$id" }
        }

        $noReview = $byId["OPP-0051"]
        if (
            $noReview.current_plan_origin -ne "M17_REPLANNED" -or
            $noReview.current_coverage_gate_state -ne "NOT_REQUIRED" -or
            $noReview.current_source_projection_state -ne "PROVEN_CURRENT_REPLAN" -or
            [string]::IsNullOrWhiteSpace([string]$noReview.current_source_projection_hash) -or
            (Contains-Blocker -Item $noReview -Blocker "CURRENT_COVERAGE_REVIEW_REQUIRED")
        ) { throw "M18_OPP0051_STATE_INVALID" }

        $changedIds = @("OPP-0037", "OPP-0039", "OPP-0050", "OPP-0051", "OPP-0071")
        foreach ($id in $byId.Keys) {
            $item = $byId[$id]
            if ($changedIds -notcontains $id) {
                if (
                    $item.current_plan_origin -ne "M17_REUSED_ACCEPTED_M11" -or
                    $item.current_planning_state -ne "READY_REUSED" -or
                    $item.current_source_projection_state -ne "INHERITED_ACCEPTED_M11"
                ) { throw "M18_REUSED_STATE_INVALID:$id" }
            }
            if ($id -ne "OPP-0037") {
                foreach ($blocker in @(
                    "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
                    "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
                    "HH_WRITE_SURFACE_UNPROVEN",
                    "HH_POST_WRITE_READBACK_UNPROVEN"
                )) {
                    if (-not (Contains-Blocker -Item $item -Blocker $blocker)) {
                        throw "M18_INDEPENDENT_BLOCKER_MISSING:${id}:$blocker"
                    }
                }
            }
        }

        $counts = $report.blocker_counts
        if (
            [int]$counts.CURRENT_NOT_PLANNABLE -ne 1 -or
            [int]$counts.CURRENT_COVERAGE_REVIEW_REQUIRED -ne 3 -or
            [int]$counts.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN -ne 38 -or
            [int]$counts.HH_INVENTORY_VERSION_IDENTITY_UNPROVEN -ne 38 -or
            [int]$counts.HH_WRITE_SURFACE_UNPROVEN -ne 38 -or
            [int]$counts.HH_POST_WRITE_READBACK_UNPROVEN -ne 38
        ) { throw "M18_BLOCKER_ACCOUNTING_INVALID" }

        $forbidden = '"(vacancy_id|vacancy_source_url|exact_url|title|company_name|requirement|description|cover_letter|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi)"\s*:'
        if ($raw -match $forbidden) { throw "M18_SAFE_REPORT_FORBIDDEN_KEY:$($Matches[1])" }

        $receipt.report_sha256 = (Get-FileHash -LiteralPath $M18ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.candidate_count = 39
        $receipt.current_planning_ready_count = 38
        $receipt.current_not_plannable_count = 1
        $receipt.current_coverage_review_required_count = 3
        $receipt.current_source_projection_ready_count = 35
        $receipt.steps += [ordered]@{ name = "m18_post_m17_readiness"; passed = $true; detail = "34 reused + 4 replanned current plans; OPP-0037 blocked; 3 current coverage reviews pending; OPP-0051 projection proven" }

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) { throw "M18_HEAD_MOVED_DURING_GATE" }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) { throw "M18_WORKTREE_MUTATED_DURING_GATE" }
        $receipt.steps += [ordered]@{ name = "clean_exact_head_readback"; passed = $true; detail = $headAfter }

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
