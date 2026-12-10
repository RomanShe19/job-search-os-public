[CmdletBinding()]
param(
    [string]$TargetHead
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$CanonicalRuntime = Join-Path $PackageRoot ".runtime"
$InnerRunnerName = "verify_m23_browser_native_observation.ps1"
$M22ReportName = "m22_current_native_serialization_foundation_report.json"
$SafeReportName = "m23_browser_native_resume_observation_safe_report.json"
$PrivatePacketName = "m23_browser_native_resume_observation.local.json"
$ReceiptName = "m23_browser_native_resume_observation_exact_head_receipt.json"
$ExpectedM22ReportSha256 = "938bdfbae748b824eb23667f3c2e7eb896c9135fc3608eeb433c921b1ac83cd7"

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
    $worktreeOutput = @($worktreeText -split "`n")
    foreach ($line in $worktreeOutput) {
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

    Get-ChildItem -LiteralPath $RepoRoot -Directory -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "*worktree*" } |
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
        if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            continue
        }
        if ((Get-FileSha256Lower -Path $candidate) -eq $ExpectedSha256) {
            return $candidate
        }
    }
    throw ("M23_ACCEPTED_ARTIFACT_NOT_FOUND:" + $FileName)
}

$TempRoot = $null
$ExitCode = 2

