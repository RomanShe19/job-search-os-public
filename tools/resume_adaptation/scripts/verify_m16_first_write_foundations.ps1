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
$ReceiptPath = Join-Path $RuntimeDir "m16_first_write_foundations_exact_head_receipt.json"
$M13ReceiptPath = Join-Path $RuntimeDir "m13_materialization_freshness_exact_head_receipt.json"
$M13ReportPath = Join-Path $RuntimeDir "m13_materialization_freshness_report.json"
$M11ReportPath = Join-Path $RuntimeDir "m11_effective_readiness_report.json"
$M14ReportPath = Join-Path $RuntimeDir "m14_native_serialization_foundation_report.json"
$M15ReportPath = Join-Path $RuntimeDir "m15_write_readback_foundation_report.json"
$M16ReportPath = Join-Path $RuntimeDir "m16_first_write_authorization_report.json"
$M13Runner = Join-Path $PSScriptRoot "verify_m13_materialization_freshness.ps1"
$ExpectedM11ReportSha256 = "d992e6db2b5636b70fbf1368d81c52014def01765f3f61b71d5951f7a6abb548"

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

function Invoke-M13 {
    $args = @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $M13Runner,
        "-M1ReportPath", $M1ReportPath,
        "-P1InputPath", $P1InputPath,
        "-VerificationRoot", $VerificationRoot,
        "-M8SafeReportPath", $M8SafeReportPath
    )
    $process = Start-Process -FilePath "powershell.exe" -ArgumentList $args -Wait -PassThru -NoNewWindow
    if ($process.ExitCode -ne 0) {
        throw "M16_M13_REGRESSION_GATE_FAILED:$($process.ExitCode)"
    }
}

