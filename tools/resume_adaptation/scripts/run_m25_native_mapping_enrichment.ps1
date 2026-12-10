[CmdletBinding()]
param(
    [string]$TargetHead
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$CanonicalRuntime = Join-Path $PackageRoot ".runtime"
$InnerRunnerName = "verify_m25_current_native_mapping_enrichment.ps1"
$M24ReportName = "m24_current_native_mapping_evidence_report.json"
$SafeReportName = "m25_current_native_mapping_enrichment_safe_report.json"
$PrivatePacketName = "m25_current_native_mapping_enrichment.local.json"
$ReceiptName = "m25_current_native_mapping_enrichment_exact_head_receipt.json"
$ExpectedM24ReportSha256 = "e8026677866c4dac9047926a9ffdd839ce8cc1b5617554cbab6ad99369fbc7e4"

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
        if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        if ((Get-FileSha256Lower -Path $candidate) -eq $ExpectedSha256) { return $candidate }
    }
    throw ("M25_ACCEPTED_ARTIFACT_NOT_FOUND:" + $FileName)
}

$TempRoot = $null
$ExitCode = 2

try {
    if ([string]::IsNullOrWhiteSpace($TargetHead)) {
        $TargetHead = Invoke-GitText -WorkingDirectory $RepoRoot -Arguments @("rev-parse", "HEAD")
    }
    if ($TargetHead -notmatch "^[0-9a-f]{40}$") { throw "M25_BOOTSTRAP_TARGET_HEAD_INVALID" }

    $roots = @(Get-CandidateRoots)
    $SourceM24 = Find-RuntimeArtifact -FileName $M24ReportName -ExpectedSha256 $ExpectedM24ReportSha256 -Roots $roots

    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
    $TempRoot = Join-Path $env:LOCALAPPDATA ("JobSearchOS\m25-mapping-" + $TargetHead.Substring(0, 12) + "-" + $stamp)

    & git -C $RepoRoot worktree add --detach $TempRoot $TargetHead
    if ($LASTEXITCODE -ne 0) { throw ("M25_TEMP_WORKTREE_CREATE_FAILED: exit=" + $LASTEXITCODE) }

    $TempHead = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("rev-parse", "HEAD")
    if ($TempHead -ne $TargetHead) { throw ("M25_TEMP_HEAD_MISMATCH: expected=" + $TargetHead + " actual=" + $TempHead) }

    $TempPackage = Join-Path $TempRoot "tools\resume_adaptation"
    $TempRuntime = Join-Path $TempPackage ".runtime"
    New-Item -ItemType Directory -Force -Path $TempRuntime | Out-Null
    $TempM24 = Join-Path $TempRuntime $M24ReportName
    Copy-Item -LiteralPath $SourceM24 -Destination $TempM24 -Force
    if ((Get-FileSha256Lower -Path $TempM24) -ne $ExpectedM24ReportSha256) { throw "M25_COPIED_M24_HASH_MISMATCH" }

    $TempStatus = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
    if (-not [string]::IsNullOrWhiteSpace($TempStatus)) { throw ("M25_TEMP_WORKTREE_NOT_CLEAN:`n" + $TempStatus) }

    $TempRunner = Join-Path $TempPackage ("scripts\" + $InnerRunnerName)
    if (-not (Test-Path -LiteralPath $TempRunner -PathType Leaf)) { throw "M25_INNER_RUNNER_MISSING" }

    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $TempRunner
    $InnerExit = $LASTEXITCODE
    $TempReceipt = Join-Path $TempRuntime $ReceiptName
    $TempSafe = Join-Path $TempRuntime $SafeReportName
    $TempPrivate = Join-Path $TempRuntime $PrivatePacketName

    if ($InnerExit -ne 0) {
        if (Test-Path -LiteralPath $TempReceipt -PathType Leaf) {
            Get-Content -LiteralPath $TempReceipt -Raw -Encoding UTF8 | Write-Host
        }
        throw ("M25_ACCEPTANCE_STOPPED_SAFE: exit=" + $InnerExit)
    }
    foreach ($path in @($TempReceipt, $TempSafe, $TempPrivate)) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw ("M25_OUTPUT_MISSING_AFTER_PASS:" + $path) }
    }

    New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
    Copy-Item -LiteralPath $TempReceipt -Destination (Join-Path $CanonicalRuntime $ReceiptName) -Force
    Copy-Item -LiteralPath $TempSafe -Destination (Join-Path $CanonicalRuntime $SafeReportName) -Force
    Copy-Item -LiteralPath $TempPrivate -Destination (Join-Path $CanonicalRuntime $PrivatePacketName) -Force

    $receipt = Get-Content -LiteralPath $TempReceipt -Raw -Encoding UTF8 | ConvertFrom-Json
    $result = [ordered]@{
        schema_version = 1
        state = "PASS"
        head_sha = $TargetHead
        source_m24_report_sha256 = [string]$receipt.source_m24_report_sha256
        safe_report_sha256 = [string]$receipt.safe_report_sha256
        private_packet_sha256 = [string]$receipt.private_packet_sha256
        discovered_resume_count = [int]$receipt.discovered_resume_count
        sampled_resume_count = [int]$receipt.sampled_resume_count
        authenticated_get_count = [int]$receipt.authenticated_get_count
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
    if ($null -ne $TempRoot -and -not [string]::IsNullOrWhiteSpace([string]$TempRoot) -and (Test-Path -LiteralPath $TempRoot -PathType Container)) {
        & git -C $RepoRoot worktree remove --force $TempRoot | Out-Null
    }
    & git -C $RepoRoot worktree prune | Out-Null
}

exit $ExitCode
