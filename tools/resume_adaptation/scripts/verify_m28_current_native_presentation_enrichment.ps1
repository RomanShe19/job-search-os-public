[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$M27ReportPath = Join-Path $RuntimeDir "m27_current_native_mapping_refinement_report.json"
$SafeReportPath = Join-Path $RuntimeDir "m28_current_native_presentation_enrichment_safe_report.json"
$PrivatePacketPath = Join-Path $RuntimeDir "m28_current_native_presentation_enrichment.local.json"
$ReceiptPath = Join-Path $RuntimeDir "m28_current_native_presentation_enrichment_exact_head_receipt.json"
$ExpectedM27ReportSha256 = "5ba2afea3280dd5220a5c4d84ff0ca7e28ff2d82c37db82887dfc2e70629195a"
$ExpectedAuthorizationRef = "research/process/RESUME_ADAPTATION_RUNTIME_M23_BROWSER_NATIVE_READ_ONLY_AUTHORIZATION_2026-09-15.md"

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
        source_m27_report_sha256 = $null
        authorization_ref = $ExpectedAuthorizationRef
        safe_report_sha256 = $null
        private_packet_sha256 = $null
        discovered_resume_count = $null
        sampled_resume_count = $null
        authenticated_get_count = $null
        stable_structure_count = $null
        field_mapping_ready_count = $null
        presentation_mapping_ready_count = $null
        native_field_presentation_mapping_complete = $false
        unresolved_sections = @()
        hh_request_methods = @()
        hh_page_navigation_count = $null
        local_loopback_control_methods = @()
        local_loopback_result_methods = @()
        local_loopback_wake_navigation_count = $null
        extension_wake_navigation_count = $null
        extension_reload_navigation_count = $null
        extension_ready_handshake_count = $null
        extension_worker_ready_handshake_count = $null
        raw_html_persisted_count = 0
        raw_resume_id_persisted_count = 0
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M28 remains inside field/presentation mapping and performs bounded authenticated GET-only structural enrichment."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M28_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M28_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M28_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m27_report_sha256 = Assert-Hash -Path $M27ReportPath -Expected $ExpectedM27ReportSha256 -Label "M28_M27_REPORT"
        $receipt.steps += [ordered]@{ name = "accepted_m27_source_binding"; passed = $true; detail = "Accepted M27 report hash pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "M28_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "M28_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS" }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivatePacketPath -Force -ErrorAction SilentlyContinue
        & $python -m resume_adaptation.current_native_presentation_enrichment_cli `
            --m27-report $M27ReportPath `
            --safe-output $SafeReportPath `
            --private-output $PrivatePacketPath `
            --sample-limit 3
        $ObservationExit = $LASTEXITCODE
        if ($ObservationExit -ne 0) {
            if (Test-Path -LiteralPath $SafeReportPath -PathType Leaf) {
                $stoppedSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $stoppedError = [string]$stoppedSafe.error
                if (-not [string]::IsNullOrWhiteSpace($stoppedError)) {
                    throw ("M28_OBSERVATION_STOPPED_SAFE:" + $stoppedError)
                }
            }
            throw ("M28_OBSERVATION_CLI_FAILED:" + $ObservationExit)
        }
        if (-not (Test-Path -LiteralPath $SafeReportPath -PathType Leaf)) { throw "M28_SAFE_REPORT_MISSING" }
        if (-not (Test-Path -LiteralPath $PrivatePacketPath -PathType Leaf)) { throw "M28_PRIVATE_PACKET_MISSING" }

        $rawSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8
        $safe = $rawSafe | ConvertFrom-Json
        $rawPrivate = Get-Content -LiteralPath $PrivatePacketPath -Raw -Encoding UTF8
        $privatePacket = $rawPrivate | ConvertFrom-Json
        $privateHash = (Get-FileHash -LiteralPath $PrivatePacketPath -Algorithm SHA256).Hash.ToLowerInvariant()

        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "current-hh-native-presentation-enrichment-v1" -or
            $safe.authorization_ref -ne $ExpectedAuthorizationRef -or
            $safe.source_m27_report_sha256 -ne $ExpectedM27ReportSha256 -or
            $safe.acquisition_mode -ne "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY" -or
            [int]$safe.hh_page_navigation_count -ne 0 -or
            [int]$safe.local_loopback_wake_navigation_count -ne 0 -or
            [int]$safe.extension_wake_navigation_count -ne 1 -or
            [int]$safe.extension_reload_navigation_count -ne 1 -or
            [int]$safe.extension_ready_handshake_count -ne 1 -or
            [int]$safe.extension_worker_ready_handshake_count -ne 1 -or
            [int]$safe.sampled_resume_count -ne 3 -or
            [int]$safe.authenticated_get_count -ne 8 -or
            [int]$safe.stable_structure_count -ne 3 -or
            [int]$safe.required_section_count -ne 7 -or
            [int]$safe.field_mapping_ready_count -lt 0 -or
            [int]$safe.field_mapping_ready_count -gt 7 -or
            [int]$safe.presentation_mapping_ready_count -lt 0 -or
            [int]$safe.presentation_mapping_ready_count -gt 7 -or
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
            [string]$safe.private_packet_sha256 -ne $privateHash
        ) { throw "M28_SAFE_REPORT_INVALID" }

        $sections = @($safe.sections)
        $unresolved = @($safe.unresolved_sections)
        if ($sections.Count -ne 7) { throw "M28_SECTION_ACCOUNTING_INVALID" }
        if ([bool]$safe.native_field_presentation_mapping_complete) {
            if ([int]$safe.field_mapping_ready_count -ne 7 -or [int]$safe.presentation_mapping_ready_count -ne 7 -or $unresolved.Count -ne 0) {
                throw "M28_COMPLETE_MAPPING_ACCOUNTING_INVALID"
            }
        }
        elseif ($unresolved.Count -eq 0) {
            throw "M28_INCOMPLETE_MAPPING_WITHOUT_GAPS"
        }

        $hhMethods = @($safe.hh_request_methods)
        if ($hhMethods.Count -ne 1 -or [string]$hhMethods[0] -ne "GET") { throw "M28_HH_METHOD_SET_INVALID" }
        $loopbackControlMethods = @($safe.local_loopback_control_methods)
        if ($loopbackControlMethods.Count -ne 1 -or [string]$loopbackControlMethods[0] -ne "GET") { throw "M28_LOOPBACK_CONTROL_METHOD_SET_INVALID" }
        $loopbackResultMethods = @($safe.local_loopback_result_methods)
        if ($loopbackResultMethods.Count -ne 1 -or [string]$loopbackResultMethods[0] -ne "POST") { throw "M28_LOOPBACK_RESULT_METHOD_SET_INVALID" }

        if (
            $privatePacket.state -ne "PASS" -or
            $privatePacket.authorization_ref -ne $ExpectedAuthorizationRef -or
            $privatePacket.source_m27_report_sha256 -ne $ExpectedM27ReportSha256 -or
            [int]$privatePacket.hh_page_navigation_count -ne 0 -or
            [int]$privatePacket.raw_html_persisted_count -ne 0 -or
            [int]$privatePacket.raw_resume_id_persisted_count -ne 0 -or
            [int]$privatePacket.hh_mutation_count -ne 0 -or
            [bool]$privatePacket.materialization_authority -or
            [bool]$privatePacket.mutation_authority
        ) { throw "M28_PRIVATE_PACKET_INVALID" }

        $samples = @($privatePacket.samples)
        if ($samples.Count -ne 3) { throw "M28_PRIVATE_SAMPLE_COUNT_INVALID" }
        foreach ($sample in $samples) {
            if (-not [bool]$sample.structure_equal) { throw "M28_PRIVATE_STRUCTURE_DRIFT" }
            if ([string]$sample.resume_ref -notmatch '^hmac-sha256:[0-9a-f]{64}$') { throw "M28_PRIVATE_OPAQUE_REF_INVALID" }
            if (@($sample.reads).Count -ne 2) { throw "M28_PRIVATE_READ_COUNT_INVALID" }
        }

        $forbiddenSafe = '"(resume_ref|resume_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|text)"\s*:'
        if ($rawSafe -match $forbiddenSafe) { throw ("M28_SAFE_REPORT_FORBIDDEN_KEY:" + $Matches[1]) }
        $forbiddenPrivate = '"(resume_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|text)"\s*:'
        if ($rawPrivate -match $forbiddenPrivate) { throw ("M28_PRIVATE_PACKET_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawPrivate -match 'https://hh\.ru/resume/' -or $rawPrivate -match '"/resume/[A-Za-z0-9_-]{8,128}"') {
            throw "M28_PRIVATE_RAW_RESUME_RESOURCE_LEAK"
        }

        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.private_packet_sha256 = $privateHash
        $receipt.discovered_resume_count = [int]$safe.discovered_resume_count
        $receipt.sampled_resume_count = [int]$safe.sampled_resume_count
        $receipt.authenticated_get_count = [int]$safe.authenticated_get_count
        $receipt.stable_structure_count = [int]$safe.stable_structure_count
        $receipt.field_mapping_ready_count = [int]$safe.field_mapping_ready_count
        $receipt.presentation_mapping_ready_count = [int]$safe.presentation_mapping_ready_count
        $receipt.native_field_presentation_mapping_complete = [bool]$safe.native_field_presentation_mapping_complete
        $receipt.unresolved_sections = @($unresolved | ForEach-Object { [string]$_ })
        $receipt.hh_request_methods = @($hhMethods | ForEach-Object { [string]$_ })
        $receipt.hh_page_navigation_count = [int]$safe.hh_page_navigation_count
        $receipt.local_loopback_control_methods = @($loopbackControlMethods | ForEach-Object { [string]$_ })
        $receipt.local_loopback_result_methods = @($loopbackResultMethods | ForEach-Object { [string]$_ })
        $receipt.local_loopback_wake_navigation_count = [int]$safe.local_loopback_wake_navigation_count
        $receipt.extension_wake_navigation_count = [int]$safe.extension_wake_navigation_count
        $receipt.extension_reload_navigation_count = [int]$safe.extension_reload_navigation_count
        $receipt.extension_ready_handshake_count = [int]$safe.extension_ready_handshake_count
        $receipt.extension_worker_ready_handshake_count = [int]$safe.extension_worker_ready_handshake_count
        $receipt.steps += [ordered]@{
            name = "m28_presentation_enrichment"
            passed = $true
            detail = ("field=" + $receipt.field_mapping_ready_count + "/7 presentation=" + $receipt.presentation_mapping_ready_count + "/7 complete=" + $receipt.native_field_presentation_mapping_complete)
        }

        $finalStatus = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        $finalHead = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        if ($finalHead -ne $headSha) { throw "M28_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($finalStatus)) { throw "M28_WORKTREE_DIRTY_AFTER_GATE" }
        $receipt.steps += [ordered]@{ name = "clean_exact_head_readback"; passed = $true; detail = $finalHead }

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host ($safe | ConvertTo-Json -Compress -Depth 14)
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
