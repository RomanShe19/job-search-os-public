[CmdletBinding()]
param(
    [string]$TargetHead,
    [string]$P1InputPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$CanonicalRuntime = Join-Path $PackageRoot ".runtime"
$InnerRunnerName = "verify_m21_post_m20_readiness.ps1"
$M18ReportName = "m18_post_m17_current_readiness_report.json"
$M17PrivateName = "m17_current_hh_reconciliation.local.json"
$M19SafeName = "m19_current_coverage_review_safe_report.json"
$M21ReportName = "m21_post_m20_current_readiness_report.json"
$M21ReceiptName = "m21_post_m20_current_readiness_exact_head_receipt.json"
$ExpectedM18ReportSha256 = "38ce6796fb006b9843109212bfa07b409a1bebdf9d5d694e3b96b392a16c13d7"
$ExpectedM17PrivateSha256 = "85d22c8f761587325e1cf50a953a97a91f87ea84495416491d9fa50a65ea79ba"
$ExpectedM19SafeSha256 = "ea500a5d5a4340138b378ad6e99940d85227a3e3525c41c5f892b64665290944"

if ([string]::IsNullOrWhiteSpace($P1InputPath)) {
    $P1InputPath = Join-Path $env:LOCALAPPDATA "JobSearchOS\resume-adaptation-eval\p1-input-2026-09-10.json"
}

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
    throw ("M21_ACCEPTED_ARTIFACT_NOT_FOUND:" + $FileName)
}

$TempRoot = $null
$ExitCode = 2

try {
    if ([string]::IsNullOrWhiteSpace($TargetHead)) {
        $TargetHead = Invoke-GitText -WorkingDirectory $RepoRoot -Arguments @("rev-parse", "HEAD")
    }
    if ($TargetHead -notmatch "^[0-9a-f]{40}$") {
        throw "M21_BOOTSTRAP_TARGET_HEAD_INVALID"
    }
    if (-not (Test-Path -LiteralPath $P1InputPath -PathType Leaf)) {
        throw ("M21_P1_INPUT_MISSING:" + $P1InputPath)
    }

    $roots = @(Get-CandidateRoots)
    $SourceM18 = Find-RuntimeArtifact -FileName $M18ReportName -ExpectedSha256 $ExpectedM18ReportSha256 -Roots $roots
    $SourceM17Private = Find-RuntimeArtifact -FileName $M17PrivateName -ExpectedSha256 $ExpectedM17PrivateSha256 -Roots $roots
    $SourceM19Safe = Find-RuntimeArtifact -FileName $M19SafeName -ExpectedSha256 $ExpectedM19SafeSha256 -Roots $roots

    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
    $TempRoot = Join-Path $env:LOCALAPPDATA ("JobSearchOS\m21-acceptance-" + $TargetHead.Substring(0, 12) + "-" + $stamp)

    & git -C $RepoRoot worktree add --detach $TempRoot $TargetHead
    if ($LASTEXITCODE -ne 0) {
        throw ("M21_TEMP_WORKTREE_CREATE_FAILED: exit=" + $LASTEXITCODE)
    }

    $TempHead = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("rev-parse", "HEAD")
    if ($TempHead -ne $TargetHead) {
        throw ("M21_TEMP_HEAD_MISMATCH: expected=" + $TargetHead + " actual=" + $TempHead)
    }

    $TempPackage = Join-Path $TempRoot "tools\resume_adaptation"
    $TempRuntime = Join-Path $TempPackage ".runtime"
    New-Item -ItemType Directory -Force -Path $TempRuntime | Out-Null

    Copy-Item -LiteralPath $SourceM18 -Destination (Join-Path $TempRuntime $M18ReportName) -Force
    Copy-Item -LiteralPath $SourceM17Private -Destination (Join-Path $TempRuntime $M17PrivateName) -Force
    Copy-Item -LiteralPath $SourceM19Safe -Destination (Join-Path $TempRuntime $M19SafeName) -Force

    if ((Get-FileSha256Lower -Path (Join-Path $TempRuntime $M18ReportName)) -ne $ExpectedM18ReportSha256) {
        throw "M21_COPIED_M18_HASH_MISMATCH"
    }
    if ((Get-FileSha256Lower -Path (Join-Path $TempRuntime $M17PrivateName)) -ne $ExpectedM17PrivateSha256) {
        throw "M21_COPIED_M17_PRIVATE_HASH_MISMATCH"
    }
    if ((Get-FileSha256Lower -Path (Join-Path $TempRuntime $M19SafeName)) -ne $ExpectedM19SafeSha256) {
        throw "M21_COPIED_M19_SAFE_HASH_MISMATCH"
    }

    $TempStatus = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
    if (-not [string]::IsNullOrWhiteSpace($TempStatus)) {
        throw ("M21_TEMP_WORKTREE_NOT_CLEAN:`n" + $TempStatus)
    }

    $TempRunner = Join-Path $TempPackage ("scripts\" + $InnerRunnerName)
    if (-not (Test-Path -LiteralPath $TempRunner -PathType Leaf)) {
        throw "M21_INNER_RUNNER_MISSING"
    }

    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $TempRunner -P1InputPath $P1InputPath
    $InnerExit = $LASTEXITCODE

    $TempReceipt = Join-Path $TempRuntime $M21ReceiptName
    $TempReport = Join-Path $TempRuntime $M21ReportName

    if ($InnerExit -ne 0) {
        if (Test-Path -LiteralPath $TempReceipt -PathType Leaf) {
            Get-Content -LiteralPath $TempReceipt -Raw -Encoding UTF8 | Write-Host
        }
        throw ("M21_ACCEPTANCE_STOPPED_SAFE: exit=" + $InnerExit)
    }
    foreach ($path in @($TempReceipt, $TempReport)) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw ("M21_OUTPUT_MISSING_AFTER_PASS:" + $path)
        }
    }

    New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
    Copy-Item -LiteralPath $TempReceipt -Destination (Join-Path $CanonicalRuntime $M21ReceiptName) -Force
    Copy-Item -LiteralPath $TempReport -Destination (Join-Path $CanonicalRuntime $M21ReportName) -Force

    $receipt = Get-Content -LiteralPath $TempReceipt -Raw -Encoding UTF8 | ConvertFrom-Json
    $result = [ordered]@{
        schema_version = 1
        state = "PASS"
        head_sha = $TargetHead
        report_sha256 = [string]$receipt.report_sha256
        candidate_count = [int]$receipt.candidate_count
        current_planning_ready_count = [int]$receipt.current_planning_ready_count
        current_not_plannable_count = [int]$receipt.current_not_plannable_count
        current_coverage_review_required_count = [int]$receipt.current_coverage_review_required_count
        current_source_projection_ready_count = [int]$receipt.current_source_projection_ready_count
        recomputed_after_m20_approval_count = [int]$receipt.recomputed_after_m20_approval_count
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
