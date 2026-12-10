[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$M22ReportPath = Join-Path $RuntimeDir "m22_current_native_serialization_foundation_report.json"
$SafeReportPath = Join-Path $RuntimeDir "m23_browser_native_resume_observation_safe_report.json"
$PrivatePacketPath = Join-Path $RuntimeDir "m23_browser_native_resume_observation.local.json"
$ReceiptPath = Join-Path $RuntimeDir "m23_browser_native_resume_observation_exact_head_receipt.json"
$ExpectedM22ReportSha256 = "938bdfbae748b824eb23667f3c2e7eb896c9135fc3608eeb433c921b1ac83cd7"
$AcceptedM22ImplementationHead = "dca33ae599d017cf5a13b05a13664ed0e9f3442b"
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
        accepted_m22_implementation_head = $AcceptedM22ImplementationHead
        source_m22_report_sha256 = $null
        authorization_ref = $ExpectedAuthorizationRef
        safe_report_sha256 = $null
        private_packet_sha256 = $null
        candidate_count = 39
        current_native_binding_ready_count = 38
        discovered_resume_count = $null
        sampled_resume_count = $null
        authenticated_get_count = $null
        stable_structure_count = $null
        hh_request_methods = @()
        hh_page_navigation_count = $null
        local_loopback_control_methods = @()
        local_loopback_result_methods = @()
        local_loopback_wake_navigation_count = $null
        extension_wake_navigation_count = $null
        extension_ready_handshake_count = $null
        extension_reload_navigation_count = $null
        extension_worker_ready_handshake_count = $null
        raw_html_persisted_count = 0
        raw_resume_id_persisted_count = 0
        native_content_identity_ready_count = 0
        expected_content_hash_ready_count = 0
        ready_for_explicit_authorization_count = 0
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M23 is explicit user-authorized GET-only browser-extension observation. It grants no native content identity or write authority."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M23_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M23_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M23_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m22_report_sha256 = Assert-Hash -Path $M22ReportPath -Expected $ExpectedM22ReportSha256 -Label "M23_M22_REPORT"
        $receipt.steps += [ordered]@{ name = "accepted_source_binding"; passed = $true; detail = "Accepted M22 report identity pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "M23_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "M23_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS" }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivatePacketPath -Force -ErrorAction SilentlyContinue
        & $python -m resume_adaptation.browser_native_resume_observation_cli `
            --m22-report $M22ReportPath `
            --safe-output $SafeReportPath `
            --private-output $PrivatePacketPath `
            --sample-limit 3
        $ObservationExit = $LASTEXITCODE
        if ($ObservationExit -ne 0) {
            if (Test-Path -LiteralPath $SafeReportPath -PathType Leaf) {
                $stoppedSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $stoppedError = [string]$stoppedSafe.error
                if (-not [string]::IsNullOrWhiteSpace($stoppedError)) {
                    throw ("M23_OBSERVATION_STOPPED_SAFE:" + $stoppedError)
                }
            }
            throw ("M23_OBSERVATION_CLI_FAILED:" + $ObservationExit)
        }
        if (-not (Test-Path -LiteralPath $SafeReportPath -PathType Leaf)) { throw "M23_SAFE_REPORT_MISSING" }
        if (-not (Test-Path -LiteralPath $PrivatePacketPath -PathType Leaf)) { throw "M23_PRIVATE_PACKET_MISSING" }

        $rawSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8
        $safe = $rawSafe | ConvertFrom-Json
        $rawPrivate = Get-Content -LiteralPath $PrivatePacketPath -Raw -Encoding UTF8
        $privatePacket = $rawPrivate | ConvertFrom-Json
        $privateHash = (Get-FileHash -LiteralPath $PrivatePacketPath -Algorithm SHA256).Hash.ToLowerInvariant()

        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "hh-browser-native-resume-observation-v1" -or
            $safe.authorization_ref -ne $ExpectedAuthorizationRef -or
            $safe.acquisition_mode -ne "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY" -or
            [int]$safe.hh_page_navigation_count -ne 0 -or
            [int]$safe.local_loopback_wake_navigation_count -ne 0 -or
            [int]$safe.extension_wake_navigation_count -ne 1 -or
            [int]$safe.extension_ready_handshake_count -ne 1 -or
            [int]$safe.extension_reload_navigation_count -ne 1 -or
            [int]$safe.extension_worker_ready_handshake_count -ne 1 -or
            [int]$safe.candidate_count -ne 39 -or
            [int]$safe.current_native_binding_ready_count -ne 38 -or
            [int]$safe.sampled_resume_count -lt 1 -or
            [int]$safe.sampled_resume_count -gt 3 -or
            [int]$safe.authenticated_get_count -lt 4 -or
            [int]$safe.authenticated_get_count -gt 8 -or
            [int]$safe.stable_structure_count -ne [int]$safe.sampled_resume_count -or
            [int]$safe.raw_html_persisted_count -ne 0 -or
            [int]$safe.raw_resume_id_persisted_count -ne 0 -or
            [int]$safe.native_content_identity_ready_count -ne 0 -or
            [int]$safe.expected_content_hash_ready_count -ne 0 -or
            [int]$safe.ready_for_explicit_authorization_count -ne 0 -or
            [int]$safe.external_write_count -ne 0 -or
            [int]$safe.pipeline_write_count -ne 0 -or
            [int]$safe.hh_mutation_count -ne 0 -or
            [bool]$safe.materialization_authority -or
            [bool]$safe.mutation_authority -or
            [string]$safe.private_packet_sha256 -ne $privateHash
        ) { throw "M23_SAFE_REPORT_INVALID" }

        $hhMethods = @($safe.hh_request_methods)
        if ($hhMethods.Count -ne 1 -or [string]$hhMethods[0] -ne "GET") { throw "M23_HH_METHOD_SET_INVALID" }
        $loopbackControlMethods = @($safe.local_loopback_control_methods)
        if ($loopbackControlMethods.Count -ne 1 -or [string]$loopbackControlMethods[0] -ne "GET") { throw "M23_LOOPBACK_CONTROL_METHOD_SET_INVALID" }
        $loopbackMethods = @($safe.local_loopback_result_methods)
        if ($loopbackMethods.Count -ne 1 -or [string]$loopbackMethods[0] -ne "POST") { throw "M23_LOOPBACK_METHOD_SET_INVALID" }

        if (
            $privatePacket.state -ne "PASS" -or
            $privatePacket.authorization_ref -ne $ExpectedAuthorizationRef -or
            [int]$privatePacket.hh_page_navigation_count -ne 0 -or
            [int]$privatePacket.local_loopback_wake_navigation_count -ne 0 -or
            [int]$privatePacket.extension_wake_navigation_count -ne 1 -or
            [int]$privatePacket.extension_ready_handshake_count -ne 1 -or
            [int]$privatePacket.extension_reload_navigation_count -ne 1 -or
            [int]$privatePacket.extension_worker_ready_handshake_count -ne 1 -or
            [int]$privatePacket.raw_html_persisted_count -ne 0 -or
            [int]$privatePacket.raw_resume_id_persisted_count -ne 0 -or
            [int]$privatePacket.hh_mutation_count -ne 0 -or
            [bool]$privatePacket.materialization_authority -or
            [bool]$privatePacket.mutation_authority
        ) { throw "M23_PRIVATE_PACKET_INVALID" }

        $privateHhMethods = @($privatePacket.hh_request_methods)
        if ($privateHhMethods.Count -ne 1 -or [string]$privateHhMethods[0] -ne "GET") { throw "M23_PRIVATE_HH_METHOD_SET_INVALID" }
        $privateLoopbackControlMethods = @($privatePacket.local_loopback_control_methods)
        if ($privateLoopbackControlMethods.Count -ne 1 -or [string]$privateLoopbackControlMethods[0] -ne "GET") { throw "M23_PRIVATE_LOOPBACK_CONTROL_METHOD_SET_INVALID" }
        $privateLoopbackMethods = @($privatePacket.local_loopback_result_methods)
        if ($privateLoopbackMethods.Count -ne 1 -or [string]$privateLoopbackMethods[0] -ne "POST") { throw "M23_PRIVATE_LOOPBACK_METHOD_SET_INVALID" }

        $samples = @($privatePacket.samples)
        if ($samples.Count -ne [int]$safe.sampled_resume_count) { throw "M23_PRIVATE_SAMPLE_COUNT_INVALID" }
        foreach ($sample in $samples) {
            if (-not [bool]$sample.structure_equal) { throw "M23_PRIVATE_STRUCTURE_DRIFT" }
            if ([string]$sample.resume_ref -notmatch '^hmac-sha256:[0-9a-f]{64}$') { throw "M23_PRIVATE_OPAQUE_REF_INVALID" }
        }

        $forbiddenSafe = '"(resume_ref|resume_id|exact_url|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi|html|text)"\s*:'
        if ($rawSafe -match $forbiddenSafe) { throw ("M23_SAFE_REPORT_FORBIDDEN_KEY:" + $Matches[1]) }
        $forbiddenPrivate = '"(resume_id|exact_url|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi|html|text)"\s*:'
        if ($rawPrivate -match $forbiddenPrivate) { throw ("M23_PRIVATE_PACKET_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawPrivate -match 'https://hh\.ru/resume/' -or $rawPrivate -match '"/resume/[A-Za-z0-9_-]{8,128}"') {
            throw "M23_PRIVATE_RAW_RESUME_RESOURCE_LEAK"
        }

        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.private_packet_sha256 = $privateHash
        $receipt.discovered_resume_count = [int]$safe.discovered_resume_count
        $receipt.sampled_resume_count = [int]$safe.sampled_resume_count
        $receipt.authenticated_get_count = [int]$safe.authenticated_get_count
        $receipt.stable_structure_count = [int]$safe.stable_structure_count
        $receipt.hh_request_methods = @($hhMethods | ForEach-Object { [string]$_ })
        $receipt.hh_page_navigation_count = [int]$safe.hh_page_navigation_count
        $receipt.local_loopback_control_methods = @($loopbackControlMethods | ForEach-Object { [string]$_ })
        $receipt.local_loopback_result_methods = @($loopbackMethods | ForEach-Object { [string]$_ })
        $receipt.local_loopback_wake_navigation_count = [int]$safe.local_loopback_wake_navigation_count
        $receipt.extension_wake_navigation_count = [int]$safe.extension_wake_navigation_count
        $receipt.extension_ready_handshake_count = [int]$safe.extension_ready_handshake_count
        $receipt.extension_reload_navigation_count = [int]$safe.extension_reload_navigation_count
        $receipt.extension_worker_ready_handshake_count = [int]$safe.extension_worker_ready_handshake_count
        $receipt.raw_html_persisted_count = [int]$safe.raw_html_persisted_count
        $receipt.raw_resume_id_persisted_count = [int]$safe.raw_resume_id_persisted_count
        $receipt.steps += [ordered]@{
            name = "m23_browser_native_get_only_observation"
            passed = $true
            detail = "Authenticated GET-only structural observation captured with zero HH navigation, exact installed-extension wake handshake, and no raw HTML/resume IDs persisted."
        }

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) { throw "M23_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) { throw "M23_WORKTREE_DIRTY_AFTER" }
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
