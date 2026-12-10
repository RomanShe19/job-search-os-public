[CmdletBinding()]
param(
    [string]$M1ReportPath,
    [string]$P1InputPath,
    [string]$VerificationRoot
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$PrivateDir = Join-Path $RuntimeDir "private"
$ReceiptPath = Join-Path $RuntimeDir "m7_coverage_review_exact_head_receipt.json"
$SafeReportPath = Join-Path $RuntimeDir "m7_coverage_review_safe_report.json"
$PrivatePacketPath = Join-Path $PrivateDir "m7_coverage_review.local.json"
$M6ReceiptPath = Join-Path $RuntimeDir "m6_hh_field_ownership_exact_head_receipt.json"
$M6Runner = Join-Path $PSScriptRoot "verify_m6_hh_field_ownership.ps1"
$RepositoryName = "RomanShe19/job-search-os"
$ExpectedM1ReportSha256 = "427ac0fa6028be427fc2088430fc78996110742730708ea9b0d072a86707851d"
$ExpectedP1InputSha256 = "8b41400863fd4b798783efa880df630a9bfb0e320a7f25ff143b45c910d3a722"

if ([string]::IsNullOrWhiteSpace($M1ReportPath)) {
    $M1ReportPath = Join-Path $RuntimeDir "p1-dry-run-v5.json"
}
if ([string]::IsNullOrWhiteSpace($P1InputPath)) {
    $P1InputPath = Join-Path $env:LOCALAPPDATA "JobSearchOS\resume-adaptation-eval\p1-input-2026-09-10.json"
}
if ([string]::IsNullOrWhiteSpace($VerificationRoot)) {
    $VerificationRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\hh_verification"
}

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = @(& git @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw "GIT_COMMAND_FAILED: git $($Arguments -join ' ')"
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function Write-JsonFile {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][object]$Payload,
        [int]$Depth = 14
    )
    $json = $Payload | ConvertTo-Json -Depth $Depth
    [System.IO.File]::WriteAllText(
        $Path,
        $json + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
}

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    Write-JsonFile -Path $ReceiptPath -Payload $Receipt
}

function New-Step {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][bool]$Passed,
        [Parameter(Mandatory = $true)][string]$Detail
    )
    return [ordered]@{
        name = $Name
        passed = $Passed
        detail = $Detail
        completed_at = [DateTimeOffset]::UtcNow.ToString("o")
    }
}

