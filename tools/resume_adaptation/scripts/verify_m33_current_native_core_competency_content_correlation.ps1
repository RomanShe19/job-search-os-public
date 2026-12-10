[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"

$M32SafePath = Join-Path $RuntimeDir "m32_current_native_core_competency_cardinality_safe_report.json"
$SafeReportPath = Join-Path $RuntimeDir "m33_current_native_core_competency_content_correlation_safe_report.json"
$PrivatePacketPath = Join-Path $RuntimeDir "m33_current_native_core_competency_content_correlation.local.json"
$ReceiptPath = Join-Path $RuntimeDir "m33_current_native_core_competency_content_correlation_exact_head_receipt.json"

$ExpectedM32SafeSha256 = "b4949ae63d7547df6e95bdc14740c4e0b8f237593323ce6c62f139b82b81f125"
$AuthorizationRef = "research/process/RESUME_ADAPTATION_RUNTIME_M23_BROWSER_NATIVE_READ_ONLY_AUTHORIZATION_2026-09-15.md"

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
        & $Python -m compileall -q @compileTargets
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
        source_m32_safe_report_sha256 = $null
        safe_report_sha256 = $null
        private_packet_sha256 = $null
        discovered_resume_count = $null
        sampled_resume_count = $null
        authenticated_get_count = $null
        field_mapping_ready_count = $null
        presentation_mapping_ready_count = $null
        native_field_presentation_mapping_complete = $false
        unresolved_sections = @()
        selected_core_competency_alias = $null
        hh_request_methods = @()
        hh_page_navigation_count = 0
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M33 is bounded GET-only opaque JSON/DOM content correlation for core_competencies."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M33_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M33_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M33_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m32_safe_report_sha256 = Assert-Hash -Path $M32SafePath -Expected $ExpectedM32SafeSha256 -Label "M33_M32_SAFE_REPORT"
        $receipt.steps += [ordered]@{ name = "accepted_mapping_source_binding"; passed = $true; detail = "Accepted M32 safe report hash pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "M33_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "M33_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS" }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivatePacketPath -Force -ErrorAction SilentlyContinue

        & $python -m resume_adaptation.current_native_core_competency_content_correlation_cli `
            --m32-safe-report $M32SafePath `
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
                    throw ("M33_ASSESSMENT_STOPPED_SAFE:" + $stoppedError)
                }
            }
            throw ("M33_ASSESSMENT_CLI_FAILED:" + $AssessmentExit)
        }

        foreach ($path in @($SafeReportPath, $PrivatePacketPath)) {
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
                throw ("M33_OUTPUT_MISSING:" + $path)
            }
        }

        $rawSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8
        $rawPrivate = Get-Content -LiteralPath $PrivatePacketPath -Raw -Encoding UTF8
        $safe = $rawSafe | ConvertFrom-Json
        $private = $rawPrivate | ConvertFrom-Json
        $privateSha = (Get-FileHash -LiteralPath $PrivatePacketPath -Algorithm SHA256).Hash.ToLowerInvariant()

        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "current-hh-native-core-competency-content-correlation-v1" -or
            $safe.authorization_ref -ne $AuthorizationRef -or
            $safe.source_m32_safe_report_sha256 -ne $ExpectedM32SafeSha256 -or
            $safe.acquisition_mode -ne "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY" -or
            [int]$safe.discovered_resume_count -ne 5 -or
            [int]$safe.sampled_resume_count -ne 3 -or
            [int]$safe.authenticated_get_count -ne 8 -or
            [int]$safe.stable_structure_count -ne 3 -or
            [int]$safe.hh_page_navigation_count -ne 0 -or
            [int]$safe.required_section_count -ne 7 -or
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
        ) { throw "M33_SAFE_REPORT_INVALID" }

        $hhMethods = @($safe.hh_request_methods)
        if ($hhMethods.Count -ne 1 -or [string]$hhMethods[0] -ne "GET") {
            throw "M33_HH_METHOD_SET_INVALID"
        }
        $controlMethods = @($safe.local_loopback_control_methods)
        $resultMethods = @($safe.local_loopback_result_methods)
        if ($controlMethods.Count -ne 1 -or [string]$controlMethods[0] -ne "GET") {
            throw "M33_LOOPBACK_CONTROL_METHOD_INVALID"
        }
        if ($resultMethods.Count -ne 1 -or [string]$resultMethods[0] -ne "POST") {
            throw "M33_LOOPBACK_RESULT_METHOD_INVALID"
        }
        foreach ($name in @(
            "extension_wake_navigation_count",
            "extension_reload_navigation_count",
            "extension_ready_handshake_count",
            "extension_worker_ready_handshake_count"
        )) {
            if ([int]$safe.$name -ne 1) { throw ("M33_EXTENSION_LIFECYCLE_INVALID:" + $name) }
        }
        if ([int]$safe.local_loopback_wake_navigation_count -ne 0) {
            throw "M33_LOOPBACK_WAKE_NAVIGATION_INVALID"
        }

        $fieldReady = [int]$safe.field_mapping_ready_count
        $presentationReady = [int]$safe.presentation_mapping_ready_count
        $unresolved = @($safe.unresolved_sections)
        $selected = $safe.selected_core_competency_alias
        if ([bool]$safe.native_field_presentation_mapping_complete) {
            if ($fieldReady -ne 7 -or $presentationReady -ne 7 -or $unresolved.Count -ne 0) {
                throw "M33_COMPLETE_MAPPING_ACCOUNTING_INVALID"
            }
            if ([string]::IsNullOrWhiteSpace([string]$selected)) {
                throw "M33_COMPLETE_SELECTED_ALIAS_MISSING"
            }
        }
        else {
            if ($fieldReady -ne 6 -or $presentationReady -ne 6 -or $unresolved.Count -ne 1 -or [string]$unresolved[0] -ne "core_competencies") {
                throw "M33_INCOMPLETE_MAPPING_ACCOUNTING_INVALID"
            }
            if ($null -ne $selected) { throw "M33_INCOMPLETE_SELECTED_ALIAS_PRESENT" }
        }

        $sections = @($safe.sections)
        if ($sections.Count -ne 7) { throw "M33_SECTION_ACCOUNTING_INVALID" }

        if (
            $private.state -ne "PASS" -or
            $private.source_contract_ref -ne "current-hh-native-core-competency-content-correlation-v1" -or
            $private.authorization_ref -ne $AuthorizationRef -or
            $private.source_m32_safe_report_sha256 -ne $ExpectedM32SafeSha256 -or
            [int]$private.discovered_resume_count -ne 5 -or
            [int]$private.sampled_resume_count -ne 3 -or
            [int]$private.authenticated_get_count -ne 8 -or
            [int]$private.stable_structure_count -ne 3 -or
            [int]$private.raw_html_persisted_count -ne 0 -or
            [int]$private.raw_resume_id_persisted_count -ne 0 -or
            [int]$private.external_write_count -ne 0 -or
            [int]$private.pipeline_write_count -ne 0 -or
            [int]$private.hh_mutation_count -ne 0 -or
            [bool]$private.materialization_authority -or
            [bool]$private.mutation_authority
        ) { throw "M33_PRIVATE_PACKET_INVALID" }

        $samples = @($private.samples)
        if ($samples.Count -ne 3) { throw "M33_PRIVATE_SAMPLE_COUNT_INVALID" }
        foreach ($sample in $samples) {
            if ([bool]$sample.structure_equal -ne $true) { throw "M33_PRIVATE_SAMPLE_DRIFT" }
            $reads = @($sample.reads)
            if ($reads.Count -ne 2) { throw "M33_PRIVATE_READ_COUNT_INVALID" }
            if ([string]$reads[0].structure_sha256 -ne [string]$reads[1].structure_sha256) {
                throw "M33_PRIVATE_STRUCTURE_HASH_DRIFT"
            }
            if ([string]$sample.resume_ref -notmatch "^hmac-sha256:[0-9a-f]{64}$") {
                throw "M33_PRIVATE_RESUME_REF_INVALID"
            }
        }

        $safeForbidden = '"(resume_ref|resume_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|text|path|segments|fingerprint|hmac)"\s*:'
        if ($rawSafe -match $safeForbidden) { throw ("M33_SAFE_FORBIDDEN_KEY:" + $Matches[1]) }
        $privateForbidden = '"(resume_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|text|path|segments|fingerprint|hmac)"\s*:'
        if ($rawPrivate -match $privateForbidden) { throw ("M33_PRIVATE_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawSafe -match 'https://hh\.ru/resume/' -or $rawPrivate -match 'https://hh\.ru/resume/') {
            throw "M33_RAW_RESUME_RESOURCE_LEAK"
        }

        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.private_packet_sha256 = $privateSha
        $receipt.discovered_resume_count = [int]$safe.discovered_resume_count
        $receipt.sampled_resume_count = [int]$safe.sampled_resume_count
        $receipt.authenticated_get_count = [int]$safe.authenticated_get_count
        $receipt.field_mapping_ready_count = $fieldReady
        $receipt.presentation_mapping_ready_count = $presentationReady
        $receipt.native_field_presentation_mapping_complete = [bool]$safe.native_field_presentation_mapping_complete
        $receipt.unresolved_sections = @($unresolved | ForEach-Object { [string]$_ })
        $receipt.selected_core_competency_alias = if ($null -eq $selected) { $null } else { [string]$selected }
        $receipt.hh_request_methods = @("GET")
        $receipt.steps += [ordered]@{
            name = "m33_opaque_content_correlation"
            passed = $true
            detail = ("field=" + $fieldReady + "/7 presentation=" + $presentationReady + "/7 complete=" + [string]$receipt.native_field_presentation_mapping_complete)
        }

        $finalStatus = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        $finalHead = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        if ($finalHead -ne $headSha) { throw "M33_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($finalStatus)) { throw "M33_WORKTREE_DIRTY_AFTER_GATE" }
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
