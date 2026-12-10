[CmdletBinding()]
param(
    [string]$TargetHead
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$CanonicalRuntime = Join-Path $PackageRoot ".runtime"
$InnerRunnerName = "verify_m29_current_native_alias_identity.ps1"

$M25PrivateName = "m25_current_native_mapping_enrichment.local.json"
$M28SafeName = "m28_current_native_presentation_enrichment_safe_report.json"
$M28PrivateName = "m28_current_native_presentation_enrichment.local.json"
$ReportName = "m29_current_native_alias_identity_report.json"
$ReceiptName = "m29_current_native_alias_identity_exact_head_receipt.json"

$ExpectedM25PrivateSha256 = "d956422b5b6f76bd56e238274187fae289b5447cfe66b18402154910bfde66fd"
$ExpectedM28SafeSha256 = "5cdae84fba41640fc21b84b1ff25da5ad700ddbfc87609e38030959ccb0a9f92"
$ExpectedM28PrivateSha256 = "d5edcddde57aa3306130674829170b8213c5f58cc477ea02cded16eb2bcaec3b"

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

    $worktreeText = Invoke-GitText `
        -WorkingDirectory $RepoRoot `
        -Arguments @("worktree", "list", "--porcelain")
    $worktreeLines = @($worktreeText -split "`n")
    foreach ($line in $worktreeLines) {
        if ($line -like "worktree *") {
            $root = $line.Substring(9).Trim()
            if (
                -not [string]::IsNullOrWhiteSpace($root) -and
                (Test-Path -LiteralPath $root -PathType Container)
            ) {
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
        if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        if ((Get-FileSha256Lower -Path $candidate) -eq $ExpectedSha256) {
            return $candidate
        }
    }
    throw ("M29_ACCEPTED_ARTIFACT_NOT_FOUND:" + $FileName)
}

$TempRoot = $null
$ExitCode = 2

try {
    if ([string]::IsNullOrWhiteSpace($TargetHead)) {
        $TargetHead = Invoke-GitText `
            -WorkingDirectory $RepoRoot `
            -Arguments @("rev-parse", "HEAD")
    }
    if ($TargetHead -notmatch "^[0-9a-f]{40}$") {
        throw "M29_BOOTSTRAP_TARGET_HEAD_INVALID"
    }

    $roots = @(Get-CandidateRoots)
    $SourceM25Private = Find-RuntimeArtifact `
        -FileName $M25PrivateName `
        -ExpectedSha256 $ExpectedM25PrivateSha256 `
        -Roots $roots
    $SourceM28Safe = Find-RuntimeArtifact `
        -FileName $M28SafeName `
        -ExpectedSha256 $ExpectedM28SafeSha256 `
        -Roots $roots
    $SourceM28Private = Find-RuntimeArtifact `
        -FileName $M28PrivateName `
        -ExpectedSha256 $ExpectedM28PrivateSha256 `
        -Roots $roots

    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
    $TempRoot = Join-Path $env:LOCALAPPDATA (
        "JobSearchOS\m29-alias-" + $TargetHead.Substring(0, 12) + "-" + $stamp
    )

    & git -C $RepoRoot worktree add --detach $TempRoot $TargetHead
    if ($LASTEXITCODE -ne 0) {
        throw ("M29_TEMP_WORKTREE_CREATE_FAILED: exit=" + $LASTEXITCODE)
    }

    $TempHead = Invoke-GitText `
        -WorkingDirectory $TempRoot `
        -Arguments @("rev-parse", "HEAD")
    if ($TempHead -ne $TargetHead) {
        throw (
            "M29_TEMP_HEAD_MISMATCH: expected=" +
            $TargetHead +
            " actual=" +
            $TempHead
        )
    }

    $TempPackage = Join-Path $TempRoot "tools\resume_adaptation"
    $TempRuntime = Join-Path $TempPackage ".runtime"
    New-Item -ItemType Directory -Force -Path $TempRuntime | Out-Null

    $TempM25Private = Join-Path $TempRuntime $M25PrivateName
    $TempM28Safe = Join-Path $TempRuntime $M28SafeName
    $TempM28Private = Join-Path $TempRuntime $M28PrivateName
    Copy-Item -LiteralPath $SourceM25Private -Destination $TempM25Private -Force
    Copy-Item -LiteralPath $SourceM28Safe -Destination $TempM28Safe -Force
    Copy-Item -LiteralPath $SourceM28Private -Destination $TempM28Private -Force

    if ((Get-FileSha256Lower -Path $TempM25Private) -ne $ExpectedM25PrivateSha256) {
        throw "M29_COPIED_M25_PRIVATE_HASH_MISMATCH"
    }
    if ((Get-FileSha256Lower -Path $TempM28Safe) -ne $ExpectedM28SafeSha256) {
        throw "M29_COPIED_M28_SAFE_HASH_MISMATCH"
    }
    if ((Get-FileSha256Lower -Path $TempM28Private) -ne $ExpectedM28PrivateSha256) {
        throw "M29_COPIED_M28_PRIVATE_HASH_MISMATCH"
    }

    $TempStatus = Invoke-GitText `
        -WorkingDirectory $TempRoot `
        -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
    if (-not [string]::IsNullOrWhiteSpace($TempStatus)) {
        throw ("M29_TEMP_WORKTREE_NOT_CLEAN:`n" + $TempStatus)
    }

    $TempRunner = Join-Path $TempPackage ("scripts\" + $InnerRunnerName)
    if (-not (Test-Path -LiteralPath $TempRunner -PathType Leaf)) {
        throw "M29_INNER_RUNNER_MISSING"
    }

    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $TempRunner
    $InnerExit = $LASTEXITCODE
    $TempReceipt = Join-Path $TempRuntime $ReceiptName
    $TempReport = Join-Path $TempRuntime $ReportName

    if ($InnerExit -ne 0) {
        if (Test-Path -LiteralPath $TempReceipt -PathType Leaf) {
            Get-Content -LiteralPath $TempReceipt -Raw -Encoding UTF8 | Write-Host
        }
        throw ("M29_ACCEPTANCE_STOPPED_SAFE: exit=" + $InnerExit)
    }

    foreach ($path in @($TempReceipt, $TempReport)) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw ("M29_OUTPUT_MISSING_AFTER_PASS:" + $path)
        }
    }

    New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
    Copy-Item `
        -LiteralPath $TempReceipt `
        -Destination (Join-Path $CanonicalRuntime $ReceiptName) `
        -Force
    Copy-Item `
        -LiteralPath $TempReport `
        -Destination (Join-Path $CanonicalRuntime $ReportName) `
        -Force

    $receipt = Get-Content -LiteralPath $TempReceipt -Raw -Encoding UTF8 |
        ConvertFrom-Json
    $result = [ordered]@{
        schema_version = 1
        state = "PASS"
        head_sha = $TargetHead
        source_m25_private_packet_sha256 = [string]$receipt.source_m25_private_packet_sha256
        source_m28_safe_report_sha256 = [string]$receipt.source_m28_safe_report_sha256
        source_m28_private_packet_sha256 = [string]$receipt.source_m28_private_packet_sha256
        report_sha256 = [string]$receipt.report_sha256
        source_m28_authenticated_get_count = [int]$receipt.source_m28_authenticated_get_count
        m29_authenticated_get_count = [int]$receipt.m29_authenticated_get_count
        field_mapping_ready_count = [int]$receipt.field_mapping_ready_count
        presentation_mapping_ready_count = [int]$receipt.presentation_mapping_ready_count
        native_field_presentation_mapping_complete = [bool]$receipt.native_field_presentation_mapping_complete
        unresolved_sections = @($receipt.unresolved_sections)
        external_write_count = [int]$receipt.external_write_count
        pipeline_write_count = [int]$receipt.pipeline_write_count
        hh_mutation_count = [int]$receipt.hh_mutation_count
        materialization_authority = [bool]$receipt.materialization_authority
        mutation_authority = [bool]$receipt.mutation_authority
    }
    Write-Host ($result | ConvertTo-Json -Compress -Depth 8)
    $ExitCode = 0
}
catch {
    [Console]::Error.WriteLine([string]$_.Exception.Message)
    $ExitCode = 2
}
finally {
    if (
        $null -ne $TempRoot -and
        -not [string]::IsNullOrWhiteSpace([string]$TempRoot) -and
        (Test-Path -LiteralPath $TempRoot -PathType Container)
    ) {
        & git -C $RepoRoot worktree remove --force $TempRoot | Out-Null
    }
    & git -C $RepoRoot worktree prune | Out-Null
}

exit $ExitCode