function Invoke-M6Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M6Runner,
        "-M1ReportPath", $M1ReportPath,
        "-P1InputPath", $P1InputPath,
        "-VerificationRoot", $VerificationRoot
    )
    $process = Start-Process `
        -FilePath "powershell.exe" `
        -ArgumentList $arguments `
        -Wait `
        -PassThru `
        -NoNewWindow
    if ($process.ExitCode -ne 0) {
        throw "M7_M6_REGRESSION_GATE_FAILED:$($process.ExitCode)"
    }
}

Push-Location $PackageRoot
try {
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    New-Item -ItemType Directory -Force -Path $PrivateDir | Out-Null
    $receipt = [ordered]@{
        schema_version = 1
        repository = $RepositoryName
        generated_at = [DateTimeOffset]::UtcNow.ToString("o")
        state = "STARTED"
        head_sha = $null
        worktree_clean = $false
        m6_regression_state = $null
        review_case_count = $null
        triggering_operation_count = $null
        select_operation_count = $null
        pending_review_case_count = $null
        safe_report_sha256 = $null
        private_packet_sha256 = $null
        external_write_count = $null
        materialization_authority = $false
        human_approval_authority = $false
        steps = @()
        note = "M7 generates a local-private human coverage-review packet and a separate repository-safe summary. It records no approval and performs no live HH call or external write."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        if (-not [string]::Equals(
            (Resolve-Path $repoTop).Path,
            $RepoRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            throw "M7_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M7_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M7_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        Invoke-M6Runner
        if (-not (Test-Path -LiteralPath $M6ReceiptPath -PathType Leaf)) {
            throw "M7_M6_RECEIPT_MISSING"
        }
        $m6Receipt = Get-Content -LiteralPath $M6ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m6Receipt.state -ne "PASS" -or
            $m6Receipt.head_sha -ne $headSha -or
            -not [bool]$m6Receipt.worktree_clean -or
            [int]$m6Receipt.candidate_count -ne 39 -or
            [int]$m6Receipt.external_write_count -ne 0 -or
            [bool]$m6Receipt.materialization_authority
        ) {
            throw "M7_M6_RECEIPT_INVALID"
        }
        $receipt.m6_regression_state = "PASS"
        $receipt.steps += New-Step `
            -Name "m6_exact_head_regression" `
            -Passed $true `
            -Detail "M6 + M5 + M3 + M2 + M1 exact-head regression PASS; no live HH"

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M7_EXACT_HEAD_VENV_MISSING"
        }

        Remove-Item -LiteralPath $SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PrivatePacketPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.coverage_review_packet_cli `
            $M1ReportPath `
            $P1InputPath `
            --verification-root $VerificationRoot `
            --expected-candidates 39 `
            --expected-m1-report-sha256 $ExpectedM1ReportSha256 `
            --expected-p1-input-sha256 $ExpectedP1InputSha256 `
            --private-output $PrivatePacketPath `
            --output $SafeReportPath
        if ($LASTEXITCODE -ne 0) {
            throw "M7_COVERAGE_REVIEW_CLI_FAILED:$LASTEXITCODE"
        }
        if (-not (Test-Path -LiteralPath $SafeReportPath -PathType Leaf)) {
            throw "M7_SAFE_REPORT_MISSING"
        }
        if (-not (Test-Path -LiteralPath $PrivatePacketPath -PathType Leaf)) {
            throw "M7_PRIVATE_PACKET_MISSING"
        }

        $safeRaw = Get-Content -LiteralPath $SafeReportPath -Raw
        $safe = $safeRaw | ConvertFrom-Json
        if (
            $safe.state -ne "PASS" -or
            $safe.write_mode -ne "READ_ONLY" -or
            $safe.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$safe.external_write_count -ne 0 -or
            [bool]$safe.materialization_authority -or
            [bool]$safe.human_approval_authority -or
            [int]$safe.review_case_count -ne 5 -or
            [int]$safe.triggering_operation_count -ne 6 -or
            [int]$safe.pending_review_case_count -ne 5
        ) {
            throw "M7_SAFE_REPORT_INVALID"
        }
        $typeProperties = @($safe.triggering_operation_type_counts.PSObject.Properties)
        if ($typeProperties.Count -ne 1 -or [int]$safe.triggering_operation_type_counts.SELECT -ne 6) {
            throw "M7_TRIGGERING_OPERATION_TYPES_INVALID"
        }
        $items = @($safe.items)
        if ($items.Count -ne 5) {
            throw "M7_SAFE_ITEM_COUNT_INVALID:$($items.Count)"
        }
        foreach ($item in $items) {
            if ([string]$item.review_state -ne "PENDING_HUMAN_REVIEW") {
                throw "M7_REVIEW_STATE_NOT_PENDING:$($item.opportunity_id)"
            }
            if ([int]$item.triggering_operation_count -le 0) {
                throw "M7_REVIEW_CASE_WITHOUT_TRIGGER:$($item.opportunity_id)"
            }
            if ([bool]$item.human_approval_authority) {
                throw "M7_ITEM_HUMAN_APPROVAL_AUTHORITY_TRUE:$($item.opportunity_id)"
            }
            if ([bool]$item.materialization_authority) {
                throw "M7_ITEM_MATERIALIZATION_AUTHORITY_TRUE:$($item.opportunity_id)"
            }
            if ([int]$item.external_write_count -ne 0) {
                throw "M7_ITEM_EXTERNAL_WRITE_NONZERO:$($item.opportunity_id)"
            }
        }

        foreach ($forbidden in @(
            '"text"',
            '"rationale"',
            '"requirement"',
            '"description"',
            '"company_name"',
            '"vacancy_title"',
            '"targeted_facts"',
            '"non_targeted_baseline_facts"',
            '"vacancy_requirements"',
            '"material_gaps"'
        )) {
            if ($safeRaw.Contains($forbidden)) {
                throw "M7_SAFE_REPORT_CONTENT_SCHEMA_LEAK:$forbidden"
            }
        }

        $resolvedPrivate = (Resolve-Path -LiteralPath $PrivatePacketPath).Path
        $resolvedRuntime = (Resolve-Path -LiteralPath $RuntimeDir).Path
        if (-not $resolvedPrivate.StartsWith(
            $resolvedRuntime + [System.IO.Path]::DirectorySeparatorChar,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            throw "M7_PRIVATE_PACKET_OUTSIDE_RUNTIME"
        }
        $privateHash = (
            Get-FileHash -LiteralPath $PrivatePacketPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        if ([string]$safe.private_packet_sha256 -ne $privateHash) {
            throw "M7_PRIVATE_PACKET_HASH_MISMATCH"
        }
        if (-not [bool]$safe.private_packet_persisted_under_runtime) {
            throw "M7_PRIVATE_RUNTIME_MARKER_FALSE"
        }

        $receipt.review_case_count = 5
        $receipt.triggering_operation_count = 6
        $receipt.select_operation_count = 6
        $receipt.pending_review_case_count = 5
        $receipt.external_write_count = 0
        $receipt.safe_report_sha256 = (
            Get-FileHash -LiteralPath $SafeReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.private_packet_sha256 = $privateHash
        $receipt.steps += New-Step `
            -Name "m7_coverage_review_packet" `
            -Passed $true `
            -Detail "5 review cases / 6 SELECT operations packetized; all decisions remain PENDING_HUMAN_REVIEW; safe summary contains no resume/vacancy prose; external_write_count=0"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M7_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M7_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "M7 local coverage-review packet foundation passed. Five accepted M1 coverage cases remain pending explicit human decisions; no approval, live HH call or external write occurred."
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "Receipt: $ReceiptPath"
        Write-Host "Private review packet (local only): $PrivatePacketPath"
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.note = [string]$_.Exception.Message
        try {
            $receipt.worktree_clean = [string]::IsNullOrWhiteSpace(
                (Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all"))
            )
        }
        catch {
            $receipt.worktree_clean = $false
        }
        Write-Receipt -Receipt $receipt
        [Console]::Error.WriteLine("STOPPED_SAFE: $($receipt.note). Receipt: $ReceiptPath")
        exit 2
    }
}
finally {
    Pop-Location
}
