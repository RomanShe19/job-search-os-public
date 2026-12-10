[CmdletBinding()]
param(
    [string]$TargetHead,
    [string]$PayloadPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$CanonicalRuntime = Join-Path $PackageRoot ".runtime"
$InnerRunnerName = "verify_hh_e2e_mvp.ps1"
$SafeName = "hh_e2e_mvp_safe_report.json"
$PrivateName = "hh_e2e_mvp.local.json"
$ReceiptName = "hh_e2e_mvp_exact_head_receipt.json"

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

$PayloadRelativePath = $null
if (-not [string]::IsNullOrWhiteSpace($PayloadPath)) {
    if (-not (Test-Path -LiteralPath $PayloadPath -PathType Leaf)) { throw "E2E_PAYLOAD_MISSING" }
    $resolvedPayload = (Resolve-Path -LiteralPath $PayloadPath).Path
    $repoPrefix = $RepoRoot.TrimEnd("\") + "\"
    if (-not $resolvedPayload.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "E2E_PAYLOAD_OUTSIDE_REPO"
    }
    $PayloadRelativePath = $resolvedPayload.Substring($repoPrefix.Length)
}

$TempRoot = $null
try {
    if ([string]::IsNullOrWhiteSpace($TargetHead)) {
        $TargetHead = Invoke-GitText -WorkingDirectory $RepoRoot -Arguments @("rev-parse", "HEAD")
    }
    if ($TargetHead -notmatch "^[0-9a-f]{40}$") { throw "E2E_TARGET_HEAD_INVALID" }

    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
    $TempRoot = Join-Path $env:LOCALAPPDATA ("JobSearchOS\resume-e2e-" + $TargetHead.Substring(0, 12) + "-" + $stamp)
    & git -C $RepoRoot worktree add --detach $TempRoot $TargetHead
    if ($LASTEXITCODE -ne 0) { throw ("E2E_WORKTREE_CREATE_FAILED:" + $LASTEXITCODE) }

    $actualHead = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("rev-parse", "HEAD")
    if ($actualHead -ne $TargetHead) { throw "E2E_TEMP_HEAD_MISMATCH" }
    $tempStatus = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
    if (-not [string]::IsNullOrWhiteSpace($tempStatus)) { throw "E2E_TEMP_WORKTREE_NOT_CLEAN" }

    $TempPackage = Join-Path $TempRoot "tools\resume_adaptation"
    $TempRuntime = Join-Path $TempPackage ".runtime"
    New-Item -ItemType Directory -Force -Path $TempRuntime | Out-Null
    $Runner = Join-Path $TempPackage ("scripts\" + $InnerRunnerName)
    if (-not (Test-Path -LiteralPath $Runner -PathType Leaf)) { throw "E2E_INNER_RUNNER_MISSING" }

    $innerArguments = @(
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        $Runner
    )
    if ($null -ne $PayloadRelativePath) {
        $TempPayload = Join-Path $TempRoot $PayloadRelativePath
        if (-not (Test-Path -LiteralPath $TempPayload -PathType Leaf)) {
            throw "E2E_PAYLOAD_NOT_IN_TARGET_HEAD"
        }
        $innerArguments += @("-PayloadPath", $TempPayload)
    }

    & powershell.exe @innerArguments
    $innerExit = $LASTEXITCODE
    if ($innerExit -ne 0) {
        foreach ($name in @($SafeName, $PrivateName, $ReceiptName)) {
            $source = Join-Path $TempRuntime $name
            if (Test-Path -LiteralPath $source -PathType Leaf) {
                New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
                Copy-Item -LiteralPath $source -Destination (Join-Path $CanonicalRuntime $name) -Force
            }
        }
        $safeCandidate = Join-Path $TempRuntime $SafeName
        if (Test-Path -LiteralPath $safeCandidate -PathType Leaf) {
            Get-Content -LiteralPath $safeCandidate -Raw -Encoding UTF8 | Write-Host
        }
        throw ("E2E_LIVE_GATE_STOPPED_SAFE:" + $innerExit)
    }

    foreach ($name in @($SafeName, $PrivateName, $ReceiptName)) {
        $source = Join-Path $TempRuntime $name
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw ("E2E_OUTPUT_MISSING:" + $name) }
        New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
        Copy-Item -LiteralPath $source -Destination (Join-Path $CanonicalRuntime $name) -Force
    }

    $receipt = Get-Content -LiteralPath (Join-Path $CanonicalRuntime $ReceiptName) -Raw -Encoding UTF8 | ConvertFrom-Json
    if ([string]$receipt.state -ne "PASS") { throw "E2E_RECEIPT_NOT_PASS" }
    if ([string]$receipt.head_sha -ne $TargetHead) { throw "E2E_RECEIPT_HEAD_MISMATCH" }

    $result = [ordered]@{
        schema_version = 1
        state = "PASS"
        head_sha = $TargetHead
        content_mode = [string]$receipt.content_mode
        payload_sha256 = $receipt.payload_sha256
        target_resume_id_sha256 = [string]$receipt.target_resume_id_sha256
        safe_report_sha256 = [string]$receipt.safe_report_sha256
        private_report_sha256 = [string]$receipt.private_report_sha256
        hh_get_count = [int]$receipt.hh_get_count
        hh_mutation_count = [int]$receipt.hh_mutation_count
        pipeline_write_count = [int]$receipt.pipeline_write_count
        application_write_count = [int]$receipt.application_write_count
        master_resume_write_count = [int]$receipt.master_resume_write_count
        readback_position = [bool]$receipt.readback_position
        readback_about = [bool]$receipt.readback_about
        readback_key_skills = [bool]$receipt.readback_key_skills
    }
    Write-Host ($result | ConvertTo-Json -Compress -Depth 10)
}
finally {
    if ($null -ne $TempRoot -and (Test-Path -LiteralPath $TempRoot -PathType Container)) {
        & git -C $RepoRoot worktree remove --force $TempRoot | Out-Null
        if ($LASTEXITCODE -ne 0) { Write-Warning ("E2E_WORKTREE_REMOVE_FAILED:" + $LASTEXITCODE) }
    }
    & git -C $RepoRoot worktree prune | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Warning ("E2E_WORKTREE_PRUNE_FAILED:" + $LASTEXITCODE) }
}
