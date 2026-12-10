[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"

$M47SafePath = Join-Path $RuntimeDir "m47_scoped_editor_source_correlation_safe_report.json"
$M47PrivatePath = Join-Path $RuntimeDir "m47_scoped_editor_source_correlation.local.json"
$SafeReportPath = Join-Path $RuntimeDir "m48_current_membership_preserve_identity_safe_report.json"
$PrivatePacketPath = Join-Path $RuntimeDir "m48_current_membership_preserve_identity.local.json"
$ReceiptPath = Join-Path $RuntimeDir "m48_current_membership_preserve_identity_exact_head_receipt.json"

$ExpectedM47SafeSha256 = "19c882f78611ece8cfef9910e2ab283e9e066ccf20622a9b6eb9f5dfe52388a2"
$ExpectedM47PrivateSha256 = "381315458bf3d43ef6916b653cd751470cad57337a1836025583556cbb6ac763"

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
        source_m47_safe_report_sha256 = $null
        source_m47_private_packet_sha256 = $null
        safe_report_sha256 = $null
        private_packet_sha256 = $null
        authenticated_get_count = $null
        native_content_identity_ready_count = $null
        experience_membership_ready = $null
        primary_education_membership_ready = $null
        certificate_identity_ready = $null
        auxiliary_preserve_identity_ready = $null
        remaining_stage2_blockers = @()
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M48 is targeted M43-authorized GET-only membership/preserve identity evidence."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M48_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M48_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M48_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m47_safe_report_sha256 = Assert-Hash -Path $M47SafePath -Expected $ExpectedM47SafeSha256 -Label "M48_M47_SAFE"
        $receipt.source_m47_private_packet_sha256 = Assert-Hash -Path $M47PrivatePath -Expected $ExpectedM47PrivateSha256 -Label "M48_M47_PRIVATE"
        $receipt.steps += [ordered]@{ name = "accepted_source_binding"; passed = $true; detail = "Accepted M47 safe/private hashes pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "M48_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "M48_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS" }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivatePacketPath -Force -ErrorAction SilentlyContinue
        & $python -m resume_adaptation.current_membership_preserve_identity_probe_cli `
            --m47-safe-report $M47SafePath `
            --m47-private $M47PrivatePath `
            --safe-output $SafeReportPath `
            --private-output $PrivatePacketPath `
            --timeout 45
        $assessmentExit = $LASTEXITCODE
        if ($assessmentExit -ne 0) {
            if (Test-Path -LiteralPath $SafeReportPath -PathType Leaf) {
                $stopped = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
                if (-not [string]::IsNullOrWhiteSpace([string]$stopped.error)) {
                    throw ("M48_ASSESSMENT_STOPPED_SAFE:" + [string]$stopped.error)
                }
            }
            throw ("M48_ASSESSMENT_CLI_FAILED:" + $assessmentExit)
        }

        foreach ($path in @($SafeReportPath, $PrivatePacketPath)) {
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
                throw ("M48_OUTPUT_MISSING:" + $path)
            }
        }

        $rawSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8
        $rawPrivate = Get-Content -LiteralPath $PrivatePacketPath -Raw -Encoding UTF8
        $safe = $rawSafe | ConvertFrom-Json
        $private = $rawPrivate | ConvertFrom-Json
        $privateSha = (Get-FileHash -LiteralPath $PrivatePacketPath -Algorithm SHA256).Hash.ToLowerInvariant()

        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "current-hh-membership-preserve-identity-v1" -or
            $safe.source_m47_safe_report_sha256 -ne $ExpectedM47SafeSha256 -or
            $safe.source_m47_private_packet_sha256 -ne $ExpectedM47PrivateSha256 -or
            $safe.acquisition_mode -ne "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY_MEMBERSHIP_PRESERVE_IDENTITY" -or
            [int]$safe.sampled_resume_count -ne 1 -or
            [int]$safe.discovered_resume_count -lt 1 -or
            [int]$safe.authenticated_get_count -lt 3 -or
            [int]$safe.authenticated_get_count -gt 16 -or
            [int]$safe.request_budget -ne 16 -or
            [bool]$safe.serialization_ready -or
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
        ) { throw "M48_SAFE_REPORT_INVALID" }

        $hhMethods = @($safe.hh_request_methods)
        if ($hhMethods.Count -ne 1 -or [string]$hhMethods[0] -ne "GET") {
            throw "M48_HH_METHOD_SET_INVALID"
        }
        if ([int]$safe.hh_page_navigation_count -ne 0) { throw "M48_HH_NAVIGATION_INVALID" }
        $controlMethods = @($safe.local_loopback_control_methods)
        $resultMethods = @($safe.local_loopback_result_methods)
        if ($controlMethods.Count -ne 1 -or [string]$controlMethods[0] -ne "GET") {
            throw "M48_LOOPBACK_CONTROL_INVALID"
        }
        if ($resultMethods.Count -ne 1 -or [string]$resultMethods[0] -ne "POST") {
            throw "M48_LOOPBACK_RESULT_INVALID"
        }
        foreach ($name in @(
            "extension_wake_navigation_count",
            "extension_reload_navigation_count",
            "extension_ready_handshake_count",
            "extension_worker_ready_handshake_count"
        )) {
            if ([int]$safe.$name -ne 1) { throw ("M48_EXTENSION_LIFECYCLE_INVALID:" + $name) }
        }
        if ([int]$safe.local_loopback_wake_navigation_count -ne 0) { throw "M48_LOOPBACK_WAKE_INVALID" }

        $identityReady = [int]$safe.native_content_identity_ready_count
        if ($identityReady -lt 4 -or $identityReady -gt 7) { throw "M48_IDENTITY_READY_COUNT_INVALID" }
        if (@($safe.section_identity_ready.PSObject.Properties).Count -ne 7) {
            throw "M48_SECTION_READY_COUNT_INVALID"
        }
        if ([int]$safe.executed_item_editor_get_count -lt 1 -or [int]$safe.executed_item_editor_get_count -gt 14) {
            throw "M48_ITEM_GET_COUNT_INVALID"
        }
        $blockers = @($safe.remaining_stage2_blockers)
        if ($blockers -notcontains "EXPECTED_NATIVE_CONTENT_HASH_UNRESOLVED") {
            throw "M48_EXPECTED_HASH_BLOCKER_MISSING"
        }
        foreach ($section in @("desired_role", "summary", "core_competencies", "experience")) {
            if ($blockers -notcontains ("SOURCE_SERIALIZATION_RULE_UNRESOLVED:" + $section)) {
                throw ("M48_SOURCE_RULE_BLOCKER_MISSING:" + $section)
            }
        }

        if (
            $private.state -ne "PASS" -or
            $private.source_contract_ref -ne "current-hh-membership-preserve-identity-v1" -or
            [int]$private.raw_html_persisted_count -ne 0 -or
            [int]$private.raw_resume_id_persisted_count -ne 0 -or
            [int]$private.external_write_count -ne 0 -or
            [int]$private.pipeline_write_count -ne 0 -or
            [int]$private.hh_mutation_count -ne 0 -or
            [bool]$private.materialization_authority -or
            [bool]$private.mutation_authority
        ) { throw "M48_PRIVATE_PACKET_INVALID" }

        $forbidden = '"(resume_id|item_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|raw_value|value_text|source_locator|fact_id)"\s*:'
        if ($rawSafe -match $forbidden) { throw ("M48_SAFE_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawPrivate -match $forbidden) { throw ("M48_PRIVATE_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawSafe -match 'https://hh\.ru/(?:resume|profile/edit)/' -or $rawPrivate -match 'https://hh\.ru/(?:resume|profile/edit)/') {
            throw "M48_RAW_HH_RESOURCE_LEAK"
        }

        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.private_packet_sha256 = $privateSha
        $receipt.authenticated_get_count = [int]$safe.authenticated_get_count
        $receipt.native_content_identity_ready_count = $identityReady
        $receipt.experience_membership_ready = [bool]$safe.experience_membership_ready
        $receipt.primary_education_membership_ready = [bool]$safe.primary_education_membership_ready
        $receipt.certificate_identity_ready = [bool]$safe.certificate_identity_ready
        $receipt.auxiliary_preserve_identity_ready = [bool]$safe.auxiliary_preserve_identity_ready
        $receipt.remaining_stage2_blockers = $blockers
        $receipt.state = "PASS"
        $receipt.steps += [ordered]@{
            name = "m48_membership_preserve_identity"
            passed = $true
            detail = ("identity=" + $identityReady + "/7; GET=" + [int]$safe.authenticated_get_count)
        }
        Write-Receipt -Receipt $receipt
        Write-Host ($rawSafe.Trim())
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
