[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"

$M25PrivatePath = Join-Path $RuntimeDir "m25_current_native_mapping_enrichment.local.json"
$M30ReportPath = Join-Path $RuntimeDir "m30_current_native_core_competency_identity_report.json"
$ReportPath = Join-Path $RuntimeDir "m31_current_native_core_competency_anchor_identity_report.json"
$ReceiptPath = Join-Path $RuntimeDir "m31_current_native_core_competency_anchor_identity_exact_head_receipt.json"

$ExpectedM25PrivateSha256 = "d956422b5b6f76bd56e238274187fae289b5447cfe66b18402154910bfde66fd"
$ExpectedM30ReportSha256 = "e943cdb6497eac246749716d3b67bb20a45d5c0758e180035e974ad1cec6eda9"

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

function Invoke-PythonGate {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [Parameter(Mandatory = $true)][string]$Label
    )
    Push-Location $WorkingDirectory
    try {
        $compileTargets = @("src", "tests")
        if (Test-Path -LiteralPath (Join-Path $WorkingDirectory "scripts") -PathType Container) {
            $compileTargets += "scripts"
        }
        $compileArgs = @("-m", "compileall", "-q") + $compileTargets
        & $Python @compileArgs
        if ($LASTEXITCODE -ne 0) { throw ($Label + "_COMPILEALL_FAILED:" + $LASTEXITCODE) }
        & $Python -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw ($Label + "_PYTEST_FAILED:" + $LASTEXITCODE) }
        & $Python -m ruff check .
        if ($LASTEXITCODE -ne 0) { throw ($Label + "_RUFF_FAILED:" + $LASTEXITCODE) }
    }
    finally {
        Pop-Location
    }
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
        source_m25_private_packet_sha256 = $null
        source_m30_report_sha256 = $null
        report_sha256 = $null
        source_m28_authenticated_get_count = 8
        m31_authenticated_get_count = 0
        field_mapping_ready_count = $null
        presentation_mapping_ready_count = $null
        native_field_presentation_mapping_complete = $false
        unresolved_sections = @()
        hh_request_methods = @()
        hh_page_navigation_count = 0
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M31 is offline exact-resume-anchor role disambiguation for core_competencies only."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M31_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M31_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M31_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m25_private_packet_sha256 = Assert-Hash -Path $M25PrivatePath -Expected $ExpectedM25PrivateSha256 -Label "M31_M25_PRIVATE"
        $receipt.source_m30_report_sha256 = Assert-Hash -Path $M30ReportPath -Expected $ExpectedM30ReportSha256 -Label "M31_M30_REPORT"
        $receipt.steps += [ordered]@{ name = "accepted_mapping_source_binding"; passed = $true; detail = "Accepted M25 private and M30 report hashes pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "M31_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "M31_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS" }

        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $python -m resume_adaptation.current_native_core_competency_anchor_identity_cli `
            --m25-private $M25PrivatePath `
            --m30-report $M30ReportPath `
            --output $ReportPath
        $AssessmentExit = $LASTEXITCODE
        if ($AssessmentExit -ne 0) {
            if (Test-Path -LiteralPath $ReportPath -PathType Leaf) {
                $stopped = Get-Content -LiteralPath $ReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $stoppedError = [string]$stopped.error
                if (-not [string]::IsNullOrWhiteSpace($stoppedError)) {
                    throw ("M31_ASSESSMENT_STOPPED_SAFE:" + $stoppedError)
                }
            }
            throw ("M31_ASSESSMENT_CLI_FAILED:" + $AssessmentExit)
        }
        if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) { throw "M31_REPORT_MISSING" }

        $rawReport = Get-Content -LiteralPath $ReportPath -Raw -Encoding UTF8
        $report = $rawReport | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "current-hh-native-core-competency-anchor-identity-v1" -or
            $report.source_m25_private_packet_sha256 -ne $ExpectedM25PrivateSha256 -or
            $report.source_m30_report_sha256 -ne $ExpectedM30ReportSha256 -or
            $report.acquisition_mode -ne "OFFLINE_ACCEPTED_M25_M30_SANITIZED_STRUCTURAL_EVIDENCE" -or
            [int]$report.source_m28_authenticated_get_count -ne 8 -or
            [int]$report.m31_authenticated_get_count -ne 0 -or
            [int]$report.hh_page_navigation_count -ne 0 -or
            [int]$report.required_section_count -ne 7 -or
            [bool]$report.serialization_ready -or
            [int]$report.native_content_identity_ready_count -ne 0 -or
            [int]$report.expected_content_hash_ready_count -ne 0 -or
            [int]$report.inventory_version_identity_ready_count -ne 0 -or
            [int]$report.write_surface_ready_count -ne 0 -or
            [int]$report.post_write_readback_ready_count -ne 0 -or
            [int]$report.ready_for_explicit_authorization_count -ne 0 -or
            [int]$report.raw_html_persisted_count -ne 0 -or
            [int]$report.raw_resume_id_persisted_count -ne 0 -or
            [int]$report.external_write_count -ne 0 -or
            [int]$report.pipeline_write_count -ne 0 -or
            [int]$report.hh_mutation_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [bool]$report.mutation_authority
        ) { throw "M31_REPORT_INVALID" }

        $hhMethods = @($report.hh_request_methods)
        if ($hhMethods.Count -ne 0) { throw "M31_HH_METHOD_SET_INVALID" }

        $fieldReady = [int]$report.field_mapping_ready_count
        $presentationReady = [int]$report.presentation_mapping_ready_count
        if ($fieldReady -lt 6 -or $fieldReady -gt 7) { throw "M31_FIELD_COUNT_INVALID" }
        if ($presentationReady -lt 6 -or $presentationReady -gt 7) { throw "M31_PRESENTATION_COUNT_INVALID" }

        $sections = @($report.sections)
        $unresolved = @($report.unresolved_sections)
        if ($sections.Count -ne 7) { throw "M31_SECTION_ACCOUNTING_INVALID" }
        if ([bool]$report.native_field_presentation_mapping_complete) {
            if ($fieldReady -ne 7 -or $presentationReady -ne 7 -or $unresolved.Count -ne 0) {
                throw "M31_COMPLETE_MAPPING_ACCOUNTING_INVALID"
            }
        }
        else {
            if ($fieldReady -ne 6 -or $presentationReady -ne 6 -or $unresolved.Count -ne 1 -or [string]$unresolved[0] -ne "core_competencies") {
                throw "M31_INCOMPLETE_MAPPING_ACCOUNTING_INVALID"
            }
        }

        $forbidden = '"(resume_ref|resume_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|text|path|segments|full_identity)"\s*:'
        if ($rawReport -match $forbidden) { throw ("M31_REPORT_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawReport -match 'https://hh\.ru/resume/' -or $rawReport -match '"/resume/[A-Za-z0-9_-]{8,128}"') {
            throw "M31_RAW_RESUME_RESOURCE_LEAK"
        }

        $receipt.report_sha256 = (Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.field_mapping_ready_count = $fieldReady
        $receipt.presentation_mapping_ready_count = $presentationReady
        $receipt.native_field_presentation_mapping_complete = [bool]$report.native_field_presentation_mapping_complete
        $receipt.unresolved_sections = @($unresolved | ForEach-Object { [string]$_ })
        $receipt.hh_request_methods = @()
        $receipt.steps += [ordered]@{
            name = "m31_exact_resume_anchor_identity"
            passed = $true
            detail = ("field=" + $fieldReady + "/7 presentation=" + $presentationReady + "/7 complete=" + [string]$receipt.native_field_presentation_mapping_complete)
        }

        $finalStatus = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        $finalHead = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        if ($finalHead -ne $headSha) { throw "M31_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($finalStatus)) { throw "M31_WORKTREE_DIRTY_AFTER_GATE" }
        $receipt.steps += [ordered]@{ name = "clean_exact_head_readback"; passed = $true; detail = $finalHead }

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host ($report | ConvertTo-Json -Compress -Depth 16)
        Write-Host ("PASS " + $headSha)
        Write-Host ("Receipt: " + $ReceiptPath)
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.steps += [ordered]@{ name = "failure"; passed = $false; detail = [string]$_.Exception.Message }
        Write-Receipt -Receipt $receipt
        throw
    }
}
catch {
    [Console]::Error.WriteLine([string]$_.Exception.Message)
    exit 2
}
finally {
    Pop-Location
}
