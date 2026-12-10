[CmdletBinding()]
param(
    [string]$M1ReportPath,
    [string]$P1InputPath,
    [string]$VerificationRoot,
    [string]$M8SafeReportPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$InnerRunner = Join-Path $PSScriptRoot "verify_m17_current_hh_reconciliation.ps1"
$InnerReceiptPath = Join-Path $RuntimeDir "m17_current_hh_reconciliation_exact_head_receipt.json"
$PrivateReportPath = Join-Path $RuntimeDir "m17_current_hh_reconciliation.local.json"
$GuardReportPath = Join-Path $RuntimeDir "m17_current_hh_reuse_semantic_input_guard_report.json"
$ReceiptPath = Join-Path $RuntimeDir "m17_current_hh_reconciliation_acceptance_receipt.json"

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

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    [System.IO.File]::WriteAllText(
        $ReceiptPath,
        ($Receipt | ConvertTo-Json -Depth 12) + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
}

Push-Location $PackageRoot
try {
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    $receipt = [ordered]@{
        schema_version = 1
        repository = "RomanShe19/job-search-os"
        generated_at = [DateTimeOffset]::UtcNow.ToString("o")
        state = "STARTED"
        head_sha = $null
        worktree_clean = $false
        inner_m17_state = $null
        target_count = $null
        live_unchanged_reused_count = $null
        live_changed_count = $null
        reused_semantic_input_proven_count = $null
        semantic_input_drift_count = $null
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        note = "Strict M17 acceptance requires the inner exact-head gate plus semantic-input identity for every reused planning decision."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M17_ACCEPTANCE_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M17_ACCEPTANCE_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M17_ACCEPTANCE_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true

        $innerArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $InnerRunner)
        if (-not [string]::IsNullOrWhiteSpace($M1ReportPath)) {
            $innerArgs += @("-M1ReportPath", $M1ReportPath)
        }
        if (-not [string]::IsNullOrWhiteSpace($P1InputPath)) {
            $innerArgs += @("-P1InputPath", $P1InputPath)
        }
        if (-not [string]::IsNullOrWhiteSpace($VerificationRoot)) {
            $innerArgs += @("-VerificationRoot", $VerificationRoot)
        }
        if (-not [string]::IsNullOrWhiteSpace($M8SafeReportPath)) {
            $innerArgs += @("-M8SafeReportPath", $M8SafeReportPath)
        }
        $inner = Start-Process -FilePath "powershell.exe" -ArgumentList $innerArgs -Wait -PassThru -NoNewWindow
        if ($inner.ExitCode -ne 0) { throw "M17_ACCEPTANCE_INNER_GATE_FAILED:$($inner.ExitCode)" }

        if (-not (Test-Path -LiteralPath $InnerReceiptPath -PathType Leaf)) {
            throw "M17_ACCEPTANCE_INNER_RECEIPT_MISSING"
        }
        $innerReceipt = Get-Content -LiteralPath $InnerReceiptPath -Raw | ConvertFrom-Json
        if (
            $innerReceipt.state -ne "PASS" -or
            $innerReceipt.head_sha -ne $headSha -or
            -not [bool]$innerReceipt.worktree_clean -or
            [int]$innerReceipt.target_count -ne 39 -or
            [int]$innerReceipt.live_unchanged_reused_count -ne 34 -or
            [int]$innerReceipt.live_changed_count -ne 5 -or
            [int]$innerReceipt.terminal_count -ne 0 -or
            [int]$innerReceipt.external_write_count -ne 0 -or
            [int]$innerReceipt.pipeline_write_count -ne 0 -or
            [int]$innerReceipt.hh_mutation_count -ne 0 -or
            [bool]$innerReceipt.materialization_authority -or
            [bool]$innerReceipt.mutation_authority
        ) { throw "M17_ACCEPTANCE_INNER_RECEIPT_INVALID" }
        $receipt.inner_m17_state = "PASS"
        $receipt.target_count = 39
        $receipt.live_unchanged_reused_count = 34
        $receipt.live_changed_count = 5

        if (-not (Test-Path -LiteralPath $PrivateReportPath -PathType Leaf)) {
            throw "M17_ACCEPTANCE_PRIVATE_REPORT_MISSING"
        }
        $shortSha = $headSha.Substring(0, 12)
        $venvPython = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha\Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M17_ACCEPTANCE_EXACT_HEAD_VENV_MISSING"
        }

        Remove-Item -LiteralPath $GuardReportPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.current_hh_reuse_guard_cli `
            $PrivateReportPath `
            --verification-root $VerificationRoot `
            --safe-output $GuardReportPath
        if ($LASTEXITCODE -ne 0) { throw "M17_ACCEPTANCE_SEMANTIC_INPUT_GUARD_FAILED:$LASTEXITCODE" }

        if (-not (Test-Path -LiteralPath $GuardReportPath -PathType Leaf)) {
            throw "M17_ACCEPTANCE_GUARD_REPORT_MISSING"
        }
        $guardRaw = Get-Content -LiteralPath $GuardReportPath -Raw
        $guard = $guardRaw | ConvertFrom-Json
        if (
            $guard.state -ne "PASS" -or
            $guard.source_contract_ref -ne "current-hh-plan-reuse-semantic-input-guard-v1" -or
            [int]$guard.reused_semantic_input_proven_count -ne 34 -or
            [int]$guard.reused_semantic_input_drift_count -ne 0 -or
            [int]$guard.external_write_count -ne 0 -or
            [int]$guard.pipeline_write_count -ne 0 -or
            [int]$guard.hh_mutation_count -ne 0 -or
            [bool]$guard.materialization_authority -or
            [bool]$guard.mutation_authority
        ) { throw "M17_ACCEPTANCE_GUARD_REPORT_INVALID" }
        $forbidden = '"(vacancy_id|vacancy_source_url|exact_url|title|company_name|requirement|description|cover_letter|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi)"\s*:'
        if ($guardRaw -match $forbidden) { throw "M17_ACCEPTANCE_GUARD_SAFE_REPORT_FORBIDDEN_KEY:$($Matches[1])" }
        $receipt.reused_semantic_input_proven_count = 34
        $receipt.semantic_input_drift_count = 0

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) { throw "M17_ACCEPTANCE_HEAD_MOVED" }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) { throw "M17_ACCEPTANCE_WORKTREE_MUTATED" }

        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host (($receipt | ConvertTo-Json -Compress -Depth 8))
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.note = [string]$_.Exception.Message
        Write-Receipt -Receipt $receipt
        [Console]::Error.WriteLine(($receipt | ConvertTo-Json -Compress -Depth 8))
        exit 2
    }
}
finally {
    Pop-Location
}