try {
    if ([string]::IsNullOrWhiteSpace($TargetHead)) {
        $TargetHead = Invoke-GitText -WorkingDirectory $RepoRoot -Arguments @("rev-parse", "HEAD")
    }
    if ($TargetHead -notmatch "^[0-9a-f]{40}$") {
        throw "M23_BOOTSTRAP_TARGET_HEAD_INVALID"
    }

    $roots = @(Get-CandidateRoots)
    $SourceM22 = Find-RuntimeArtifact -FileName $M22ReportName -ExpectedSha256 $ExpectedM22ReportSha256 -Roots $roots

    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
    $TempRoot = Join-Path $env:LOCALAPPDATA ("JobSearchOS\m23-observation-" + $TargetHead.Substring(0, 12) + "-" + $stamp)

    & git -C $RepoRoot worktree add --detach $TempRoot $TargetHead
    if ($LASTEXITCODE -ne 0) {
        throw ("M23_TEMP_WORKTREE_CREATE_FAILED: exit=" + $LASTEXITCODE)
    }

    $TempHead = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("rev-parse", "HEAD")
    if ($TempHead -ne $TargetHead) {
        throw ("M23_TEMP_HEAD_MISMATCH: expected=" + $TargetHead + " actual=" + $TempHead)
    }

    $TempPackage = Join-Path $TempRoot "tools\resume_adaptation"
    $TempRuntime = Join-Path $TempPackage ".runtime"
    New-Item -ItemType Directory -Force -Path $TempRuntime | Out-Null
    Copy-Item -LiteralPath $SourceM22 -Destination (Join-Path $TempRuntime $M22ReportName) -Force
    if ((Get-FileSha256Lower -Path (Join-Path $TempRuntime $M22ReportName)) -ne $ExpectedM22ReportSha256) {
        throw "M23_COPIED_M22_HASH_MISMATCH"
    }

    $TempStatus = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
    if (-not [string]::IsNullOrWhiteSpace($TempStatus)) {
        throw ("M23_TEMP_WORKTREE_NOT_CLEAN:`n" + $TempStatus)
    }

    $TempRunner = Join-Path $TempPackage ("scripts\" + $InnerRunnerName)
    if (-not (Test-Path -LiteralPath $TempRunner -PathType Leaf)) {
        throw "M23_INNER_RUNNER_MISSING"
    }

    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $TempRunner
    $InnerExit = $LASTEXITCODE

    $TempReceipt = Join-Path $TempRuntime $ReceiptName
    $TempSafe = Join-Path $TempRuntime $SafeReportName
    $TempPrivate = Join-Path $TempRuntime $PrivatePacketName

    New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
    foreach ($artifact in @($TempReceipt, $TempSafe)) {
        if (Test-Path -LiteralPath $artifact -PathType Leaf) {
            Copy-Item -LiteralPath $artifact -Destination (Join-Path $CanonicalRuntime (Split-Path -Leaf $artifact)) -Force
        }
    }

    if ($InnerExit -ne 0) {
        if (Test-Path -LiteralPath $TempReceipt -PathType Leaf) {
            Get-Content -LiteralPath $TempReceipt -Raw -Encoding UTF8 | Write-Host
        }
        if (Test-Path -LiteralPath $TempSafe -PathType Leaf) {
            Get-Content -LiteralPath $TempSafe -Raw -Encoding UTF8 | Write-Host
        }
        throw ("M23_ACCEPTANCE_STOPPED_SAFE: exit=" + $InnerExit)
    }

    foreach ($path in @($TempReceipt, $TempSafe, $TempPrivate)) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw ("M23_OUTPUT_MISSING_AFTER_PASS:" + $path)
        }
    }
    Copy-Item -LiteralPath $TempPrivate -Destination (Join-Path $CanonicalRuntime $PrivatePacketName) -Force

    $receipt = Get-Content -LiteralPath $TempReceipt -Raw -Encoding UTF8 | ConvertFrom-Json
    $result = [ordered]@{
        schema_version = 1
        state = "PASS"
        head_sha = $TargetHead
        authorization_ref = [string]$receipt.authorization_ref
        source_m22_report_sha256 = [string]$receipt.source_m22_report_sha256
        safe_report_sha256 = [string]$receipt.safe_report_sha256
        private_packet_sha256 = [string]$receipt.private_packet_sha256
        discovered_resume_count = [int]$receipt.discovered_resume_count
        sampled_resume_count = [int]$receipt.sampled_resume_count
        authenticated_get_count = [int]$receipt.authenticated_get_count
        stable_structure_count = [int]$receipt.stable_structure_count
        hh_request_methods = @($receipt.hh_request_methods)
        hh_page_navigation_count = [int]$receipt.hh_page_navigation_count
        local_loopback_control_methods = @($receipt.local_loopback_control_methods)
        local_loopback_result_methods = @($receipt.local_loopback_result_methods)
        local_loopback_wake_navigation_count = [int]$receipt.local_loopback_wake_navigation_count
        extension_wake_navigation_count = [int]$receipt.extension_wake_navigation_count
        extension_ready_handshake_count = [int]$receipt.extension_ready_handshake_count
        extension_reload_navigation_count = [int]$receipt.extension_reload_navigation_count
        extension_worker_ready_handshake_count = [int]$receipt.extension_worker_ready_handshake_count
        raw_html_persisted_count = [int]$receipt.raw_html_persisted_count
        raw_resume_id_persisted_count = [int]$receipt.raw_resume_id_persisted_count
        native_content_identity_ready_count = [int]$receipt.native_content_identity_ready_count
        expected_content_hash_ready_count = [int]$receipt.expected_content_hash_ready_count
        ready_for_explicit_authorization_count = [int]$receipt.ready_for_explicit_authorization_count
        external_write_count = [int]$receipt.external_write_count
        pipeline_write_count = [int]$receipt.pipeline_write_count
        hh_mutation_count = [int]$receipt.hh_mutation_count
        materialization_authority = [bool]$receipt.materialization_authority
        mutation_authority = [bool]$receipt.mutation_authority
    }
    Write-Host ($result | ConvertTo-Json -Compress -Depth 6)
    $ExitCode = 0
}
catch {
    [Console]::Error.WriteLine([string]$_.Exception.Message)
    $ExitCode = 2
}
finally {
    if ($null -ne $TempRoot -and -not [string]::IsNullOrWhiteSpace([string]$TempRoot) -and (Test-Path -LiteralPath $TempRoot -PathType Container)) {
        & git -C $RepoRoot worktree remove --force $TempRoot | Out-Null
    }
    & git -C $RepoRoot worktree prune | Out-Null
}

exit $ExitCode
