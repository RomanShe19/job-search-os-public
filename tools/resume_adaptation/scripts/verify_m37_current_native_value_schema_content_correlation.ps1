[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"

$M36ReportPath = Join-Path $RuntimeDir "m36_current_native_value_schema_refinement_report.json"
$SafeReportPath = Join-Path $RuntimeDir "m37_current_native_value_schema_content_correlation_safe_report.json"
$PrivatePacketPath = Join-Path $RuntimeDir "m37_current_native_value_schema_content_correlation.local.json"
$ReceiptPath = Join-Path $RuntimeDir "m37_current_native_value_schema_content_correlation_exact_head_receipt.json"

$ExpectedM36ReportSha256 = "870d68512b5f2c7e778fc67416a5cdfab4612e5f09ddbf8cc804bde55b8c1732"
$AuthorizationRef = "research/process/RESUME_ADAPTATION_RUNTIME_M23_BROWSER_NATIVE_READ_ONLY_AUTHORIZATION_2026-09-15.md"
$TargetSections = @("summary", "experience", "education")
$AllSections = @("desired_role", "summary", "core_competencies", "experience", "education", "languages", "certification")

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
        source_m36_report_sha256 = $null
        safe_report_sha256 = $null
        private_packet_sha256 = $null
        discovered_resume_count = $null
        sampled_resume_count = $null
        authenticated_get_count = $null
        native_value_schema_ready_count = $null
        direct_serialization_rule_ready_count = 0
        unresolved_value_schema_sections = @()
        unresolved_serialization_sections = @()
        hh_request_methods = @()
        hh_page_navigation_count = 0
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M37 is bounded GET-only opaque content correlation for unresolved native value schemas."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M37_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M37_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M37_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m36_report_sha256 = Assert-Hash -Path $M36ReportPath -Expected $ExpectedM36ReportSha256 -Label "M37_M36_REPORT"
        $receipt.steps += [ordered]@{ name = "accepted_source_binding"; passed = $true; detail = "Accepted M36 report hash pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "M37_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "M37_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS" }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivatePacketPath -Force -ErrorAction SilentlyContinue

        & $python -m resume_adaptation.current_native_value_schema_content_correlation_cli `
            --m36-report $M36ReportPath `
            --safe-output $SafeReportPath `
            --private-output $PrivatePacketPath `
            --sample-limit 3 `
            --timeout 45
        $AssessmentExit = $LASTEXITCODE
        if ($AssessmentExit -ne 0) {
            if (Test-Path -LiteralPath $SafeReportPath -PathType Leaf) {
                $stopped = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $stoppedError = [string]$stopped.error
                if (-not [string]::IsNullOrWhiteSpace($stoppedError)) {
                    throw ("M37_ASSESSMENT_STOPPED_SAFE:" + $stoppedError)
                }
            }
            throw ("M37_ASSESSMENT_CLI_FAILED:" + $AssessmentExit)
        }

        foreach ($path in @($SafeReportPath, $PrivatePacketPath)) {
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
                throw ("M37_OUTPUT_MISSING:" + $path)
            }
        }

        $rawSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8
        $rawPrivate = Get-Content -LiteralPath $PrivatePacketPath -Raw -Encoding UTF8
        $safe = $rawSafe | ConvertFrom-Json
        $private = $rawPrivate | ConvertFrom-Json
        $privateSha = (Get-FileHash -LiteralPath $PrivatePacketPath -Algorithm SHA256).Hash.ToLowerInvariant()

        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "current-hh-native-content-correlated-value-schema-v1" -or
            $safe.authorization_ref -ne $AuthorizationRef -or
            $safe.source_m36_report_sha256 -ne $ExpectedM36ReportSha256 -or
            $safe.acquisition_mode -ne "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY" -or
            [int]$safe.discovered_resume_count -ne 5 -or
            [int]$safe.sampled_resume_count -ne 3 -or
            [int]$safe.authenticated_get_count -ne 8 -or
            [int]$safe.stable_structure_count -ne 3 -or
            [int]$safe.hh_page_navigation_count -ne 0 -or
            [int]$safe.required_section_count -ne 7 -or
            -not [bool]$safe.source_mapping_complete -or
            [int]$safe.direct_serialization_rule_ready_count -ne 0 -or
            [bool]$safe.serialization_ready -or
            [int]$safe.native_content_identity_ready_count -ne 0 -or
            [int]$safe.expected_content_hash_ready_count -ne 0 -or
            [int]$safe.inventory_version_identity_ready_count -ne 0 -or
            [int]$safe.write_surface_ready_count -ne 0 -or
            [int]$safe.post_write_readback_ready_count -ne 0 -or
            [int]$safe.ready_for_explicit_authorization_count -ne 0 -or
            [int]$safe.raw_html_persisted_count -ne 0 -or
            [int]$safe.raw_resume_id_persisted_count -ne 0 -or
            [int]$safe.external_write_count -ne 0 -or
            [int]$safe.pipeline_write_count -ne 0 -or
            [int]$safe.hh_mutation_count -ne 0 -or
            [bool]$safe.materialization_authority -or
            [bool]$safe.mutation_authority -or
            [string]$safe.private_packet_sha256 -ne $privateSha
        ) { throw "M37_SAFE_REPORT_INVALID" }

        $hhMethods = @($safe.hh_request_methods)
        if ($hhMethods.Count -ne 1 -or [string]$hhMethods[0] -ne "GET") {
            throw "M37_HH_METHOD_SET_INVALID"
        }
        $controlMethods = @($safe.local_loopback_control_methods)
        $resultMethods = @($safe.local_loopback_result_methods)
        if ($controlMethods.Count -ne 1 -or [string]$controlMethods[0] -ne "GET") {
            throw "M37_LOOPBACK_CONTROL_METHOD_INVALID"
        }
        if ($resultMethods.Count -ne 1 -or [string]$resultMethods[0] -ne "POST") {
            throw "M37_LOOPBACK_RESULT_METHOD_INVALID"
        }
        foreach ($name in @(
            "extension_wake_navigation_count",
            "extension_reload_navigation_count",
            "extension_ready_handshake_count",
            "extension_worker_ready_handshake_count"
        )) {
            if ([int]$safe.$name -ne 1) { throw ("M37_EXTENSION_LIFECYCLE_INVALID:" + $name) }
        }
        if ([int]$safe.local_loopback_wake_navigation_count -ne 0) {
            throw "M37_LOOPBACK_WAKE_NAVIGATION_INVALID"
        }

        $schemaReady = [int]$safe.native_value_schema_ready_count
        if ($schemaReady -lt 4 -or $schemaReady -gt 7) {
            throw "M37_SCHEMA_READY_COUNT_INVALID"
        }
        $unresolvedValue = @($safe.unresolved_value_schema_sections)
        if ($unresolvedValue.Count -ne (7 - $schemaReady)) {
            throw "M37_UNRESOLVED_VALUE_SCHEMA_ACCOUNTING_INVALID"
        }
        foreach ($name in $unresolvedValue) {
            if ($TargetSections -notcontains [string]$name) {
                throw ("M37_UNEXPECTED_UNRESOLVED_VALUE_SCHEMA:" + [string]$name)
            }
        }
        $unresolvedSerialization = @($safe.unresolved_serialization_sections)
        if ($unresolvedSerialization.Count -ne 7) {
            throw "M37_SERIALIZATION_UNRESOLVED_ACCOUNTING_INVALID"
        }
        foreach ($name in $AllSections) {
            if ($unresolvedSerialization -notcontains $name) {
                throw ("M37_SERIALIZATION_SECTION_MISSING:" + $name)
            }
        }

        $sections = @($safe.sections)
        if ($sections.Count -ne 7) { throw "M37_SECTION_ACCOUNTING_INVALID" }
        $expectedAliases = [ordered]@{
            desired_role = "title"
            summary = "resume_about"
            core_competencies = "key_skills"
            experience = "experience"
            education = "education"
            languages = "language"
            certification = "certificate"
        }
        foreach ($section in $sections) {
            $name = [string]$section.section
            if (-not $expectedAliases.Contains($name)) { throw ("M37_SECTION_NAME_INVALID:" + $name) }
            if ([string]$section.structural_alias -ne [string]$expectedAliases[$name]) {
                throw ("M37_SECTION_ALIAS_INVALID:" + $name)
            }
            $ready = [bool]$section.canonical_value_schema_ready
            if ($TargetSections -contains $name) {
                if ([string]$section.schema_source -ne "M37_CONTENT_CORRELATION") {
                    throw ("M37_TARGET_SCHEMA_SOURCE_INVALID:" + $name)
                }
                $support = [int]$section.content_correlation_sample_support_count
                if ($ready) {
                    if ($support -ne 3) { throw ("M37_TARGET_SUPPORT_INVALID:" + $name) }
                    if ([string]$section.canonical_value_schema_sha256 -notmatch "^sha256:[0-9a-f]{64}$") {
                        throw ("M37_TARGET_SCHEMA_HASH_INVALID:" + $name)
                    }
                    if ([string]::IsNullOrWhiteSpace([string]$section.canonical_value_shape_class)) {
                        throw ("M37_TARGET_SHAPE_MISSING:" + $name)
                    }
                    if ([string]::IsNullOrWhiteSpace([string]$section.selected_native_candidate_alias)) {
                        throw ("M37_TARGET_NATIVE_ALIAS_MISSING:" + $name)
                    }
                }
                elseif ($support -ne 0) {
                    throw ("M37_UNRESOLVED_TARGET_SUPPORT_INVALID:" + $name)
                }
                $sampleEvidence = @($section.sample_evidence)
                if ($sampleEvidence.Count -ne 3) { throw ("M37_TARGET_SAMPLE_EVIDENCE_INVALID:" + $name) }
            }
            else {
                if (-not $ready -or [string]$section.schema_source -ne "M36_ACCEPTED") {
                    throw ("M37_INHERITED_SCHEMA_INVALID:" + $name)
                }
            }
        }

        if (
            $private.state -ne "PASS" -or
            $private.source_contract_ref -ne "current-hh-native-content-correlated-value-schema-v1" -or
            $private.authorization_ref -ne $AuthorizationRef -or
            $private.source_m36_report_sha256 -ne $ExpectedM36ReportSha256 -or
            [int]$private.discovered_resume_count -ne 5 -or
            [int]$private.sampled_resume_count -ne 3 -or
            [int]$private.authenticated_get_count -ne 8 -or
            [int]$private.stable_structure_count -ne 3 -or
            [int]$private.hh_page_navigation_count -ne 0 -or
            [int]$private.raw_html_persisted_count -ne 0 -or
            [int]$private.raw_resume_id_persisted_count -ne 0 -or
            [int]$private.external_write_count -ne 0 -or
            [int]$private.pipeline_write_count -ne 0 -or
            [int]$private.hh_mutation_count -ne 0 -or
            [bool]$private.materialization_authority -or
            [bool]$private.mutation_authority
        ) { throw "M37_PRIVATE_PACKET_INVALID" }

        $samples = @($private.samples)
        if ($samples.Count -ne 3) { throw "M37_PRIVATE_SAMPLE_COUNT_INVALID" }
        foreach ($sample in $samples) {
            if ([bool]$sample.structure_equal -ne $true) { throw "M37_PRIVATE_SAMPLE_DRIFT" }
            if ([string]$sample.resume_ref -notmatch "^hmac-sha256:[0-9a-f]{64}$") {
                throw "M37_PRIVATE_RESUME_REF_INVALID"
            }
            $reads = @($sample.reads)
            if ($reads.Count -ne 2) { throw "M37_PRIVATE_READ_COUNT_INVALID" }
            if ([string]$reads[0].private_structure_sha256 -ne [string]$reads[1].private_structure_sha256) {
                throw "M37_PRIVATE_STRUCTURE_HASH_DRIFT"
            }
            foreach ($read in $reads) {
                $targetProperties = @($read.targets.PSObject.Properties.Name)
                foreach ($target in $TargetSections) {
                    if ($targetProperties -notcontains $target) {
                        throw ("M37_PRIVATE_TARGET_MISSING:" + $target)
                    }
                    $item = $read.targets.$target
                    if ([bool]$item.selected) {
                        if ([string]$item.schema_sha256 -notmatch "^sha256:[0-9a-f]{64}$") {
                            throw ("M37_PRIVATE_SCHEMA_HASH_INVALID:" + $target)
                        }
                        if ([string]$item.content_digest_sha256 -notmatch "^sha256:[0-9a-f]{64}$") {
                            throw ("M37_PRIVATE_CONTENT_DIGEST_INVALID:" + $target)
                        }
                        if ($null -eq $item.schema) { throw ("M37_PRIVATE_SCHEMA_MISSING:" + $target) }
                        if ([int]$item.matched_leaf_count -lt 1) {
                            throw ("M37_PRIVATE_MATCH_COUNT_INVALID:" + $target)
                        }
                    }
                }
            }
        }

        $safeForbidden = '"(resume_ref|resume_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|text|path|segments|content_digest_sha256|schema)"\s*:'
        if ($rawSafe -match $safeForbidden) { throw ("M37_SAFE_FORBIDDEN_KEY:" + $Matches[1]) }
        $privateForbidden = '"(resume_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|raw_html|raw_text|raw_value|value_text|candidate_text)"\s*:'
        if ($rawPrivate -match $privateForbidden) { throw ("M37_PRIVATE_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawSafe -match 'https://hh\.ru/resume/' -or $rawPrivate -match 'https://hh\.ru/resume/') {
            throw "M37_RAW_RESUME_RESOURCE_LEAK"
        }

        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.private_packet_sha256 = $privateSha
        $receipt.discovered_resume_count = [int]$safe.discovered_resume_count
        $receipt.sampled_resume_count = [int]$safe.sampled_resume_count
        $receipt.authenticated_get_count = [int]$safe.authenticated_get_count
        $receipt.native_value_schema_ready_count = $schemaReady
        $receipt.unresolved_value_schema_sections = @($unresolvedValue | ForEach-Object { [string]$_ })
        $receipt.unresolved_serialization_sections = @($unresolvedSerialization | ForEach-Object { [string]$_ })
        $receipt.hh_request_methods = @($hhMethods | ForEach-Object { [string]$_ })
        $receipt.steps += [ordered]@{
            name = "m37_content_correlated_value_schema"
            passed = $true
            detail = ("value_schema=" + $schemaReady + "/7 direct_rules=0/7 GET=8 writes=0")
        }

        $finalStatus = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        $finalHead = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        if ($finalHead -ne $headSha) { throw "M37_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($finalStatus)) { throw "M37_WORKTREE_DIRTY_AFTER_GATE" }
        $receipt.steps += [ordered]@{ name = "clean_exact_head_readback"; passed = $true; detail = $finalHead }

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host ($safe | ConvertTo-Json -Compress -Depth 16)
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
