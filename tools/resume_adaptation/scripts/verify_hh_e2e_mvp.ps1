[CmdletBinding()]
param([string]$PayloadPath)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$AuthorizationPath = Join-Path $RepoRoot "research\process\RESUME_ADAPTATION_RUNTIME_E2E_MVP_LIVE_WRITE_AUTHORIZATION_2026-09-16.md"
$SafeReportPath = Join-Path $RuntimeDir "hh_e2e_mvp_safe_report.json"
$PrivateReportPath = Join-Path $RuntimeDir "hh_e2e_mvp.local.json"
$ReceiptPath = Join-Path $RuntimeDir "hh_e2e_mvp_exact_head_receipt.json"
$ExpectedContract = "hh-resume-e2e-mvp-live-write-v1"
$ExpectedAuthorization = "research/process/RESUME_ADAPTATION_RUNTIME_E2E_MVP_LIVE_WRITE_AUTHORIZATION_2026-09-16.md"
$ExpectedTargetFingerprint = "c87b2ad980e520e36e9d4eca3b3aa67bb5c513428b25fecf707bd9f935253c34"

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = @(& git @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw ("GIT_COMMAND_FAILED: git " + ($Arguments -join " "))
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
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
        authorization_ref = $ExpectedAuthorization
        target_resume_id_sha256 = $ExpectedTargetFingerprint
        content_mode = $null
        payload_sha256 = $null
        safe_report_sha256 = $null
        private_report_sha256 = $null
        hh_get_count = 0
        hh_mutation_count = 0
        pipeline_write_count = 0
        application_write_count = 0
        master_resume_write_count = 0
        readback_position = $false
        readback_about = $false
        readback_key_skills = $false
        steps = @()
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "E2E_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "E2E_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "E2E_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        $ResolvedPayloadPath = $null
        $ExpectedPayloadSha256 = $null
        if (-not [string]::IsNullOrWhiteSpace($PayloadPath)) {
            if (-not (Test-Path -LiteralPath $PayloadPath -PathType Leaf)) { throw "E2E_PAYLOAD_MISSING" }
            $ResolvedPayloadPath = (Resolve-Path -LiteralPath $PayloadPath).Path
            $repoPrefix = $RepoRoot.TrimEnd("\") + "\"
            if (-not $ResolvedPayloadPath.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw "E2E_PAYLOAD_OUTSIDE_EXACT_HEAD"
            }
            $ExpectedPayloadSha256 = (Get-FileHash -LiteralPath $ResolvedPayloadPath -Algorithm SHA256).Hash.ToLowerInvariant()
            $receipt.steps += [ordered]@{ name = "vacancy_adaptation_payload_bound"; passed = $true; detail = $ExpectedPayloadSha256 }
        }

        if (-not (Test-Path -LiteralPath $AuthorizationPath -PathType Leaf)) {
            throw "E2E_AUTHORIZATION_RECORD_MISSING"
        }
        $authorization = Get-Content -LiteralPath $AuthorizationPath -Raw -Encoding UTF8
        if ($authorization -notmatch [Regex]::Escape($ExpectedTargetFingerprint)) {
            throw "E2E_AUTHORIZATION_TARGET_FINGERPRINT_MISSING"
        }
        if ($authorization -match 'https://hh\.ru/resume/[A-Za-z0-9_-]{8,128}') {
            throw "E2E_AUTHORIZATION_RAW_RESUME_RESOURCE_PRESENT"
        }
        $receipt.steps += [ordered]@{ name = "explicit_live_write_authorization"; passed = $true; detail = $ExpectedTargetFingerprint }

        $manifestPath = Join-Path $HhPackageRoot "browser_extension\phase15_native\manifest.json"
        $wakePath = Join-Path $HhPackageRoot "browser_extension\phase15_native\e2e_wake.js"
        $contentPath = Join-Path $HhPackageRoot "browser_extension\phase15_native\e2e_content.js"
        foreach ($path in @($manifestPath, $wakePath, $contentPath)) {
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw ("E2E_EXTENSION_FILE_MISSING:" + $path) }
        }
        $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ([string]$manifest.version -ne "0.2.4") { throw "E2E_EXTENSION_VERSION_INVALID" }
        $contentScripts = @($manifest.content_scripts | ForEach-Object { @($_.js) })
        if ($contentScripts -notcontains "e2e_content.js") { throw "E2E_EXTENSION_CONTENT_HANDLER_NOT_LOADED" }
        $wakeSource = Get-Content -LiteralPath $wakePath -Raw -Encoding UTF8
        $contentSource = Get-Content -LiteralPath $contentPath -Raw -Encoding UTF8
        if ($wakeSource -notmatch 'resume-e2e-write-page-v1') { throw "E2E_EXTENSION_WAKE_CONTRACT_MISSING" }
        if ($wakeSource -notmatch 'MAX_COMMANDS_PER_WAKE = 3') { throw "E2E_EXTENSION_WRITE_BUDGET_INVALID" }
        if ($contentSource -notmatch 'resume-e2e-write-editor') { throw "E2E_EXTENSION_CONTENT_CONTRACT_MISSING" }
        if (-not $contentSource.Contains($ExpectedTargetFingerprint)) {
            throw "E2E_EXTENSION_TARGET_FINGERPRINT_MISSING"
        }
        if (-not $contentSource.Contains('crypto.subtle.digest("SHA-256"')) {
            throw "E2E_EXTENSION_TARGET_HASH_GUARD_MISSING"
        }
        if (-not $contentSource.Contains('E2E_TARGET_RESUME_MISMATCH')) {
            throw "E2E_EXTENSION_TARGET_MISMATCH_GUARD_MISSING"
        }
        $receipt.steps += [ordered]@{ name = "bounded_extension_write_surface"; passed = $true; detail = "designated resume fingerprint + position/about/keySkills only" }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"

        Invoke-PythonGate -Python $python -WorkingDirectory $HhPackageRoot -Label "E2E_HH_RETRIEVAL"
        Invoke-PythonGate -Python $python -WorkingDirectory $PackageRoot -Label "E2E_RESUME_ADAPTATION"
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "hh_retrieval + resume_adaptation compileall/full pytest/ruff PASS before live mutation" }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivateReportPath -Force -ErrorAction SilentlyContinue
        $cliArguments = @(
            "-m",
            "resume_adaptation.hh_e2e_mvp_cli",
            "--safe-report",
            $SafeReportPath,
            "--private-report",
            $PrivateReportPath
        )
        if ($null -ne $ResolvedPayloadPath) {
            $cliArguments += @("--payload", $ResolvedPayloadPath)
        }
        & $python @cliArguments
        $e2eExit = $LASTEXITCODE
        if ($e2eExit -ne 0) {
            if (Test-Path -LiteralPath $SafeReportPath -PathType Leaf) {
                $stoppedRaw = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8
                $stopped = $stoppedRaw | ConvertFrom-Json
                $receipt.hh_get_count = [int]$stopped.hh_get_count
                $receipt.hh_mutation_count = [int]$stopped.hh_mutation_count
                $receipt.content_mode = $stopped.content_mode
                $receipt.payload_sha256 = $stopped.payload_sha256
                Write-Receipt -Receipt $receipt
                Write-Host ($stoppedRaw.Trim())
                throw ("E2E_LIVE_OPERATION_STOPPED_SAFE:" + [string]$stopped.error)
            }
            throw ("E2E_LIVE_OPERATION_FAILED:" + $e2eExit)
        }

        if (-not (Test-Path -LiteralPath $SafeReportPath -PathType Leaf)) { throw "E2E_SAFE_REPORT_MISSING" }
        if (-not (Test-Path -LiteralPath $PrivateReportPath -PathType Leaf)) { throw "E2E_PRIVATE_REPORT_MISSING" }
        $rawSafe = Get-Content -LiteralPath $SafeReportPath -Raw -Encoding UTF8
        $safe = $rawSafe | ConvertFrom-Json

        if (
            [int]$safe.schema_version -ne 1 -or
            [string]$safe.source_contract_ref -ne $ExpectedContract -or
            [string]$safe.authorization_ref -ne $ExpectedAuthorization -or
            [string]$safe.state -ne "PASS" -or
            [string]$safe.target_resume_id_sha256 -ne $ExpectedTargetFingerprint -or
            [int]$safe.hh_get_count -ne 7 -or
            [int]$safe.hh_mutation_count -ne 3 -or
            [int]$safe.pipeline_write_count -ne 0 -or
            [int]$safe.application_write_count -ne 0 -or
            [int]$safe.master_resume_write_count -ne 0 -or
            [bool]$safe.application_submission_possible -or
            -not [bool]$safe.readback.position -or
            -not [bool]$safe.readback.about -or
            -not [bool]$safe.readback.keySkills
        ) { throw "E2E_SAFE_REPORT_INVALID" }

        if ($null -ne $ResolvedPayloadPath) {
            if ([string]$safe.content_mode -ne "VACANCY_ADAPTATION") {
                throw "E2E_CONTENT_MODE_INVALID"
            }
            if ([string]$safe.payload_sha256 -ne $ExpectedPayloadSha256) {
                throw "E2E_PAYLOAD_SHA256_MISMATCH"
            }
        }
        else {
            if ([string]$safe.content_mode -ne "CANARY") {
                throw "E2E_CONTENT_MODE_INVALID"
            }
            if ($null -ne $safe.payload_sha256) {
                throw "E2E_CANARY_PAYLOAD_SHA256_PRESENT"
            }
        }

        $surfaces = @($safe.writable_surfaces)
        if ($surfaces.Count -ne 3) { throw "E2E_WRITABLE_SURFACE_COUNT_INVALID" }
        foreach ($surface in @("position", "about", "keySkills")) {
            if ($surfaces -notcontains $surface) { throw ("E2E_WRITABLE_SURFACE_MISSING:" + $surface) }
        }
        $writeResults = @($safe.write_results)
        if ($writeResults.Count -ne 3) { throw "E2E_WRITE_RESULT_COUNT_INVALID" }
        foreach ($item in $writeResults) {
            if ([string]$item.state -ne "ISSUED") { throw ("E2E_WRITE_NOT_ISSUED:" + [string]$item.surface) }
        }
        if ($rawSafe -match 'https://hh\.ru/resume/') { throw "E2E_SAFE_RAW_RESUME_URL_LEAK" }
        if ($rawSafe -match '"(cookie|hhtoken|authenticated_html|raw_html|dpapi|session_material)"\s*:') {
            throw ("E2E_SAFE_SECRET_KEY_LEAK:" + $Matches[1])
        }

        $receipt.safe_report_sha256 = (Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.private_report_sha256 = (Get-FileHash -LiteralPath $PrivateReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.content_mode = [string]$safe.content_mode
        $receipt.payload_sha256 = $safe.payload_sha256
        $receipt.hh_get_count = [int]$safe.hh_get_count
        $receipt.hh_mutation_count = [int]$safe.hh_mutation_count
        $receipt.pipeline_write_count = [int]$safe.pipeline_write_count
        $receipt.application_write_count = [int]$safe.application_write_count
        $receipt.master_resume_write_count = [int]$safe.master_resume_write_count
        $receipt.readback_position = [bool]$safe.readback.position
        $receipt.readback_about = [bool]$safe.readback.about
        $receipt.readback_key_skills = [bool]$safe.readback.keySkills
        $receipt.state = "PASS"
        $receipt.steps += [ordered]@{ name = "live_write_and_readback"; passed = $true; detail = "3 writes / 3 readbacks verified" }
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
