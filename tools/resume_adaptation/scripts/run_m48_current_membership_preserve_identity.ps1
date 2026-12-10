[CmdletBinding()]
param([string]$TargetHead)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$CanonicalRuntime = Join-Path $PackageRoot ".runtime"
$InnerRunnerName = "verify_m48_current_membership_preserve_identity.ps1"
$DispatcherPath = Join-Path $PSScriptRoot "m48_atomic_dispatch_launcher.py"
$ExpectedRuntimeMode = "INSTALLED_ATTESTED_REUSE"

$M47SafeName = "m47_scoped_editor_source_correlation_safe_report.json"
$M47PrivateName = "m47_scoped_editor_source_correlation.local.json"
$SafeName = "m48_current_membership_preserve_identity_safe_report.json"
$PrivateName = "m48_current_membership_preserve_identity.local.json"
$ReceiptName = "m48_current_membership_preserve_identity_exact_head_receipt.json"

$ExpectedM47SafeSha256 = "19c882f78611ece8cfef9910e2ab283e9e066ccf20622a9b6eb9f5dfe52388a2"
$ExpectedM47PrivateSha256 = "381315458bf3d43ef6916b653cd751470cad57337a1836025583556cbb6ac763"

function Invoke-GitText {
    param(
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )
    $output = @(& git -C $WorkingDirectory @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw ("GIT_COMMAND_FAILED: git -C " + $WorkingDirectory + " " + ($Arguments -join " "))
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function Get-FileSha256Lower {
    param([Parameter(Mandatory = $true)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-CandidateRoots {
    $roots = New-Object System.Collections.Generic.List[string]
    $roots.Add([IO.Path]::GetFullPath($RepoRoot))

    $worktreeText = Invoke-GitText -WorkingDirectory $RepoRoot -Arguments @("worktree", "list", "--porcelain")
    foreach ($line in @($worktreeText -split "`n")) {
        if ($line -like "worktree *") {
            $root = $line.Substring(9).Trim()
            if (-not [string]::IsNullOrWhiteSpace($root) -and (Test-Path -LiteralPath $root -PathType Container)) {
                $roots.Add([IO.Path]::GetFullPath($root))
            }
        }
    }

    $parent = Split-Path -Parent $RepoRoot
    Get-ChildItem -LiteralPath $parent -Directory -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "job-search-os*" } |
        ForEach-Object { $roots.Add([IO.Path]::GetFullPath($_.FullName)) }

    return @($roots | Sort-Object -Unique)
}

function Find-RuntimeArtifact {
    param(
        [Parameter(Mandatory = $true)][string]$FileName,
        [Parameter(Mandatory = $true)][string]$ExpectedSha256,
        [Parameter(Mandatory = $true)][string[]]$Roots
    )
    foreach ($root in $Roots) {
        $runtime = Join-Path (Join-Path $root "tools\resume_adaptation") ".runtime"
        $candidate = Join-Path $runtime $FileName
        if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        if ((Get-FileSha256Lower -Path $candidate) -eq $ExpectedSha256) { return $candidate }
    }
    throw ("M48_ACCEPTED_ARTIFACT_NOT_FOUND:" + $FileName)
}

function Enable-M48PythonDispatch {
    if ([string]::IsNullOrWhiteSpace($env:JOB_SEARCH_OS_M48_EXTENSION_RUNTIME_MODE)) {
        return $null
    }
    if ($env:JOB_SEARCH_OS_M48_EXTENSION_RUNTIME_MODE -ne $ExpectedRuntimeMode) {
        throw "M48_EXTENSION_RUNTIME_MODE_INVALID"
    }
    if (-not (Test-Path -LiteralPath $DispatcherPath -PathType Leaf)) {
        throw "M48_PYTHON_DISPATCHER_MISSING"
    }
    if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        throw "M48_LOCALAPPDATA_MISSING"
    }

    $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
    $realPython = $pythonCommand.Source
    $shimRoot = Join-Path $env:LOCALAPPDATA ("JobSearchOS\m48-python-dispatch-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $shimRoot | Out-Null
    $shimCmd = Join-Path $shimRoot "python.cmd"
    $cmdText = @"
@echo off
"%JOB_SEARCH_OS_M48_REAL_PYTHON%" "%JOB_SEARCH_OS_M48_DISPATCHER%" %*
exit /b %ERRORLEVEL%
"@
    [IO.File]::WriteAllText($shimCmd, $cmdText, [Text.Encoding]::ASCII)

    $env:JOB_SEARCH_OS_M48_REAL_PYTHON = $realPython
    $env:JOB_SEARCH_OS_M48_DISPATCHER = $DispatcherPath
    $env:PATH = $shimRoot + [IO.Path]::PathSeparator + $env:PATH
    Write-Host "M48_EXTENSION_SOURCE_MODE=INSTALLED_ATTESTED_REUSE"
    return $shimRoot
}

$TempRoot = $null
$ShimRoot = $null
$SavedPath = $env:PATH
$SavedRealPython = $env:JOB_SEARCH_OS_M48_REAL_PYTHON
$SavedDispatcher = $env:JOB_SEARCH_OS_M48_DISPATCHER
try {
    if ([string]::IsNullOrWhiteSpace($TargetHead)) {
        $TargetHead = Invoke-GitText -WorkingDirectory $RepoRoot -Arguments @("rev-parse", "HEAD")
    }
    if ($TargetHead -notmatch "^[0-9a-f]{40}$") { throw "M48_TARGET_HEAD_INVALID" }

    $roots = @(Get-CandidateRoots)
    $M47Safe = Find-RuntimeArtifact -FileName $M47SafeName -ExpectedSha256 $ExpectedM47SafeSha256 -Roots $roots
    $M47Private = Find-RuntimeArtifact -FileName $M47PrivateName -ExpectedSha256 $ExpectedM47PrivateSha256 -Roots $roots

    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
    $TempRoot = Join-Path $env:LOCALAPPDATA ("JobSearchOS\m48-membership-" + $TargetHead.Substring(0, 12) + "-" + $stamp)
    & git -C $RepoRoot worktree add --detach $TempRoot $TargetHead
    if ($LASTEXITCODE -ne 0) { throw ("M48_WORKTREE_CREATE_FAILED:" + $LASTEXITCODE) }

    $actualHead = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("rev-parse", "HEAD")
    if ($actualHead -ne $TargetHead) { throw "M48_TEMP_HEAD_MISMATCH" }

    $TempPackage = Join-Path $TempRoot "tools\resume_adaptation"
    $TempRuntime = Join-Path $TempPackage ".runtime"
    New-Item -ItemType Directory -Force -Path $TempRuntime | Out-Null
    Copy-Item -LiteralPath $M47Safe -Destination (Join-Path $TempRuntime $M47SafeName) -Force
    Copy-Item -LiteralPath $M47Private -Destination (Join-Path $TempRuntime $M47PrivateName) -Force

    if ((Get-FileSha256Lower -Path (Join-Path $TempRuntime $M47SafeName)) -ne $ExpectedM47SafeSha256) {
        throw "M48_COPIED_M47_SAFE_HASH_MISMATCH"
    }
    if ((Get-FileSha256Lower -Path (Join-Path $TempRuntime $M47PrivateName)) -ne $ExpectedM47PrivateSha256) {
        throw "M48_COPIED_M47_PRIVATE_HASH_MISMATCH"
    }

    $tempStatus = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
    if (-not [string]::IsNullOrWhiteSpace($tempStatus)) { throw "M48_TEMP_WORKTREE_NOT_CLEAN" }

    $Runner = Join-Path $TempPackage ("scripts\" + $InnerRunnerName)
    if (-not (Test-Path -LiteralPath $Runner -PathType Leaf)) { throw "M48_INNER_RUNNER_MISSING" }

    $ShimRoot = Enable-M48PythonDispatch
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Runner
    $InnerExit = $LASTEXITCODE
    if ($InnerExit -ne 0) {
        $receiptCandidate = Join-Path $TempRuntime $ReceiptName
        if (Test-Path -LiteralPath $receiptCandidate -PathType Leaf) {
            Get-Content -LiteralPath $receiptCandidate -Raw -Encoding UTF8 | Write-Host
        }
        throw ("M48_ACCEPTANCE_STOPPED_SAFE:" + $InnerExit)
    }

    foreach ($name in @($SafeName, $PrivateName, $ReceiptName)) {
        $source = Join-Path $TempRuntime $name
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw ("M48_OUTPUT_MISSING:" + $name) }
        New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
        Copy-Item -LiteralPath $source -Destination (Join-Path $CanonicalRuntime $name) -Force
    }

    $receipt = Get-Content -LiteralPath (Join-Path $CanonicalRuntime $ReceiptName) -Raw -Encoding UTF8 | ConvertFrom-Json
    $result = [ordered]@{
        schema_version = 1
        state = "PASS"
        head_sha = $TargetHead
        safe_report_sha256 = [string]$receipt.safe_report_sha256
        private_packet_sha256 = [string]$receipt.private_packet_sha256
        authenticated_get_count = [int]$receipt.authenticated_get_count
        native_content_identity_ready_count = [int]$receipt.native_content_identity_ready_count
        experience_membership_ready = [bool]$receipt.experience_membership_ready
        primary_education_membership_ready = [bool]$receipt.primary_education_membership_ready
        certificate_identity_ready = [bool]$receipt.certificate_identity_ready
        auxiliary_preserve_identity_ready = [bool]$receipt.auxiliary_preserve_identity_ready
        remaining_stage2_blockers = @($receipt.remaining_stage2_blockers)
        external_write_count = [int]$receipt.external_write_count
        pipeline_write_count = [int]$receipt.pipeline_write_count
        hh_mutation_count = [int]$receipt.hh_mutation_count
        materialization_authority = [bool]$receipt.materialization_authority
        mutation_authority = [bool]$receipt.mutation_authority
    }
    Write-Host ($result | ConvertTo-Json -Compress -Depth 10)
}
finally {
    $env:PATH = $SavedPath
    if ($null -eq $SavedRealPython) {
        Remove-Item Env:JOB_SEARCH_OS_M48_REAL_PYTHON -ErrorAction SilentlyContinue
    }
    else {
        $env:JOB_SEARCH_OS_M48_REAL_PYTHON = $SavedRealPython
    }
    if ($null -eq $SavedDispatcher) {
        Remove-Item Env:JOB_SEARCH_OS_M48_DISPATCHER -ErrorAction SilentlyContinue
    }
    else {
        $env:JOB_SEARCH_OS_M48_DISPATCHER = $SavedDispatcher
    }
    if ($null -ne $ShimRoot -and (Test-Path -LiteralPath $ShimRoot -PathType Container)) {
        Remove-Item -LiteralPath $ShimRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
    if ($null -ne $TempRoot -and (Test-Path -LiteralPath $TempRoot -PathType Container)) {
        & git -C $RepoRoot worktree remove --force $TempRoot | Out-Null
    }
    & git -C $RepoRoot worktree prune | Out-Null
}
