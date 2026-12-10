[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"

$M37SafePath = Join-Path $RuntimeDir "m37_current_native_value_schema_content_correlation_safe_report.json"
$SafeReportPath = Join-Path $RuntimeDir "m46_current_editor_native_identity_safe_report.json"
$PrivatePacketPath = Join-Path $RuntimeDir "m46_current_editor_native_identity.local.json"
$ReceiptPath = Join-Path $RuntimeDir "m46_current_editor_native_identity_exact_head_receipt.json"

$ExpectedM37SafeSha256 = "24469c93de5d2a53e18a1fefc687b1db7a6765e42392198838e7f4fc649dd1b7"
$AuthorizationRef = "research/process/RESUME_ADAPTATION_RUNTIME_M43_EDITOR_GET_ONLY_AUTHORIZATION_AND_EDUCATION_TOPOLOGY_2026-09-16.md"
$PolicyRef = "research/process/RESUME_ADAPTATION_RUNTIME_M45_SECTION_MUTABILITY_AND_PRESERVE_POLICY_2026-09-16.md"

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
        ($Receipt | ConvertTo-Json -Depth 20) + [Environment]::NewLine,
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
        source_m37_safe_report_sha256 = $null
        safe_report_sha256 = $null
        private_packet_sha256 = $null
        authenticated_get_count = $null
        native_value_schema_ready_count = $null
        mutable_editor_mapping_ready_count = $null
        preserve_native_identity_ready_count = $null
        remaining_stage2_blockers = @()
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M46 is bounded M43-authorized GET-only editor/native identity evidence; no HH mutation."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M46_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M46_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M46_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m37_safe_report_sha256 = Assert-Hash -Path $M37SafePath -Expected $ExpectedM37SafeSha256 -Label "M46_M37_SAFE_REPORT"
        $receipt.steps += [ordered]@{ name = "accepted_stage2_source_binding"; passed = $true; detail = "Accepted M37 safe report hash pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "M46_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "M46_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS" }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivatePacketPath -Force -ErrorAction SilentlyContinue

        & $python -m resume_adaptation.current_editor_native_identity_probe_cli `
            --m37-safe-report $M37SafePath `
            --safe-output $SafeReportPath `
            --private-output $PrivatePacketPath `
            --timeout 45
        $AssessmentExit = $LASTEXITCODE
        if ($AssessmentExit -ne 0) {
            if (Test-Path -LiteralPath $SafeReportPath -PathType Leaf) {
                $stopped = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $stoppedError = [string]$stopped.error
                if (-not [string]::IsNullOrWhiteSpace($stoppedError)) {
                    throw ("M46_ASSESSMENT_STOPPED_SAFE:" + $stoppedError)
                }
            }
            throw ("M46_ASSESSMENT_CLI_FAILED:" + $AssessmentExit)
        }

        foreach ($path in @($SafeReportPath, $PrivatePacketPath)) {
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
                throw ("M46_OUTPUT_MISSING:" + $path)
            }
        }

        $rawSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8
        $rawPrivate = Get-Content -LiteralPath $PrivatePacketPath -Raw -Encoding UTF8
        $safe = $rawSafe | ConvertFrom-Json
        $private = $rawPrivate | ConvertFrom-Json
        $privateSha = (Get-FileHash -LiteralPath $PrivatePacketPath -Algorithm SHA256).Hash.ToLowerInvariant()

        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "current-hh-editor-native-identity-probe-v1" -or
            $safe.authorization_ref -ne $AuthorizationRef -or
            $safe.section_policy_ref -ne $PolicyRef -or
            $safe.source_m37_report_sha256 -ne $ExpectedM37SafeSha256 -or
            $safe.acquisition_mode -ne "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY_EDITORS" -or
            [int]$safe.sampled_resume_count -ne 1 -or
            [int]$safe.discovered_resume_count -lt 1 -or
            [int]$safe.authenticated_get_count -lt 10 -or
            [int]$safe.authenticated_get_count -gt 16 -or
            [int]$safe.request_budget -ne 16 -or
            [int]$safe.legacy_direct_serialization_rule_ready_count -ne 0 -or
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
        ) { throw "M46_SAFE_REPORT_INVALID" }

        $hhMethods = @($safe.hh_request_methods)
        if ($hhMethods.Count -ne 1 -or [string]$hhMethods[0] -ne "GET") {
            throw "M46_HH_METHOD_SET_INVALID"
        }
        if ([int]$safe.hh_page_navigation_count -ne 0) { throw "M46_HH_NAVIGATION_INVALID" }
        $controlMethods = @($safe.local_loopback_control_methods)
        $resultMethods = @($safe.local_loopback_result_methods)
        if ($controlMethods.Count -ne 1 -or [string]$controlMethods[0] -ne "GET") {
            throw "M46_LOOPBACK_CONTROL_METHOD_INVALID"
        }
        if ($resultMethods.Count -ne 1 -or [string]$resultMethods[0] -ne "POST") {
            throw "M46_LOOPBACK_RESULT_METHOD_INVALID"
        }
        foreach ($name in @(
            "extension_wake_navigation_count",
            "extension_reload_navigation_count",
            "extension_ready_handshake_count",
            "extension_worker_ready_handshake_count"
        )) {
            if ([int]$safe.$name -ne 1) { throw ("M46_EXTENSION_LIFECYCLE_INVALID:" + $name) }
        }
        if ([int]$safe.local_loopback_wake_navigation_count -ne 0) {
            throw "M46_LOOPBACK_WAKE_NAVIGATION_INVALID"
        }

        $schemaReady = [int]$safe.native_value_schema_ready_count
        $mutableReady = [int]$safe.mutable_editor_mapping_ready_count
        $preserveReady = [int]$safe.preserve_native_identity_ready_count
        if ($schemaReady -lt 4 -or $schemaReady -gt 7) { throw "M46_SCHEMA_READY_COUNT_INVALID" }
        if ($mutableReady -lt 0 -or $mutableReady -gt 4) { throw "M46_MUTABLE_READY_COUNT_INVALID" }
        if ($preserveReady -lt 0 -or $preserveReady -gt 3) { throw "M46_PRESERVE_READY_COUNT_INVALID" }

        $sections = @($safe.sections)
        if ($sections.Count -ne 7) { throw "M46_SECTION_COUNT_INVALID" }
        $expectedPolicies = [ordered]@{
            desired_role = "ADAPTATION_ELIGIBLE"
            summary = "ADAPTATION_ELIGIBLE"
            core_competencies = "ADAPTATION_ELIGIBLE"
            experience = "ADAPTATION_ELIGIBLE"
            education = "PRESERVE_ONLY"
            languages = "PRESERVE_ONLY"
            certification = "PRESERVE_ONLY"
        }
        foreach ($section in $sections) {
            $name = [string]$section.section
            if (-not $expectedPolicies.Contains($name)) { throw ("M46_SECTION_UNKNOWN:" + $name) }
            if ([string]$section.policy -ne [string]$expectedPolicies[$name]) {
                throw ("M46_SECTION_POLICY_INVALID:" + $name)
            }
            if ([bool]$section.native_candidate_ready) {
                if ([string]$section.native_schema_sha256 -notmatch "^sha256:[0-9a-f]{64}$") {
                    throw ("M46_NATIVE_SCHEMA_HASH_INVALID:" + $name)
                }
                if ([string]$section.native_identity_sha256 -notmatch "^sha256:[0-9a-f]{64}$") {
                    throw ("M46_NATIVE_IDENTITY_HASH_INVALID:" + $name)
                }
            }
        }

        $blockers = @($safe.remaining_stage2_blockers)
        if ($blockers.Count -lt 1) { throw "M46_STAGE2_BLOCKERS_MISSING" }
        if ($blockers -notcontains "EXPECTED_NATIVE_CONTENT_HASH_UNRESOLVED") {
            throw "M46_EXPECTED_HASH_BLOCKER_MISSING"
        }

        if (
            $private.state -ne "PASS" -or
            $private.source_contract_ref -ne "current-hh-editor-native-identity-probe-v1" -or
            $private.authorization_ref -ne $AuthorizationRef -or
            $private.section_policy_ref -ne $PolicyRef -or
            $private.source_m37_report_sha256 -ne $ExpectedM37SafeSha256 -or
            [int]$private.raw_html_persisted_count -ne 0 -or
            [int]$private.raw_resume_id_persisted_count -ne 0 -or
            [int]$private.external_write_count -ne 0 -or
            [int]$private.pipeline_write_count -ne 0 -or
            [int]$private.hh_mutation_count -ne 0 -or
            [bool]$private.materialization_authority -or
            [bool]$private.mutation_authority
        ) { throw "M46_PRIVATE_PACKET_INVALID" }
        if ([string]$private.resume_ref -notmatch "^hmac-sha256:[0-9a-f]{64}$") {
            throw "M46_PRIVATE_RESUME_REF_INVALID"
        }

        $safeForbidden = '"(resume_ref|resume_id|item_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|raw_value|value_text|schema|controls)"\s*:'
        if ($rawSafe -match $safeForbidden) { throw ("M46_SAFE_FORBIDDEN_KEY:" + $Matches[1]) }
        $privateForbidden = '"(resume_id|item_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|raw_value|value_text|value)"\s*:'
        if ($rawPrivate -match $privateForbidden) { throw ("M46_PRIVATE_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawSafe -match 'https://hh\.ru/resume/' -or $rawPrivate -match 'https://hh\.ru/resume/') {
            throw "M46_RAW_RESUME_RESOURCE_LEAK"
        }
        if ($rawSafe -match 'https://hh\.ru/profile/edit/' -or $rawPrivate -match 'https://hh\.ru/profile/edit/') {
            throw "M46_RAW_PROFILE_RESOURCE_LEAK"
        }

        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.private_packet_sha256 = $privateSha
        $receipt.authenticated_get_count = [int]$safe.authenticated_get_count
        $receipt.native_value_schema_ready_count = $schemaReady
        $receipt.mutable_editor_mapping_ready_count = $mutableReady
        $receipt.preserve_native_identity_ready_count = $preserveReady
        $receipt.remaining_stage2_blockers = @($blockers | ForEach-Object { [string]$_ })
        $receipt.steps += [ordered]@{
            name = "m46_editor_native_identity_probe"
            passed = $true
            detail = ("schema=" + $schemaReady + "/7 mutable_editor=" + $mutableReady + "/4 preserve_identity=" + $preserveReady + "/3 GET=" + [int]$safe.authenticated_get_count + " writes=0")
        }

        $finalStatus = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        $finalHead = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        if ($finalHead -ne $headSha) { throw "M46_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($finalStatus)) { throw "M46_WORKTREE_DIRTY_AFTER_GATE" }
        $receipt.steps += [ordered]@{ name = "clean_exact_head_readback"; passed = $true; detail = $finalHead }

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host ($safe | ConvertTo-Json -Compress -Depth 20)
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
finally {
    Pop-Location
}