function Read-SafeReport {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Label
    )
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "${Label}_REPORT_MISSING:$Path"
    }
    $raw = Get-Content -LiteralPath $Path -Raw
    $pattern = '"(hh_resume_id|version_token|vacancy_source_url|exact_url|title|company_name|requirement|description|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi)"\s*:'
    if ($raw -match $pattern) {
        throw "${Label}_SAFE_REPORT_FORBIDDEN_KEY:$($Matches[1])"
    }
    return [ordered]@{
        json = ($raw | ConvertFrom-Json)
        sha256 = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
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
        m13_regression_state = $null
        source_m13_report_sha256 = $null
        effective_candidate_count = $null
        current_freshness_ready_count = $null
        native_content_identity_ready_count = 0
        inventory_version_identity_ready_count = 0
        write_surface_ready_count = 0
        post_write_readback_ready_count = 0
        ready_for_explicit_authorization_count = 0
        blocked_count = $null
        m14_report_sha256 = $null
        m15_report_sha256 = $null
        m16_report_sha256 = $null
        external_write_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M16 freezes independent zero-write foundations and stops before explicit first-mutation authorization."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M16_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M16_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M16_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Detail $headSha

        Invoke-M13
        $m13Receipt = Get-Content -LiteralPath $M13ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m13Receipt.state -ne "PASS" -or
            $m13Receipt.head_sha -ne $headSha -or
            -not [bool]$m13Receipt.worktree_clean -or
            $m13Receipt.m12_regression_state -ne "PASS" -or
            [int]$m13Receipt.effective_candidate_count -ne 39 -or
            [int]$m13Receipt.materialization_ready_count -ne 0 -or
            [int]$m13Receipt.external_write_count -ne 0 -or
            [bool]$m13Receipt.materialization_authority
        ) { throw "M16_M13_RECEIPT_INVALID" }
        $m13Hash = (Get-FileHash -LiteralPath $M13ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ([string]$m13Receipt.report_sha256 -ne $m13Hash) { throw "M16_M13_RECEIPT_REPORT_HASH_MISMATCH" }
        $m11Hash = (Get-FileHash -LiteralPath $M11ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($m11Hash -ne $ExpectedM11ReportSha256) { throw "M16_ACCEPTED_M11_REPORT_HASH_MISMATCH:$m11Hash" }
        $receipt.m13_regression_state = "PASS"
        $receipt.source_m13_report_sha256 = $m13Hash
        $receipt.current_freshness_ready_count = [int]$m13Receipt.current_freshness_ready_count
        $receipt.steps += New-Step -Name "m13_exact_head_regression" -Detail "M13→M1 accepted offline chain PASS; no M4/live HH"

        $shortSha = $headSha.Substring(0, 12)
        $venvPython = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha\Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) { throw "M16_EXACT_HEAD_VENV_MISSING" }

        # The M2 exact-head venv is intentionally dependency-free: it binds the two
        # runtime source trees through a .pth file without pip/index access.  Run all
        # development quality gates with one known local Python that owns pytest and
        # Ruff, while binding imports explicitly to this exact checkout.
        $qualityPythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $qualityPython = $qualityPythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $RepoRoot "tools\hh_retrieval\src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        & $qualityPython -m compileall -q src tests
        if ($LASTEXITCODE -ne 0) { throw "M16_COMPILEALL_FAILED:$LASTEXITCODE" }
        & $qualityPython -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw "M16_PYTEST_FAILED:$LASTEXITCODE" }
        & $qualityPython -m ruff check .
        if ($LASTEXITCODE -ne 0) { throw "M16_RUFF_FAILED:$LASTEXITCODE" }
        $receipt.steps += New-Step -Name "python_quality_gates" -Detail "compileall + full pytest + ruff PASS"

        Remove-Item -LiteralPath $M14ReportPath, $M15ReportPath, $M16ReportPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.first_write_foundations_cli `
            $M11ReportPath $M13ReportPath `
            --expected-m11-report-sha256 $ExpectedM11ReportSha256 `
            --expected-m13-report-sha256 $m13Hash `
            --output-root $RuntimeDir
        if ($LASTEXITCODE -ne 0) { throw "M16_FOUNDATIONS_CLI_FAILED:$LASTEXITCODE" }

        $m14Safe = Read-SafeReport -Path $M14ReportPath -Label "M14"
        $m15Safe = Read-SafeReport -Path $M15ReportPath -Label "M15"
        $m16Safe = Read-SafeReport -Path $M16ReportPath -Label "M16"
        $m14 = $m14Safe.json
        $m15 = $m15Safe.json
        $m16 = $m16Safe.json

        if (
            $m14.state -ne "PASS" -or
            $m14.source_contract_ref -ne "hh-native-serialization-evidence-foundation-v1" -or
            $m14.write_mode -ne "READ_ONLY" -or
            $m14.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$m14.candidate_count -ne 39 -or
            [int]$m14.native_content_identity_ready_count -ne 0 -or
            [int]$m14.native_content_identity_blocked_count -ne 39 -or
            [int]$m14.external_write_count -ne 0 -or
            [bool]$m14.materialization_authority
        ) { throw "M16_M14_REPORT_INVALID" }

        if (
            $m15.state -ne "PASS" -or
            $m15.source_contract_ref -ne "hh-write-readback-evidence-foundation-v1" -or
            $m15.write_mode -ne "READ_ONLY" -or
            $m15.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$m15.candidate_count -ne 39 -or
            [int]$m15.inventory_version_identity_ready_count -ne 0 -or
            [int]$m15.write_surface_ready_count -ne 0 -or
            [int]$m15.post_write_readback_ready_count -ne 0 -or
            [int]$m15.external_write_count -ne 0 -or
            [bool]$m15.materialization_authority -or
            [bool]$m15.mutation_authority
        ) { throw "M16_M15_REPORT_INVALID" }

        if (
            $m16.state -ne "PASS" -or
            $m16.source_contract_ref -ne "first-write-authorization-package-v1" -or
            $m16.write_mode -ne "READ_ONLY" -or
            $m16.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$m16.candidate_count -ne 39 -or
            [int]$m16.ready_for_explicit_authorization_count -ne 0 -or
            [int]$m16.blocked_count -ne 39 -or
            [int]$m16.external_write_count -ne 0 -or
            [bool]$m16.materialization_authority -or
            [bool]$m16.mutation_authority
        ) { throw "M16_AUTHORIZATION_REPORT_INVALID" }

        $m14Items = @($m14.items)
        $m15Items = @($m15.items)
        $m16Items = @($m16.items)
        if ($m14Items.Count -ne 39 -or $m15Items.Count -ne 39 -or $m16Items.Count -ne 39) {
            throw "M16_FOUNDATION_ITEM_COUNT_INVALID"
        }
        $m14ById = @{}
        $m15ById = @{}
        foreach ($item in $m14Items) {
            $id = [string]$item.opportunity_id
            if ([string]::IsNullOrWhiteSpace($id) -or $m14ById.ContainsKey($id)) { throw "M16_M14_OPPORTUNITY_ID_INVALID:$id" }
            if (
                [string]$item.native_content_identity_state -ne "UNPROVEN" -or
                $null -ne $item.expected_content_hash -or
                [int]$item.external_write_count -ne 0 -or
                [bool]$item.materialization_authority
            ) { throw "M16_M14_ITEM_STATE_INVALID:$id" }
            $m14ById[$id] = $true
        }
        foreach ($item in $m15Items) {
            $id = [string]$item.opportunity_id
            if ([string]::IsNullOrWhiteSpace($id) -or $m15ById.ContainsKey($id)) { throw "M16_M15_OPPORTUNITY_ID_INVALID:$id" }
            if (
                [string]$item.inventory_version_identity_state -ne "UNPROVEN_M4_BLOCKED" -or
                [string]$item.write_surface_state -ne "UNPROVEN" -or
                [string]$item.post_write_readback_state -ne "UNPROVEN" -or
                $null -ne $item.mutation_method -or
                $null -ne $item.mutation_target -or
                $null -ne $item.version_precondition -or
                $null -ne $item.readback_target -or
                [int]$item.external_write_count -ne 0 -or
                [bool]$item.materialization_authority -or
                [bool]$item.mutation_authority
            ) { throw "M16_M15_ITEM_STATE_INVALID:$id" }
            $m15ById[$id] = $true
        }

        $seen = @{}
        foreach ($item in $m16Items) {
            $id = [string]$item.opportunity_id
            if (
                [string]::IsNullOrWhiteSpace($id) -or
                $seen.ContainsKey($id) -or
                -not $m14ById.ContainsKey($id) -or
                -not $m15ById.ContainsKey($id)
            ) { throw "M16_AUTHORIZATION_OPPORTUNITY_ID_INVALID:$id" }
            $seen[$id] = $true
            if (
                [string]$item.authorization_state -ne "BLOCKED" -or
                -not [bool]$item.explicit_user_authorization_required -or
                [int]$item.external_write_count -ne 0 -or
                [bool]$item.materialization_authority -or
                [bool]$item.mutation_authority
            ) { throw "M16_AUTHORIZATION_ITEM_STATE_INVALID:$id" }

            $blockers = @($item.blockers | ForEach-Object { [string]$_ })
            foreach ($required in @(
                "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
                "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
                "HH_WRITE_SURFACE_UNPROVEN",
                "HH_POST_WRITE_READBACK_UNPROVEN"
            )) {
                if ($blockers -notcontains $required) {
                    throw "M16_AUTHORIZATION_REQUIRED_BLOCKER_MISSING:${id}:$required"
                }
            }
            $freshnessState = [string]$item.current_freshness_state
            if ($freshnessState -eq "PROVEN_CURRENT") {
                if ($blockers -contains "CURRENT_FRESHNESS_UNPROVEN") { throw "M16_AUTHORIZATION_FRESHNESS_BLOCKER_STALE:$id" }
            }
            elseif ($freshnessState -eq "UNPROVEN_CURRENT") {
                if ($blockers -notcontains "CURRENT_FRESHNESS_UNPROVEN") { throw "M16_AUTHORIZATION_FRESHNESS_BLOCKER_MISSING:$id" }
            }
            else {
                throw "M16_AUTHORIZATION_FRESHNESS_STATE_INVALID:${id}:$freshnessState"
            }
        }

        $receipt.effective_candidate_count = 39
        $receipt.blocked_count = 39
        $receipt.m14_report_sha256 = $m14Safe.sha256
        $receipt.m15_report_sha256 = $m15Safe.sha256
        $receipt.m16_report_sha256 = $m16Safe.sha256
        $receipt.steps += New-Step -Name "m14_m16_zero_write_foundations" -Detail "39/39 remain blocked on native/inventory/write/read-back proof; mutation authority=false"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) { throw "M16_HEAD_MOVED_DURING_GATE" }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) { throw "M16_WORKTREE_MUTATED_DURING_GATE" }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Detail $headAfter

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "Receipt: $ReceiptPath"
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
