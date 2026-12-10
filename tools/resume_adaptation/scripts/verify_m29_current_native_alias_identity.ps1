[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$RuntimeDir = Join-Path $PackageRoot ".runtime"

$M25PrivatePath = Join-Path $RuntimeDir "m25_current_native_mapping_enrichment.local.json"
$M28SafePath = Join-Path $RuntimeDir "m28_current_native_presentation_enrichment_safe_report.json"
$M28PrivatePath = Join-Path $RuntimeDir "m28_current_native_presentation_enrichment.local.json"
$ReportPath = Join-Path $RuntimeDir "m29_current_native_alias_identity_report.json"
$ReceiptPath = Join-Path $RuntimeDir "m29_current_native_alias_identity_exact_head_receipt.json"

$ExpectedM25PrivateSha256 = "d956422b5b6f76bd56e238274187fae289b5447cfe66b18402154910bfde66fd"
$ExpectedM28SafeSha256 = "5cdae84fba41640fc21b84b1ff25da5ad700ddbfc87609e38030959ccb0a9f92"
$ExpectedM28PrivateSha256 = "d5edcddde57aa3306130674829170b8213c5f58cc477ea02cded16eb2bcaec3b"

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
        & $Python -m compileall -q src tests scripts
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
        source_m28_safe_report_sha256 = $null
        source_m28_private_packet_sha256 = $null
        report_sha256 = $null
        source_m28_authenticated_get_count = 8
        m29_authenticated_get_count = 0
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
        note = "M29 is offline alias-identity disambiguation over exact accepted M25/M28 sanitized structural artifacts."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M29_HEAD_SHA_INVALID" }
        if (-not [string]::Equals(
            (Resolve-Path $repoTop).Path,
            $RepoRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            throw "M29_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M29_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{
            name = "clean_exact_head_preflight"
            passed = $true
            detail = $headSha
        }

        $receipt.source_m25_private_packet_sha256 = Assert-Hash `
            -Path $M25PrivatePath `
            -Expected $ExpectedM25PrivateSha256 `
            -Label "M29_M25_PRIVATE"
        $receipt.source_m28_safe_report_sha256 = Assert-Hash `
            -Path $M28SafePath `
            -Expected $ExpectedM28SafeSha256 `
            -Label "M29_M28_SAFE"
        $receipt.source_m28_private_packet_sha256 = Assert-Hash `
            -Path $M28PrivatePath `
            -Expected $ExpectedM28PrivateSha256 `
            -Label "M29_M28_PRIVATE"
        $receipt.steps += [ordered]@{
            name = "accepted_mapping_source_binding"
            passed = $true
            detail = "Accepted M25 private and M28 safe/private hashes pinned."
        }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate `
            -Python $python `
            -WorkingDirectory $PackageRoot `
            -Label "M29_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{
            name = "python_quality_gates"
            passed = $true
            detail = "resume_adaptation compileall/full pytest/ruff PASS"
        }

        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $python -m resume_adaptation.current_native_alias_identity_cli `
            --m25-private $M25PrivatePath `
            --m28-safe $M28SafePath `
            --m28-private $M28PrivatePath `
            --output $ReportPath
        $assessmentExit = $LASTEXITCODE
        if ($assessmentExit -ne 0) {
            if (Test-Path -LiteralPath $ReportPath -PathType Leaf) {
                $stoppedSafe = Get-Content -LiteralPath $ReportPath -Raw -Encoding UTF8 |
                    ConvertFrom-Json
                $stoppedError = [string]$stoppedSafe.error
                if (-not [string]::IsNullOrWhiteSpace($stoppedError)) {
                    throw ("M29_ASSESSMENT_STOPPED_SAFE:" + $stoppedError)
                }
            }
            throw ("M29_ASSESSMENT_CLI_FAILED:" + $assessmentExit)
        }
        if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
            throw "M29_REPORT_MISSING"
        }

        $rawReport = Get-Content -LiteralPath $ReportPath -Raw -Encoding UTF8
        $report = $rawReport | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "current-hh-native-alias-identity-v1" -or
            $report.source_m25_private_packet_sha256 -ne $ExpectedM25PrivateSha256 -or
            $report.source_m28_safe_report_sha256 -ne $ExpectedM28SafeSha256 -or
            $report.source_m28_private_packet_sha256 -ne $ExpectedM28PrivateSha256 -or
            $report.acquisition_mode -ne "OFFLINE_ACCEPTED_M25_M28_SANITIZED_STRUCTURAL_EVIDENCE" -or
            [int]$report.source_m28_authenticated_get_count -ne 8 -or
            [int]$report.m29_authenticated_get_count -ne 0 -or
            @($report.hh_request_methods).Count -ne 0 -or
            [int]$report.hh_page_navigation_count -ne 0 -or
            [int]$report.required_section_count -ne 7 -or
            [int]$report.field_mapping_ready_count -lt 0 -or
            [int]$report.field_mapping_ready_count -gt 7 -or
            [int]$report.presentation_mapping_ready_count -lt 0 -or
            [int]$report.presentation_mapping_ready_count -gt 7 -or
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
        ) {
            throw "M29_REPORT_INVALID"
        }

        $sections = @($report.sections)
        $unresolved = @($report.unresolved_sections)
        if ($sections.Count -ne 7) { throw "M29_SECTION_ACCOUNTING_INVALID" }
        if ([bool]$report.native_field_presentation_mapping_complete) {
            if (
                [int]$report.field_mapping_ready_count -ne 7 -or
                [int]$report.presentation_mapping_ready_count -ne 7 -or
                $unresolved.Count -ne 0
            ) {
                throw "M29_COMPLETE_MAPPING_ACCOUNTING_INVALID"
            }
        }
        elseif ($unresolved.Count -eq 0) {
            throw "M29_INCOMPLETE_MAPPING_WITHOUT_GAPS"
        }

        $forbidden = '"(resume_ref|resume_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|text|path)"\s*:'
        if ($rawReport -match $forbidden) {
            throw ("M29_REPORT_FORBIDDEN_KEY:" + $Matches[1])
        }

        $receipt.report_sha256 = (
            Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.field_mapping_ready_count = [int]$report.field_mapping_ready_count
        $receipt.presentation_mapping_ready_count = [int]$report.presentation_mapping_ready_count
        $receipt.native_field_presentation_mapping_complete = [bool]$report.native_field_presentation_mapping_complete
        $receipt.unresolved_sections = @(
            $unresolved | ForEach-Object { [string]$_ }
        )
        $receipt.steps += [ordered]@{
            name = "m29_alias_identity"
            passed = $true
            detail = (
                "field=" + $receipt.field_mapping_ready_count +
                "/7 presentation=" + $receipt.presentation_mapping_ready_count +
                "/7 complete=" + $receipt.native_field_presentation_mapping_complete
            )
        }

        $finalStatus = Invoke-GitText -Arguments @(
            "status", "--porcelain=v1", "--untracked-files=all"
        )
        $finalHead = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        if ($finalHead -ne $headSha) { throw "M29_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($finalStatus)) {
            throw "M29_WORKTREE_DIRTY_AFTER_GATE"
        }
        $receipt.steps += [ordered]@{
            name = "clean_exact_head_readback"
            passed = $true
            detail = $finalHead
        }

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host ($report | ConvertTo-Json -Compress -Depth 14)
        Write-Host ("PASS " + $headSha)
        Write-Host ("Receipt: " + $ReceiptPath)
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.steps += [ordered]@{
            name = "failure"
            passed = $false
            detail = [string]$_.Exception.Message
        }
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
