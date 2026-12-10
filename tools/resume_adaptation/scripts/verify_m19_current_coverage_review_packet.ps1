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
$M19PrivatePacketPath = Join-Path $RuntimeDir "m19_current_coverage_review.local.json"
$ReceiptPath = Join-Path $RuntimeDir "m19_current_coverage_review_exact_head_receipt.json"

$ExpectedM18ReportSha256 = "38ce6796fb006b9843109212bfa07b409a1bebdf9d5d694e3b96b392a16c13d7"
$ExpectedM17PrivateReportSha256 = "85d22c8f761587325e1cf50a953a97a91f87ea84495416491d9fa50a65ea79ba"
$AcceptedM18ImplementationHead = "3ea879c2d4be9a825c2bb09125036c4564acec17"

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
        accepted_m18_implementation_head = $AcceptedM18ImplementationHead
        source_m18_report_sha256 = $null
        source_m17_private_report_sha256 = $null
        safe_report_sha256 = $null
        private_packet_sha256 = $null
        review_case_count = $null
        pending_review_case_count = $null
        triggering_operation_count = $null
        review_opportunity_ids = @()
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        human_approval_authority = $false
        steps = @()
        note = "M19 creates a local-private current replacement coverage-review packet only; it records no human decision and performs no external write."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M19_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M19_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M19_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m18_report_sha256 = Assert-Hash -Path $M18ReportPath -Expected $ExpectedM18ReportSha256 -Label "M19_M18_REPORT"
        $receipt.source_m17_private_report_sha256 = Assert-Hash -Path $M17PrivateReportPath -Expected $ExpectedM17PrivateReportSha256 -Label "M19_M17_PRIVATE_REPORT"
        if (-not (Test-Path -LiteralPath $P1InputPath -PathType Leaf)) {
            throw ("M19_P1_INPUT_MISSING:" + $P1InputPath)
        }
        $receipt.steps += [ordered]@{ name = "accepted_source_binding"; passed = $true; detail = "Accepted M18 report and exact M17 private report identities pinned; master is validated by canonical source contract." }

        $qualityPythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $qualityPython = $qualityPythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $RepoRoot "tools\hh_retrieval\src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        & $qualityPython -m compileall -q src tests
        if ($LASTEXITCODE -ne 0) { throw ("M19_COMPILEALL_FAILED:" + $LASTEXITCODE) }
        & $qualityPython -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw ("M19_PYTEST_FAILED:" + $LASTEXITCODE) }
        & $qualityPython -m ruff check .
        if ($LASTEXITCODE -ne 0) { throw ("M19_RUFF_FAILED:" + $LASTEXITCODE) }
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "compileall + full pytest + ruff PASS" }

        Remove-Item -LiteralPath $M19SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $M19PrivatePacketPath -Force -ErrorAction SilentlyContinue
        & $qualityPython -m resume_adaptation.current_coverage_review_packet_cli `
            $M18ReportPath $M17PrivateReportPath $P1InputPath `
            --expected-m18-report-sha256 $ExpectedM18ReportSha256 `
            --expected-m17-private-report-sha256 $ExpectedM17PrivateReportSha256 `
            --expected-review-cases 3 `
            --private-output $M19PrivatePacketPath `
            --output $M19SafeReportPath
        if ($LASTEXITCODE -ne 0) { throw ("M19_PACKET_CLI_FAILED:" + $LASTEXITCODE) }

        if (-not (Test-Path -LiteralPath $M19SafeReportPath -PathType Leaf)) { throw "M19_SAFE_REPORT_MISSING" }
        if (-not (Test-Path -LiteralPath $M19PrivatePacketPath -PathType Leaf)) { throw "M19_PRIVATE_PACKET_MISSING" }

        $rawSafe = Get-Content -LiteralPath $M19SafeReportPath -Raw
        $safe = $rawSafe | ConvertFrom-Json
        $privateHash = (Get-FileHash -LiteralPath $M19PrivatePacketPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "current-coverage-review-packet-v1" -or
            $safe.write_mode -ne "READ_ONLY" -or
            $safe.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$safe.review_case_count -ne 3 -or
            [int]$safe.pending_review_case_count -ne 3 -or
            [int]$safe.triggering_operation_count -lt 3 -or
            [int]$safe.external_write_count -ne 0 -or
            [int]$safe.pipeline_write_count -ne 0 -or
            [int]$safe.hh_mutation_count -ne 0 -or
            [bool]$safe.materialization_authority -or
            [bool]$safe.mutation_authority -or
            [bool]$safe.human_approval_authority -or
            [string]$safe.private_packet_sha256 -ne $privateHash
        ) { throw "M19_SAFE_REPORT_INVALID" }

        $items = @($safe.items)
        if ($items.Count -ne 3) { throw ("M19_SAFE_ITEM_COUNT_INVALID:" + $items.Count) }
        $expectedIds = @("OPP-0039", "OPP-0050", "OPP-0071")
        $actualIds = @($items | ForEach-Object { [string]$_.opportunity_id } | Sort-Object)
        if (($actualIds -join ",") -ne (($expectedIds | Sort-Object) -join ",")) {
            throw ("M19_REVIEW_COHORT_INVALID:" + ($actualIds -join ","))
        }
        foreach ($item in $items) {
            if (
                $item.review_state -ne "PENDING_HUMAN_REVIEW" -or
                [int]$item.external_write_count -ne 0 -or
                [int]$item.pipeline_write_count -ne 0 -or
                [int]$item.hh_mutation_count -ne 0 -or
                [bool]$item.materialization_authority -or
                [bool]$item.mutation_authority -or
                [bool]$item.human_approval_authority
            ) { throw ("M19_SAFE_ITEM_INVALID:" + [string]$item.opportunity_id) }
        }

        $forbidden = '"(exact_url|vacancy_title|company_name|requirement|rationale|targeted_facts|non_targeted_baseline_facts|text|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi)"\s*:'
        if ($rawSafe -match $forbidden) { throw ("M19_SAFE_REPORT_FORBIDDEN_KEY:" + $Matches[1]) }

        $private = Get-Content -LiteralPath $M19PrivatePacketPath -Raw | ConvertFrom-Json
        if (
            $private.source_contract_ref -ne "current-coverage-review-packet-v1" -or
            $private.classification -ne "LOCAL_PRIVATE_HUMAN_REVIEW" -or
            [bool]$private.shareable -or
            $private.review_state -ne "PENDING_HUMAN_REVIEW" -or
            [int]$private.review_case_count -ne 3 -or
            [bool]$private.human_approval_authority
        ) { throw "M19_PRIVATE_PACKET_INVALID" }

        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $M19SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.private_packet_sha256 = $privateHash
        $receipt.review_case_count = 3
        $receipt.pending_review_case_count = 3
        $receipt.triggering_operation_count = [int]$safe.triggering_operation_count
        $receipt.review_opportunity_ids = $actualIds
        $receipt.steps += [ordered]@{ name = "m19_current_coverage_review_packet"; passed = $true; detail = "Exact current replacement review packet built for OPP-0039, OPP-0050 and OPP-0071; no decision inferred." }

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) { throw "M19_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) { throw "M19_WORKTREE_DIRTY_AFTER" }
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
