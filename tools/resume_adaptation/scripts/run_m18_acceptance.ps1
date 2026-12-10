[CmdletBinding()]
param(
    [string]$TargetHead
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$CanonicalRuntime = Join-Path $PackageRoot ".runtime"

$ExpectedHashes = @{
    "m11_effective_readiness_report.json" = "d992e6db2b5636b70fbf1368d81c52014def01765f3f61b71d5951f7a6abb548"
    "m17_current_hh_reconciliation_safe_report.json" = "bf34cbab755a830bdbb6565db1e343cfc65c2ad02138dd923ac72366d609342d"
    "m17_current_hh_reuse_semantic_input_guard_report.json" = "9aebc5810c2c8d257937ac60387a09fabb9feac8ecc040ad5c66c2c326100a2f"
}
$PrivateName = "m17_current_hh_reconciliation.local.json"
$ReceiptName = "m18_post_m17_current_readiness_exact_head_receipt.json"
$ReportName = "m18_post_m17_current_readiness_report.json"

function Invoke-GitText {
    param(
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )
    $output = @(& git -C $WorkingDirectory @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw ("GIT_COMMAND_FAILED: git -C {0} {1}" -f $WorkingDirectory, ($Arguments -join " "))
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function Get-FileSha256Lower {
    param([Parameter(Mandatory = $true)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Find-AcceptedRuntime {
    $roots = New-Object System.Collections.Generic.List[string]
    $roots.Add([IO.Path]::GetFullPath($RepoRoot))

    $worktreeText = Invoke-GitText -WorkingDirectory $RepoRoot -Arguments @("worktree", "list", "--porcelain")
    $worktreeLines = @($worktreeText -split "`n")
    foreach ($line in $worktreeLines) {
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

    $uniqueRoots = @($roots | Sort-Object -Unique)
    foreach ($root in $uniqueRoots) {
        $runtime = Join-Path (Join-Path $root "tools\resume_adaptation") ".runtime"
        if (-not (Test-Path -LiteralPath $runtime -PathType Container)) {
            continue
        }

        $valid = $true
        foreach ($name in $ExpectedHashes.Keys) {
            $path = Join-Path $runtime $name
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
                $valid = $false
                break
            }
            $actual = Get-FileSha256Lower -Path $path
            if ($actual -ne $ExpectedHashes[$name]) {
                $valid = $false
                break
            }
        }

        $privatePath = Join-Path $runtime $PrivateName
        if ($valid -and -not (Test-Path -LiteralPath $privatePath -PathType Leaf)) {
            $valid = $false
        }

        if ($valid) {
            return $runtime
        }
    }

    throw "M18_ACCEPTED_M17_RUNTIME_NOT_FOUND"
}

$TempRoot = $null
$ExitCode = 2

try {
    if ([string]::IsNullOrWhiteSpace($TargetHead)) {
        $TargetHead = Invoke-GitText -WorkingDirectory $RepoRoot -Arguments @("rev-parse", "HEAD")
    }
    if ($TargetHead -notmatch "^[0-9a-f]{40}$") {
        throw "M18_BOOTSTRAP_TARGET_HEAD_INVALID"
    }

    $SourceRuntime = Find-AcceptedRuntime

    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
    $tempName = "JobSearchOS\m18-acceptance-" + $TargetHead.Substring(0, 12) + "-" + $stamp
    $TempRoot = Join-Path $env:LOCALAPPDATA $tempName

    & git -C $RepoRoot worktree add --detach $TempRoot $TargetHead
    if ($LASTEXITCODE -ne 0) {
        throw ("M18_TEMP_WORKTREE_CREATE_FAILED: exit=" + $LASTEXITCODE)
    }

    $TempHead = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("rev-parse", "HEAD")
    if ($TempHead -ne $TargetHead) {
        throw ("M18_TEMP_HEAD_MISMATCH: expected=" + $TargetHead + " actual=" + $TempHead)
    }

    $TempPackage = Join-Path $TempRoot "tools\resume_adaptation"
    $TempRuntime = Join-Path $TempPackage ".runtime"
    New-Item -ItemType Directory -Force -Path $TempRuntime | Out-Null

    foreach ($name in $ExpectedHashes.Keys) {
        $sourcePath = Join-Path $SourceRuntime $name
        $destinationPath = Join-Path $TempRuntime $name
        Copy-Item -LiteralPath $sourcePath -Destination $destinationPath -Force
        $actual = Get-FileSha256Lower -Path $destinationPath
        if ($actual -ne $ExpectedHashes[$name]) {
            throw ("M18_COPIED_ARTIFACT_HASH_MISMATCH:" + $name + ":" + $actual)
        }
    }

    $privateSource = Join-Path $SourceRuntime $PrivateName
    $privateDestination = Join-Path $TempRuntime $PrivateName
    Copy-Item -LiteralPath $privateSource -Destination $privateDestination -Force

    $TempStatus = Invoke-GitText -WorkingDirectory $TempRoot -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
    if (-not [string]::IsNullOrWhiteSpace($TempStatus)) {
        throw ("M18_TEMP_WORKTREE_NOT_CLEAN:`n" + $TempStatus)
    }

    $TempRunner = Join-Path $TempPackage "scripts\verify_m18_post_m17_readiness.ps1"
    if (-not (Test-Path -LiteralPath $TempRunner -PathType Leaf)) {
        throw "M18_INNER_RUNNER_MISSING"
    }

    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $TempRunner
    $InnerExit = $LASTEXITCODE

    $TempReceipt = Join-Path $TempRuntime $ReceiptName
    $TempReport = Join-Path $TempRuntime $ReportName

    if ($InnerExit -ne 0) {
        if (Test-Path -LiteralPath $TempReceipt -PathType Leaf) {
            Get-Content -LiteralPath $TempReceipt -Raw | Write-Host
        }
        throw ("M18_ACCEPTANCE_STOPPED_SAFE: exit=" + $InnerExit)
    }

    if (-not (Test-Path -LiteralPath $TempReceipt -PathType Leaf)) {
        throw "M18_RECEIPT_MISSING_AFTER_PASS"
    }
    if (-not (Test-Path -LiteralPath $TempReport -PathType Leaf)) {
        throw "M18_REPORT_MISSING_AFTER_PASS"
    }

    New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
    Copy-Item -LiteralPath $TempReceipt -Destination (Join-Path $CanonicalRuntime $ReceiptName) -Force
    Copy-Item -LiteralPath $TempReport -Destination (Join-Path $CanonicalRuntime $ReportName) -Force

    $Receipt = Get-Content -LiteralPath $TempReceipt -Raw | ConvertFrom-Json
    $ReportHash = Get-FileSha256Lower -Path $TempReport
    $result = [ordered]@{
        schema_version = 1
        state = "PASS"
        head_sha = $TargetHead
        report_sha256 = $ReportHash
        candidate_count = [int]$Receipt.candidate_count
        current_planning_ready_count = [int]$Receipt.current_planning_ready_count
        current_not_plannable_count = [int]$Receipt.current_not_plannable_count
        current_coverage_review_required_count = [int]$Receipt.current_coverage_review_required_count
        current_source_projection_ready_count = [int]$Receipt.current_source_projection_ready_count
        ready_for_explicit_authorization_count = [int]$Receipt.ready_for_explicit_authorization_count
        external_write_count = [int]$Receipt.external_write_count
        pipeline_write_count = [int]$Receipt.pipeline_write_count
        hh_mutation_count = [int]$Receipt.hh_mutation_count
        materialization_authority = [bool]$Receipt.materialization_authority
        mutation_authority = [bool]$Receipt.mutation_authority
    }
    Write-Host ($result | ConvertTo-Json -Compress -Depth 6)
    $ExitCode = 0
}
catch {
    [Console]::Error.WriteLine([string]$_.Exception.Message)
    $ExitCode = 2
}
finally {
    if ($null -ne $TempRoot -and -not [string]::IsNullOrWhiteSpace([string]$TempRoot)) {
        if (Test-Path -LiteralPath $TempRoot -PathType Container) {
            & git -C $RepoRoot worktree remove --force $TempRoot | Out-Null
        }
    }
    & git -C $RepoRoot worktree prune | Out-Null
}

exit $ExitCode
