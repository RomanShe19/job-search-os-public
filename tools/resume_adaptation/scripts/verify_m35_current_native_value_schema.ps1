[CmdletBinding()]
param(
    [string]$P1InputPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"

$M25PrivatePath = Join-Path $RuntimeDir "m25_current_native_mapping_enrichment.local.json"
$M34ReportPath = Join-Path $RuntimeDir "m34_current_native_core_competency_partial_correlation_report.json"
$ReportPath = Join-Path $RuntimeDir "m35_current_native_value_schema_report.json"
$ReceiptPath = Join-Path $RuntimeDir "m35_current_native_value_schema_exact_head_receipt.json"

$ExpectedM25PrivateSha256 = "d956422b5b6f76bd56e238274187fae289b5447cfe66b18402154910bfde66fd"
$ExpectedM34ReportSha256 = "331dc1a41e3e9fafe672f5c8d035be2e15c8dbab0a638d5ac49a1bd731a40b0f"
$ExpectedP1InputSha256 = "8b41400863fd4b798783efa880df630a9bfb0e320a7f25ff143b45c910d3a722"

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
        ($Receipt | ConvertTo-Json -Depth 16) + [Environment]::NewLine,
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
        source_m34_report_sha256 = $null
        source_p1_input_sha256 = $null
        report_sha256 = $null
        native_value_schema_ready_count = $null
        direct_serialization_rule_ready_count = $null
        unresolved_serialization_sections = @()
        m35_authenticated_get_count = 0
        hh_request_methods = @()
        hh_page_navigation_count = 0
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M35 is offline native value-schema and source serialization sufficiency assessment."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M35_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M35_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M35_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m25_private_packet_sha256 = Assert-Hash -Path $M25PrivatePath -Expected $ExpectedM25PrivateSha256 -Label "M35_M25_PRIVATE"
        $receipt.source_m34_report_sha256 = Assert-Hash -Path $M34ReportPath -Expected $ExpectedM34ReportSha256 -Label "M35_M34_REPORT"
        $receipt.source_p1_input_sha256 = Assert-Hash -Path $P1InputPath -Expected $ExpectedP1InputSha256 -Label "M35_P1_INPUT"
        $receipt.steps += [ordered]@{ name = "accepted_source_binding"; passed = $true; detail = "Accepted M25 private, M34 mapping, and P1 master hashes pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "M35_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "M35_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS" }

        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $python -m resume_adaptation.current_native_value_schema_cli `
            --m25-private $M25PrivatePath `
            --m34-report $M34ReportPath `
            --p1-input $P1InputPath `
            --output $ReportPath
        $AssessmentExit = $LASTEXITCODE
        if ($AssessmentExit -ne 0) {
            if (Test-Path -LiteralPath $ReportPath -PathType Leaf) {
                $stopped = Get-Content -LiteralPath $ReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $stoppedError = [string]$stopped.error
                if (-not [string]::IsNullOrWhiteSpace($stoppedError)) {
                    throw ("M35_ASSESSMENT_STOPPED_SAFE:" + $stoppedError)
                }
            }
            throw ("M35_ASSESSMENT_CLI_FAILED:" + $AssessmentExit)
        }
        if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) { throw "M35_REPORT_MISSING" }

        $rawReport = Get-Content -LiteralPath $ReportPath -Raw -Encoding UTF8
        $report = $rawReport | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "current-hh-native-value-schema-v1" -or
            $report.source_m25_private_packet_sha256 -ne $ExpectedM25PrivateSha256 -or
            $report.source_m34_report_sha256 -ne $ExpectedM34ReportSha256 -or
            $report.source_p1_input_sha256 -ne $ExpectedP1InputSha256 -or
            $report.acquisition_mode -ne "OFFLINE_ACCEPTED_M25_M34_STRUCTURAL_AND_MASTER_EVIDENCE" -or
            [int]$report.source_m25_authenticated_get_count -ne 8 -or
            [int]$report.m35_authenticated_get_count -ne 0 -or
            [int]$report.hh_page_navigation_count -ne 0 -or
            [int]$report.required_section_count -ne 7 -or
            -not [bool]$report.source_mapping_complete -or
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
        ) { throw "M35_REPORT_INVALID" }

        $hhMethods = @($report.hh_request_methods)
        if ($hhMethods.Count -ne 0) { throw "M35_HH_METHOD_SET_INVALID" }

        $schemaReady = [int]$report.native_value_schema_ready_count
        $ruleReady = [int]$report.direct_serialization_rule_ready_count
        if ($schemaReady -lt 0 -or $schemaReady -gt 7) { throw "M35_SCHEMA_READY_COUNT_INVALID" }
        if ($ruleReady -lt 0 -or $ruleReady -gt $schemaReady) { throw "M35_RULE_READY_COUNT_INVALID" }

        $unresolved = @($report.unresolved_serialization_sections)
        if ($unresolved.Count -ne (7 - $ruleReady)) { throw "M35_UNRESOLVED_ACCOUNTING_INVALID" }
        $sections = @($report.sections)
        if ($sections.Count -ne 7) { throw "M35_SECTION_ACCOUNTING_INVALID" }

        $expectedAliases = [ordered]@{
            desired_role = "title"
            summary = "resume_about"
            core_competencies = "key_skills"
            experience = "experience"
            education = "education"
            languages = "language"
            certification = "certificate"
        }
        $allowedShapes = @("SCALAR", "LIST_SCALAR", "REPEATED_SCALAR", "OBJECT", "LIST_OBJECT", "LIST_UNKNOWN", "UNKNOWN", "AMBIGUOUS_OCCURRENCES")
        foreach ($section in $sections) {
            $name = [string]$section.section
            if (-not $expectedAliases.Contains($name)) { throw ("M35_SECTION_NAME_INVALID:" + $name) }
            if ([string]$section.structural_alias -ne [string]$expectedAliases[$name]) { throw ("M35_SECTION_ALIAS_INVALID:" + $name) }
            $counts = @($section.exact_occurrence_count_by_sample)
            $classes = @($section.value_shape_class_by_sample)
            if ($counts.Count -ne 3 -or $classes.Count -ne 3) { throw ("M35_SECTION_SAMPLE_ACCOUNTING_INVALID:" + $name) }
            foreach ($shape in $classes) {
                if ($allowedShapes -notcontains [string]$shape) { throw ("M35_SHAPE_CLASS_INVALID:" + $name) }
            }
            if ([bool]$section.stable_value_schema) {
                if ([string]$section.stable_value_schema_sha256 -notmatch "^sha256:[0-9a-f]{64}$") {
                    throw ("M35_STABLE_SCHEMA_HASH_INVALID:" + $name)
                }
                if ($allowedShapes -notcontains [string]$section.stable_value_shape_class) {
                    throw ("M35_STABLE_SHAPE_CLASS_INVALID:" + $name)
                }
            }
            elseif ($null -ne $section.stable_value_schema_sha256 -or $null -ne $section.stable_value_shape_class) {
                throw ("M35_UNSTABLE_SCHEMA_DETAIL_PRESENT:" + $name)
            }
        }

        $forbidden = '"(resume_ref|resume_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|text|path|segments|fact_id|source_locator|fingerprint|hmac)"\s*:'
        if ($rawReport -match $forbidden) { throw ("M35_REPORT_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawReport -match 'https://hh\.ru/resume/' -or $rawReport -match '"/resume/[A-Za-z0-9_-]{8,128}"') {
            throw "M35_RAW_RESUME_RESOURCE_LEAK"
        }

        $receipt.report_sha256 = (Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.native_value_schema_ready_count = $schemaReady
        $receipt.direct_serialization_rule_ready_count = $ruleReady
        $receipt.unresolved_serialization_sections = @($unresolved | ForEach-Object { [string]$_ })
        $receipt.steps += [ordered]@{
            name = "m35_native_value_schema"
            passed = $true
            detail = ("value_schema=" + $schemaReady + "/7 direct_rules=" + $ruleReady + "/7 native_content=0")
        }

        $finalStatus = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        $finalHead = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        if ($finalHead -ne $headSha) { throw "M35_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($finalStatus)) { throw "M35_WORKTREE_DIRTY_AFTER_GATE" }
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
