[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$P1InputPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"

$M46SafePath = Join-Path $RuntimeDir "m46_current_editor_native_identity_safe_report.json"
$M46PrivatePath = Join-Path $RuntimeDir "m46_current_editor_native_identity.local.json"
$SafeReportPath = Join-Path $RuntimeDir "m47_scoped_editor_source_correlation_safe_report.json"
$PrivatePacketPath = Join-Path $RuntimeDir "m47_scoped_editor_source_correlation.local.json"
$ReceiptPath = Join-Path $RuntimeDir "m47_scoped_editor_source_correlation_exact_head_receipt.json"

$ExpectedM46SafeSha256 = "c3e37b20afd8a6f95725a6b6568562bf7f96497022abbec55c571910b93ae1b9"
$ExpectedM46PrivateSha256 = "0c1aba2cb9566096e06c0323c9503263ada39730af250e83d161ebb0e8732ee1"
$ExpectedP1InputSha256 = "8b41400863fd4b798783efa880df630a9bfb0e320a7f25ff143b45c910d3a722"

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
        source_m46_safe_report_sha256 = $null
        source_m46_private_packet_sha256 = $null
        source_p1_input_sha256 = $null
        safe_report_sha256 = $null
        private_packet_sha256 = $null
        authenticated_get_count = $null
        native_content_identity_ready_count = $null
        source_serialization_rule_candidate_ready_count = $null
        remaining_stage2_blockers = @()
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
        note = "M47 is M43-authorized GET-only scope-first native identity and transient source/editor correlation evidence."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M47_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M47_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M47_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $receipt.source_m46_safe_report_sha256 = Assert-Hash -Path $M46SafePath -Expected $ExpectedM46SafeSha256 -Label "M47_M46_SAFE"
        $receipt.source_m46_private_packet_sha256 = Assert-Hash -Path $M46PrivatePath -Expected $ExpectedM46PrivateSha256 -Label "M47_M46_PRIVATE"
        $receipt.source_p1_input_sha256 = Assert-Hash -Path $P1InputPath -Expected $ExpectedP1InputSha256 -Label "M47_P1_INPUT"
        $receipt.steps += [ordered]@{ name = "accepted_source_binding"; passed = $true; detail = "Accepted M46 safe/private and P1 master hashes pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "M47_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "M47_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS" }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivatePacketPath -Force -ErrorAction SilentlyContinue
        & $python -m resume_adaptation.current_scoped_editor_source_correlation_cli `
            --m46-safe-report $M46SafePath `
            --m46-private $M46PrivatePath `
            --p1-input $P1InputPath `
            --safe-output $SafeReportPath `
            --private-output $PrivatePacketPath `
            --timeout 45
        $assessmentExit = $LASTEXITCODE
        if ($assessmentExit -ne 0) {
            if (Test-Path -LiteralPath $SafeReportPath -PathType Leaf) {
                $stopped = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
                if (-not [string]::IsNullOrWhiteSpace([string]$stopped.error)) {
                    throw ("M47_ASSESSMENT_STOPPED_SAFE:" + [string]$stopped.error)
                }
            }
            throw ("M47_ASSESSMENT_CLI_FAILED:" + $assessmentExit)
        }

        foreach ($path in @($SafeReportPath, $PrivatePacketPath)) {
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw ("M47_OUTPUT_MISSING:" + $path) }
        }
        $rawSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8
        $rawPrivate = Get-Content -LiteralPath $PrivatePacketPath -Raw -Encoding UTF8
        $safe = $rawSafe | ConvertFrom-Json
        $private = $rawPrivate | ConvertFrom-Json
        $privateSha = (Get-FileHash -LiteralPath $PrivatePacketPath -Algorithm SHA256).Hash.ToLowerInvariant()

        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "current-hh-scoped-editor-source-correlation-v1" -or
            $safe.source_m46_safe_report_sha256 -ne $ExpectedM46SafeSha256 -or
            $safe.source_m46_private_packet_sha256 -ne $ExpectedM46PrivateSha256 -or
            $safe.source_p1_input_sha256 -ne $ExpectedP1InputSha256 -or
            $safe.acquisition_mode -ne "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY_SCOPED_EDITOR_SOURCE_CORRELATION" -or
            [int]$safe.sampled_resume_count -ne 1 -or
            [int]$safe.discovered_resume_count -lt 1 -or
            [int]$safe.authenticated_get_count -lt 6 -or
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
        ) { throw "M47_SAFE_REPORT_INVALID" }

        $hhMethods = @($safe.hh_request_methods)
        if ($hhMethods.Count -ne 1 -or [string]$hhMethods[0] -ne "GET") { throw "M47_HH_METHOD_SET_INVALID" }
        if ([int]$safe.hh_page_navigation_count -ne 0) { throw "M47_HH_NAVIGATION_INVALID" }
        $controlMethods = @($safe.local_loopback_control_methods)
        $resultMethods = @($safe.local_loopback_result_methods)
        if ($controlMethods.Count -ne 1 -or [string]$controlMethods[0] -ne "GET") { throw "M47_LOOPBACK_CONTROL_INVALID" }
        if ($resultMethods.Count -ne 1 -or [string]$resultMethods[0] -ne "POST") { throw "M47_LOOPBACK_RESULT_INVALID" }
        foreach ($name in @("extension_wake_navigation_count", "extension_reload_navigation_count", "extension_ready_handshake_count", "extension_worker_ready_handshake_count")) {
            if ([int]$safe.$name -ne 1) { throw ("M47_EXTENSION_LIFECYCLE_INVALID:" + $name) }
        }
        if ([int]$safe.local_loopback_wake_navigation_count -ne 0) { throw "M47_LOOPBACK_WAKE_INVALID" }

        $identityReady = [int]$safe.native_content_identity_ready_count
        $ruleReady = [int]$safe.source_serialization_rule_candidate_ready_count
        $scopedReady = [int]$safe.scoped_alias_identity_ready_count
        if ($identityReady -lt 0 -or $identityReady -gt 7) { throw "M47_IDENTITY_READY_COUNT_INVALID" }
        if ($ruleReady -lt 0 -or $ruleReady -gt 4) { throw "M47_RULE_READY_COUNT_INVALID" }
        if ($scopedReady -lt 0 -or $scopedReady -gt 7) { throw "M47_SCOPED_READY_COUNT_INVALID" }
        if (@($safe.sections).Count -ne 7) { throw "M47_SECTION_COUNT_INVALID" }
        if (@($safe.remaining_stage2_blockers) -notcontains "EXPECTED_NATIVE_CONTENT_HASH_UNRESOLVED") { throw "M47_EXPECTED_HASH_BLOCKER_MISSING" }
        if ([int]$safe.executed_item_editor_get_count -lt 0 -or [int]$safe.executed_item_editor_get_count -gt 10) { throw "M47_ITEM_GET_COUNT_INVALID" }

        if (
            $private.state -ne "PASS" -or
            $private.source_contract_ref -ne "current-hh-scoped-editor-source-correlation-v1" -or
            [int]$private.raw_html_persisted_count -ne 0 -or
            [int]$private.raw_resume_id_persisted_count -ne 0 -or
            [int]$private.external_write_count -ne 0 -or
            [int]$private.pipeline_write_count -ne 0 -or
            [int]$private.hh_mutation_count -ne 0 -or
            [bool]$private.materialization_authority -or
            [bool]$private.mutation_authority
        ) { throw "M47_PRIVATE_PACKET_INVALID" }

        $forbidden = '"(resume_id|item_id|exact_url|cookie|hhtoken|raw_curl|authenticated_html|dpapi|html|raw_value|value_text|source_locator|fact_id)"\s*:'
        if ($rawSafe -match $forbidden) { throw ("M47_SAFE_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawPrivate -match $forbidden) { throw ("M47_PRIVATE_FORBIDDEN_KEY:" + $Matches[1]) }
        if ($rawSafe -match 'https://hh\.ru/(?:resume|profile/edit)/' -or $rawPrivate -match 'https://hh\.ru/(?:resume|profile/edit)/') { throw "M47_RAW_HH_RESOURCE_LEAK" }

        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.private_packet_sha256 = $privateSha
        $receipt.authenticated_get_count = [int]$safe.authenticated_get_count
        $receipt.native_content_identity_ready_count = $identityReady
        $receipt.source_serialization_rule_candidate_ready_count = $ruleReady
        $receipt.remaining_stage2_blockers = @($safe.remaining_stage2_blockers)
        $receipt.state = "PASS"
        $receipt.steps += [ordered]@{ name = "m47_scoped_editor_source_correlation"; passed = $true; detail = ("identity=" + $identityReady + "/7; rule_candidates=" + $ruleReady + "/4; GET=" + [int]$safe.authenticated_get_count) }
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
