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
$ReceiptPath = Join-Path $RuntimeDir "m4_curl_inventory_exact_head_receipt.json"
$M3ReceiptPath = Join-Path $RuntimeDir "m3_inventory_foundation_exact_head_receipt.json"
$M2ReceiptPath = Join-Path $RuntimeDir "m2_foundation_exact_head_receipt.json"
$M1ReceiptPath = Join-Path $RuntimeDir "m1_exact_head_receipt.json"
$M3Runner = Join-Path $PSScriptRoot "verify_m3_inventory_foundation.ps1"
$ProbeReportPath = Join-Path $RuntimeDir "m4_curl_inventory_probe_report.json"
$RepositoryName = "RomanShe19/job-search-os"
$MaxNestedDiagnosticChars = 3500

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
        [int]$Depth = 16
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

function Get-NestedRegressionDiagnostic {
    $parts = @()
    foreach ($entry in @(
        @{ label = "M3"; path = $M3ReceiptPath },
        @{ label = "M2"; path = $M2ReceiptPath },
        @{ label = "M1"; path = $M1ReceiptPath }
    )) {
        if (-not (Test-Path -LiteralPath $entry.path -PathType Leaf)) {
            $parts += "$($entry.label)=receipt_missing"
            continue
        }
        try {
            $child = Get-Content -LiteralPath $entry.path -Raw | ConvertFrom-Json
            $state = [string]$child.state
            $note = [string]$child.note
            $parts += "$($entry.label)[$state]=$note"
            if ($entry.label -eq "M1" -and $null -ne $child.commands) {
                $failed = @($child.commands | Where-Object { -not [bool]$_.passed } | Select-Object -First 1)
                if ($failed.Count -eq 1) {
                    $output = ((@($failed[0].output) | ForEach-Object { [string]$_ }) -join " | ")
                    $parts += "M1_FAILED_COMMAND=$([string]$failed[0].name):$output"
                }
            }
        }
        catch {
            $parts += "$($entry.label)=receipt_unreadable"
        }
    }
    $detail = $parts -join "; "
    if ($detail.Length -gt $MaxNestedDiagnosticChars) {
        return $detail.Substring(0, $MaxNestedDiagnosticChars) + "...[truncated]"
    }
    return $detail
}

