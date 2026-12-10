[CmdletBinding()]
param([string]$TargetHead, [string]$P1InputPath)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$CanonicalRuntime = Join-Path $PackageRoot ".runtime"
$ExpectedM46SafeSha256 = "c3e37b20afd8a6f95725a6b6568562bf7f96497022abbec55c571910b93ae1b9"
$ExpectedM46PrivateSha256 = "0c1aba2cb9566096e06c0323c9503263ada39730af250e83d161ebb0e8732ee1"
$ExpectedP1Sha256 = "8b41400863fd4b798783efa880df630a9bfb0e320a7f25ff143b45c910d3a722"
$M46SafeName = "m46_current_editor_native_identity_safe_report.json"
$M46PrivateName = "m46_current_editor_native_identity.local.json"
$SafeName = "m47_scoped_editor_source_correlation_safe_report.json"
$PrivateName = "m47_scoped_editor_source_correlation.local.json"
$ReceiptName = "m47_scoped_editor_source_correlation_exact_head_receipt.json"

if ([string]::IsNullOrWhiteSpace($P1InputPath)) {
    $P1InputPath = Join-Path $env:LOCALAPPDATA "JobSearchOS\resume-adaptation-eval\p1-input-2026-09-10.json"
}

function Git-Text {
    param([string[]]$Arguments)
    $output = @(& git -C $RepoRoot @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) { throw ("M47_GIT_FAILED:" + ($Arguments -join " ")) }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function File-Sha256 {
    param([string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$TempRoot = $null
try {
    if ([string]::IsNullOrWhiteSpace($TargetHead)) { $TargetHead = Git-Text -Arguments @("rev-parse", "HEAD") }
    if ($TargetHead -notmatch "^[0-9a-f]{40}$") { throw "M47_TARGET_HEAD_INVALID" }

    $M46Safe = Join-Path $CanonicalRuntime $M46SafeName
    $M46Private = Join-Path $CanonicalRuntime $M46PrivateName
    foreach ($pair in @(
        @($M46Safe, $ExpectedM46SafeSha256),
        @($M46Private, $ExpectedM46PrivateSha256),
        @($P1InputPath, $ExpectedP1Sha256)
    )) {
        if (-not (Test-Path -LiteralPath $pair[0] -PathType Leaf)) { throw ("M47_INPUT_MISSING:" + $pair[0]) }
        if ((File-Sha256 -Path $pair[0]) -ne $pair[1]) { throw ("M47_INPUT_HASH_MISMATCH:" + $pair[0]) }
    }

    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
    $TempRoot = Join-Path $env:LOCALAPPDATA ("JobSearchOS\m47-scoped-" + $TargetHead.Substring(0, 12) + "-" + $stamp)
    & git -C $RepoRoot worktree add --detach $TempRoot $TargetHead
    if ($LASTEXITCODE -ne 0) { throw ("M47_WORKTREE_CREATE_FAILED:" + $LASTEXITCODE) }

    $actualHead = (& git -C $TempRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $actualHead -ne $TargetHead) { throw "M47_TEMP_HEAD_MISMATCH" }
    $tempStatus = (& git -C $TempRoot status --porcelain=v1 --untracked-files=all) -join "`n"
    if ($LASTEXITCODE -ne 0 -or -not [string]::IsNullOrWhiteSpace($tempStatus)) { throw "M47_TEMP_WORKTREE_NOT_CLEAN" }

    $TempPackage = Join-Path $TempRoot "tools\resume_adaptation"
    $TempRuntime = Join-Path $TempPackage ".runtime"
    New-Item -ItemType Directory -Force -Path $TempRuntime | Out-Null
    Copy-Item -LiteralPath $M46Safe -Destination (Join-Path $TempRuntime $M46SafeName) -Force
    Copy-Item -LiteralPath $M46Private -Destination (Join-Path $TempRuntime $M46PrivateName) -Force

    $Runner = Join-Path $TempPackage "scripts\verify_m47_scoped_editor_source_correlation.ps1"
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Runner -P1InputPath $P1InputPath
    $InnerExit = $LASTEXITCODE
    if ($InnerExit -ne 0) {
        $receiptCandidate = Join-Path $TempRuntime $ReceiptName
        if (Test-Path -LiteralPath $receiptCandidate -PathType Leaf) { Get-Content -LiteralPath $receiptCandidate -Raw -Encoding UTF8 | Write-Host }
        throw ("M47_ACCEPTANCE_STOPPED_SAFE:" + $InnerExit)
    }

    foreach ($name in @($SafeName, $PrivateName, $ReceiptName)) {
        $source = Join-Path $TempRuntime $name
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw ("M47_OUTPUT_MISSING:" + $name) }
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
        source_serialization_rule_candidate_ready_count = [int]$receipt.source_serialization_rule_candidate_ready_count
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
    if ($null -ne $TempRoot -and (Test-Path -LiteralPath $TempRoot -PathType Container)) {
        & git -C $RepoRoot worktree remove --force $TempRoot | Out-Null
    }
    & git -C $RepoRoot worktree prune | Out-Null
}
