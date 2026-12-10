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
$ReceiptPath = Join-Path $RuntimeDir "m8_coverage_decision_exact_head_receipt.json"
$M7ReceiptPath = Join-Path $RuntimeDir "m7_coverage_review_exact_head_receipt.json"
$M7SafeReportPath = Join-Path $RuntimeDir "m7_coverage_review_safe_report.json"
$M7PrivatePacketPath = Join-Path $PrivateDir "m7_coverage_review.local.json"
$M8SafeReportPath = Join-Path $RuntimeDir "m8_coverage_decisions_safe_report.json"
$M8PrivateDecisionPath = Join-Path $PrivateDir "m8_coverage_decisions.local.json"
$M7Runner = Join-Path $PSScriptRoot "verify_m7_coverage_review_packet.ps1"
$RepositoryName = "RomanShe19/job-search-os"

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

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    $json = $Receipt | ConvertTo-Json -Depth 12
    [System.IO.File]::WriteAllText(
        $ReceiptPath,
        $json + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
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

function Invoke-M7Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M7Runner,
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
        throw "M8_M7_REGRESSION_GATE_FAILED:$($process.ExitCode)"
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
        m7_regression_state = $null
        decision_count = $null
        approved_coverage_count = $null
        rejected_plan_count = $null
        request_replan_count = $null
        coverage_gate_clear_count = $null
        decision_summary = @()
        safe_report_sha256 = $null
        private_decision_record_sha256 = $null
        external_write_count = $null
        materialization_authority = $false
        coverage_review_decision_authority = $false
        steps = @()
        note = "M8 records only explicit local coverage-review decisions. It performs no live HH call or external write and never creates materialization authority."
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
            throw "M8_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M8_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M8_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        Invoke-M7Runner
        if (-not (Test-Path -LiteralPath $M7ReceiptPath -PathType Leaf)) {
            throw "M8_M7_RECEIPT_MISSING"
        }
        $m7Receipt = Get-Content -LiteralPath $M7ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m7Receipt.state -ne "PASS" -or
            $m7Receipt.head_sha -ne $headSha -or
            -not [bool]$m7Receipt.worktree_clean -or
            [int]$m7Receipt.review_case_count -ne 5 -or
            [int]$m7Receipt.triggering_operation_count -ne 6 -or
            [int]$m7Receipt.pending_review_case_count -ne 5 -or
            [int]$m7Receipt.external_write_count -ne 0 -or
            [bool]$m7Receipt.materialization_authority -or
            [bool]$m7Receipt.human_approval_authority
        ) {
            throw "M8_M7_RECEIPT_INVALID"
        }
        $receipt.m7_regression_state = "PASS"
        $receipt.steps += New-Step `
            -Name "m7_exact_head_regression" `
            -Passed $true `
            -Detail "M7 + M6 + M5 + M3 + M2 + M1 exact-head regression PASS; 5 cases regenerated locally; no live HH"

        if (
            -not (Test-Path -LiteralPath $M7SafeReportPath -PathType Leaf) -or
            -not (Test-Path -LiteralPath $M7PrivatePacketPath -PathType Leaf)
        ) {
            throw "M8_M7_ARTIFACTS_MISSING"
        }
        Remove-Item -LiteralPath $M8SafeReportPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $M8PrivateDecisionPath -Force -ErrorAction SilentlyContinue

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M8_EXACT_HEAD_VENV_MISSING"
        }

        Write-Host ""
        Write-Host "M8 EXPLICIT COVERAGE REVIEW"
        Write-Host "Five M7 cases will be shown one at a time."
        Write-Host "APPROVE_COVERAGE requires a second explicit APPROVE confirmation."
        Write-Host "Q aborts without writing an M8 decision record."
        Write-Host ""
        & $venvPython -m resume_adaptation.coverage_review_decision_cli `
            $M7SafeReportPath `
            $M7PrivatePacketPath `
            $M8SafeReportPath `
            $M8PrivateDecisionPath
        $decisionExitCode = $LASTEXITCODE
        if ($decisionExitCode -eq 3) {
            throw "M8_HUMAN_REVIEW_ABORTED_NO_DECISION_RECORD"
        }
        if ($decisionExitCode -ne 0) {
            throw "M8_COVERAGE_DECISION_CLI_FAILED:$decisionExitCode"
        }
        if (
            -not (Test-Path -LiteralPath $M8SafeReportPath -PathType Leaf) -or
            -not (Test-Path -LiteralPath $M8PrivateDecisionPath -PathType Leaf)
        ) {
            throw "M8_DECISION_ARTIFACTS_MISSING"
        }

        $safeRaw = Get-Content -LiteralPath $M8SafeReportPath -Raw
        $safe = $safeRaw | ConvertFrom-Json
        if (
            $safe.state -ne "PASS" -or
            $safe.source_contract_ref -ne "coverage-review-decision-v1" -or
            $safe.write_mode -ne "READ_ONLY" -or
            $safe.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [int]$safe.external_write_count -ne 0 -or
            [bool]$safe.materialization_authority -or
            -not [bool]$safe.coverage_review_decision_authority -or
            -not [bool]$safe.all_cases_decided -or
            [int]$safe.decision_count -ne 5
        ) {
            throw "M8_SAFE_REPORT_INVALID"
        }

        $approved = [int]$safe.approved_coverage_count
        $rejected = [int]$safe.rejected_plan_count
        $replans = [int]$safe.request_replan_count
        $gateClear = [int]$safe.coverage_gate_clear_count
        if ($approved + $rejected + $replans -ne 5) {
            throw "M8_DECISION_COUNT_ACCOUNTING_INVALID"
        }
        if ($gateClear -ne $approved) {
            throw "M8_GATE_CLEAR_COUNT_INVALID"
        }

        $items = @($safe.items)
        if ($items.Count -ne 5) {
            throw "M8_SAFE_ITEM_COUNT_INVALID:$($items.Count)"
        }
        $seenOpportunities = @{}
        $decisionSummary = @()
        foreach ($item in $items) {
            $opportunityId = [string]$item.opportunity_id
            if ([string]::IsNullOrWhiteSpace($opportunityId)) {
                throw "M8_ITEM_OPPORTUNITY_ID_EMPTY"
            }
            if ($seenOpportunities.ContainsKey($opportunityId)) {
                throw "M8_DUPLICATE_OPPORTUNITY_DECISION:$opportunityId"
            }
            $seenOpportunities[$opportunityId] = $true
            $decision = [string]$item.decision
            if ($decision -notin @("APPROVE_COVERAGE", "REJECT_PLAN", "REQUEST_REPLAN")) {
                throw "M8_DECISION_ENUM_INVALID:$opportunityId"
            }
            $shouldApprove = $decision -eq "APPROVE_COVERAGE"
            if ([bool]$item.coverage_review_approved -ne $shouldApprove) {
                throw "M8_DECISION_GATE_BINDING_INVALID:$opportunityId"
            }
            foreach ($field in @("spec_id", "spec_hash", "plan_signature", "decided_at")) {
                $value = [string]$item.$field
                if ([string]::IsNullOrWhiteSpace($value)) {
                    throw "M8_ITEM_IDENTITY_EMPTY:${opportunityId}:$field"
                }
            }
            try {
                $parsedDecisionTime = [DateTimeOffset]::Parse([string]$item.decided_at)
            }
            catch {
                throw "M8_DECIDED_AT_INVALID:$opportunityId"
            }
            $decisionSummary += [ordered]@{
                opportunity_id = $opportunityId
                decision = $decision
                coverage_review_approved = $shouldApprove
                spec_id = [string]$item.spec_id
                plan_signature = [string]$item.plan_signature
                decided_at = $parsedDecisionTime.ToString("o")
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
            '"material_gaps"',
            '"checklist"'
        )) {
            if ($safeRaw.Contains($forbidden)) {
                throw "M8_SAFE_REPORT_CONTENT_SCHEMA_LEAK:$forbidden"
            }
        }

        $m7SafeHash = (
            Get-FileHash -LiteralPath $M7SafeReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $m7PrivateHash = (
            Get-FileHash -LiteralPath $M7PrivatePacketPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        if ([string]$safe.source_m7_safe_report_sha256 -ne $m7SafeHash) {
            throw "M8_SOURCE_M7_SAFE_HASH_MISMATCH"
        }
        if ([string]$safe.source_m7_private_packet_sha256 -ne $m7PrivateHash) {
            throw "M8_SOURCE_M7_PRIVATE_HASH_MISMATCH"
        }

        $privateDecisionHash = (
            Get-FileHash -LiteralPath $M8PrivateDecisionPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        if ([string]$safe.private_decision_record_sha256 -ne $privateDecisionHash) {
            throw "M8_PRIVATE_DECISION_HASH_MISMATCH"
        }
        if (-not [bool]$safe.private_decision_record_persisted_under_runtime) {
            throw "M8_PRIVATE_DECISION_RUNTIME_MARKER_FALSE"
        }
        $resolvedPrivate = (Resolve-Path -LiteralPath $M8PrivateDecisionPath).Path
        $resolvedRuntime = (Resolve-Path -LiteralPath $RuntimeDir).Path
        if (-not $resolvedPrivate.StartsWith(
            $resolvedRuntime + [System.IO.Path]::DirectorySeparatorChar,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            throw "M8_PRIVATE_DECISION_OUTSIDE_RUNTIME"
        }

        $receipt.decision_count = 5
        $receipt.approved_coverage_count = $approved
        $receipt.rejected_plan_count = $rejected
        $receipt.request_replan_count = $replans
        $receipt.coverage_gate_clear_count = $gateClear
        $receipt.decision_summary = $decisionSummary
        $receipt.external_write_count = 0
        $receipt.materialization_authority = $false
        $receipt.coverage_review_decision_authority = $true
        $receipt.safe_report_sha256 = (
            Get-FileHash -LiteralPath $M8SafeReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.private_decision_record_sha256 = $privateDecisionHash
        $receipt.steps += New-Step `
            -Name "m8_explicit_coverage_decisions" `
            -Passed $true `
            -Detail "5/5 explicit local decisions captured; approved=$approved rejected=$rejected replan=$replans; external_write_count=0; materialization_authority=false"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M8_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M8_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "M8 explicit coverage-review decisions captured locally. Coverage authority is bound only to the exact five M7 opportunity/spec/plan identities; no live HH call, materialization authority or external write occurred."
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "Receipt: $ReceiptPath"
        Write-Host "Safe decision report: $M8SafeReportPath"
        Write-Host "Private decision record (local only): $M8PrivateDecisionPath"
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