function Invoke-M3Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M3Runner
    )
    if (-not [string]::IsNullOrWhiteSpace($M1ReportPath)) {
        $arguments += @("-M1ReportPath", $M1ReportPath)
    }
    if (-not [string]::IsNullOrWhiteSpace($P1InputPath)) {
        $arguments += @("-P1InputPath", $P1InputPath)
    }
    if (-not [string]::IsNullOrWhiteSpace($VerificationRoot)) {
        $arguments += @("-VerificationRoot", $VerificationRoot)
    }
    $process = Start-Process `
        -FilePath "powershell.exe" `
        -ArgumentList $arguments `
        -Wait `
        -PassThru `
        -NoNewWindow
    if ($process.ExitCode -ne 0) {
        $nested = Get-NestedRegressionDiagnostic
        throw "M4_M3_REGRESSION_GATE_FAILED:$($process.ExitCode); $nested"
    }
}

Push-Location $PackageRoot
try {
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    $receipt = [ordered]@{
        schema_version = 1
        repository = $RepositoryName
        generated_at = [DateTimeOffset]::UtcNow.ToString("o")
        state = "STARTED"
        head_sha = $null
        worktree_clean = $false
        m3_regression_state = $null
        acquisition_mode = "USER_LOCAL_CURL_SESSION_GET_ONLY"
        probe_report_sha256 = $null
        authenticated_read_count = $null
        discovered_resume_count = $null
        sampled_resume_count = $null
        stable_body_pair_count = $null
        stable_initial_state_pair_count = $null
        external_write_count = $null
        materialization_authority = $null
        version_identity_state = $null
        steps = @()
        note = "M4 runner reuses the existing DPAPI-sealed HH cURL/session material and performs GET-only read evidence collection."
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
            throw "M4_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M4_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M4_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        Invoke-M3Runner
        if (-not (Test-Path -LiteralPath $M3ReceiptPath -PathType Leaf)) {
            throw "M4_M3_RECEIPT_MISSING"
        }
        $m3Receipt = Get-Content -LiteralPath $M3ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m3Receipt.state -ne "PASS" -or
            $m3Receipt.head_sha -ne $headSha -or
            -not [bool]$m3Receipt.worktree_clean -or
            $m3Receipt.m2_regression_state -ne "PASS" -or
            [int]$m3Receipt.external_write_count -ne 0
        ) {
            throw "M4_M3_RECEIPT_INVALID"
        }
        $receipt.m3_regression_state = "PASS"
        $receipt.steps += New-Step `
            -Name "m3_exact_head_regression" `
            -Passed $true `
            -Detail "M3 + M2 regression and exact-head compile/full-pytest/Ruff PASS"

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M4_EXACT_HEAD_VENV_MISSING"
        }

        $env:PYTHONPATH = $null
        $env:PYTHONNOUSERSITE = "1"
        if (Test-Path -LiteralPath $ProbeReportPath -PathType Leaf) {
            Remove-Item -LiteralPath $ProbeReportPath -Force
        }
        & $venvPython -m resume_adaptation.hh_curl_inventory_probe_cli `
            --live `
            --ack-platform-risk `
            --sample-limit 3 `
            --output $ProbeReportPath
        if ($LASTEXITCODE -ne 0) {
            $probeDetail = "probe_report_missing"
            if (Test-Path -LiteralPath $ProbeReportPath -PathType Leaf) {
                try {
                    $failedProbe = Get-Content -LiteralPath $ProbeReportPath -Raw | ConvertFrom-Json
                    $probeDetail = "state=$([string]$failedProbe.state); error=$([string]$failedProbe.error)"
                }
                catch {
                    $probeDetail = "probe_report_unreadable"
                }
            }
            throw "M4_LIVE_CURL_PROBE_FAILED:$LASTEXITCODE; $probeDetail"
        }
        if (-not (Test-Path -LiteralPath $ProbeReportPath -PathType Leaf)) {
            throw "M4_PROBE_REPORT_MISSING"
        }
        $probe = Get-Content -LiteralPath $ProbeReportPath -Raw | ConvertFrom-Json
        if ($probe.state -ne "PASS") {
            throw "M4_PROBE_STATE_INVALID:$($probe.state)"
        }
        if ($probe.acquisition_mode -ne "USER_LOCAL_CURL_SESSION_GET_ONLY") {
            throw "M4_PROBE_ACQUISITION_MODE_INVALID"
        }
        if ([int]$probe.external_write_count -ne 0) {
            throw "M4_EXTERNAL_WRITE_COUNT_NONZERO"
        }
        if ([bool]$probe.materialization_authority) {
            throw "M4_PROBE_UNEXPECTED_MATERIALIZATION_AUTHORITY"
        }
        if ($probe.version_identity_state -ne "UNPROVEN") {
            throw "M4_VERSION_IDENTITY_WAS_UNSAFELY_PROMOTED"
        }
        if (@($probe.http_methods).Count -ne 1 -or [string]$probe.http_methods[0] -ne "GET") {
            throw "M4_HTTP_METHOD_LEDGER_INVALID"
        }
        $readCount = [int]$probe.authenticated_read_count
        $sampledCount = [int]$probe.sampled_resume_count
        $discoveredCount = [int]$probe.discovered_resume_count
        if ($sampledCount -lt 1 -or $sampledCount -gt 3) {
            throw "M4_SAMPLED_RESUME_COUNT_INVALID:$sampledCount"
        }
        if ($discoveredCount -lt $sampledCount) {
            throw "M4_DISCOVERED_RESUME_COUNT_INVALID:$discoveredCount"
        }
        if ($readCount -ne (2 + (2 * $sampledCount)) -or $readCount -gt 8) {
            throw "M4_AUTHENTICATED_READ_COUNT_INVALID:$readCount"
        }

        $probeRaw = Get-Content -LiteralPath $ProbeReportPath -Raw
        $forbiddenPatterns = @(
            'hhtoken',
            'hhuid',
            'Cookie',
            'Authorization',
            'HH-Lux-InitialState',
            '/resume/',
            'access_token',
            'refresh_token'
        )
        foreach ($pattern in $forbiddenPatterns) {
            if ($probeRaw.IndexOf($pattern, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
                throw "M4_SANITIZED_REPORT_FORBIDDEN_TEXT:$pattern"
            }
        }
        foreach ($sample in @($probe.samples)) {
            if (-not ([string]$sample.resume_ref).StartsWith("hmac-sha256:")) {
                throw "M4_SAMPLE_OPAQUE_ID_INVALID"
            }
            if (@($sample.reads).Count -ne 2) {
                throw "M4_SAMPLE_READ_COUNT_INVALID"
            }
        }

        $stableBody = @($probe.samples | Where-Object { [bool]$_.body_equal }).Count
        $stableInitial = @($probe.samples | Where-Object { [bool]$_.initial_state_equal }).Count
        $receipt.probe_report_sha256 = (
            Get-FileHash -LiteralPath $ProbeReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.authenticated_read_count = $readCount
        $receipt.discovered_resume_count = $discoveredCount
        $receipt.sampled_resume_count = $sampledCount
        $receipt.stable_body_pair_count = $stableBody
        $receipt.stable_initial_state_pair_count = $stableInitial
        $receipt.external_write_count = 0
        $receipt.materialization_authority = $false
        $receipt.version_identity_state = "UNPROVEN"
        $receipt.steps += New-Step `
            -Name "bounded_live_curl_inventory_probe" `
            -Passed $true `
            -Detail "$readCount authenticated GETs; sampled=$sampledCount; external_write_count=0; materialization_authority=false"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M4_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M4_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "Exact-head M1-M3 regression plus bounded user-local cURL/session HH inventory GET probe passed. No HH/Google/Pipeline/ApplicationLog write occurred; live evidence has no materialization authority."
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "Receipt: $ReceiptPath"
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
