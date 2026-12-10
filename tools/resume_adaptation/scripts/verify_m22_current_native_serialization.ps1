[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$M21ReportPath = Join-Path $RuntimeDir "m21_post_m20_current_readiness_report.json"
$M22ReportPath = Join-Path $RuntimeDir "m22_current_native_serialization_foundation_report.json"
$ReceiptPath = Join-Path $RuntimeDir "m22_current_native_serialization_exact_head_receipt.json"
$ExpectedM21ReportSha256 = "7cf37ca9a04486b1d8ca9c632356b633b4f7f3f1f7773c3cab08a5f787566127"
$AcceptedM21ImplementationHead = "f79383fcf07226a9c21ee7ff0961a55dbf82bc88"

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
        accepted_m21_implementation_head = $AcceptedM21ImplementationHead
        source_m21_report_sha256 = $null
        report_sha256 = $null
        candidate_count = $null
        current_planning_ready_count = $null
        current_not_plannable_count = $null
        current_native_binding_ready_count = $null
        native_content_identity_ready_count = $null
        expected_content_hash_ready_count = $null
        ready_for_explicit_authorization_count = 0
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M22 binds future HH-native evidence to accepted M21 current identities only; no native content identity or write authority is inferred."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M22_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M22_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M22_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m21_report_sha256 = Assert-Hash -Path $M21ReportPath -Expected $ExpectedM21ReportSha256 -Label "M22_M21_REPORT"
        $receipt.steps += [ordered]@{ name = "accepted_source_binding"; passed = $true; detail = "Accepted M21 current-readiness report identity pinned." }

        $qualityPythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $qualityPython = $qualityPythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $RepoRoot "tools\hh_retrieval\src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        & $qualityPython -m compileall -q src tests
        if ($LASTEXITCODE -ne 0) { throw ("M22_COMPILEALL_FAILED:" + $LASTEXITCODE) }
        & $qualityPython -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw ("M22_PYTEST_FAILED:" + $LASTEXITCODE) }
        & $qualityPython -m ruff check .
        if ($LASTEXITCODE -ne 0) { throw ("M22_RUFF_FAILED:" + $LASTEXITCODE) }
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "compileall + full pytest + ruff PASS" }

        Remove-Item -LiteralPath $M22ReportPath -Force -ErrorAction SilentlyContinue
        & $qualityPython -m resume_adaptation.current_native_serialization_foundation_cli `
            $M21ReportPath `
            --expected-m21-report-sha256 $ExpectedM21ReportSha256 `
            --output $M22ReportPath
        if ($LASTEXITCODE -ne 0) { throw ("M22_FOUNDATION_CLI_FAILED:" + $LASTEXITCODE) }
        if (-not (Test-Path -LiteralPath $M22ReportPath -PathType Leaf)) { throw "M22_REPORT_MISSING" }

        $rawReport = Get-Content -LiteralPath $M22ReportPath -Raw -Encoding UTF8
        $report = $rawReport | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "current-hh-native-serialization-foundation-v1" -or
            $report.write_mode -ne "READ_ONLY" -or
            $report.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$report.candidate_count -ne 39 -or
            [int]$report.current_planning_ready_count -ne 38 -or
            [int]$report.current_not_plannable_count -ne 1 -or
            [int]$report.current_native_binding_ready_count -ne 38 -or
            [int]$report.native_content_identity_ready_count -ne 0 -or
            [int]$report.expected_content_hash_ready_count -ne 0 -or
            [int]$report.ready_for_explicit_authorization_count -ne 0 -or
            [int]$report.external_write_count -ne 0 -or
            [int]$report.pipeline_write_count -ne 0 -or
            [int]$report.hh_mutation_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [bool]$report.mutation_authority
        ) { throw "M22_REPORT_INVALID" }

        $items = @($report.items)
        if ($items.Count -ne 39) { throw ("M22_ITEM_COUNT_INVALID:" + $items.Count) }
        $ready = @($items | Where-Object { $_.current_native_binding_state -eq "BINDING_READY_NATIVE_IDENTITY_UNPROVEN" })
        if ($ready.Count -ne 38) { throw ("M22_BINDING_READY_COUNT_INVALID:" + $ready.Count) }
        foreach ($item in $ready) {
            if (
                [string]::IsNullOrWhiteSpace([string]$item.current_native_evidence_binding_key) -or
                $null -ne $item.expected_content_hash -or
                $item.native_content_identity_state -ne "UNPROVEN"
            ) { throw ("M22_READY_ITEM_INVALID:" + [string]$item.opportunity_id) }
        }
        $notPlannable = @($items | Where-Object { [string]$_.opportunity_id -eq "OPP-0037" })
        if (
            $notPlannable.Count -ne 1 -or
            $notPlannable[0].current_native_binding_state -ne "NOT_APPLICABLE_CURRENT_NOT_PLANNABLE" -or
            $null -ne $notPlannable[0].current_native_evidence_binding_key -or
            $null -ne $notPlannable[0].expected_content_hash
        ) { throw "M22_OPP0037_STATE_DRIFT" }

        $forbidden = '"(exact_url|vacancy_title|company_name|requirement|rationale|targeted_facts|non_targeted_baseline_facts|text|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi)"\s*:'
        if ($rawReport -match $forbidden) { throw ("M22_SAFE_REPORT_FORBIDDEN_KEY:" + $Matches[1]) }

        $receipt.report_sha256 = (Get-FileHash -LiteralPath $M22ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.candidate_count = [int]$report.candidate_count
        $receipt.current_planning_ready_count = [int]$report.current_planning_ready_count
        $receipt.current_not_plannable_count = [int]$report.current_not_plannable_count
        $receipt.current_native_binding_ready_count = [int]$report.current_native_binding_ready_count
        $receipt.native_content_identity_ready_count = [int]$report.native_content_identity_ready_count
        $receipt.expected_content_hash_ready_count = [int]$report.expected_content_hash_ready_count
        $receipt.steps += [ordered]@{ name = "m22_current_native_serialization"; passed = $true; detail = "38 current plan/evidence/projection identities received deterministic native evidence binding keys; native content identity remains unproven." }

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) { throw "M22_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) { throw "M22_WORKTREE_DIRTY_AFTER" }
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
