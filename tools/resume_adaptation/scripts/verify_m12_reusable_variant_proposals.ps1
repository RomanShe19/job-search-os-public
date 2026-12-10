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
$ReceiptPath = Join-Path $RuntimeDir "m12_reusable_variant_proposals_exact_head_receipt.json"
$ReportPath = Join-Path $RuntimeDir "m12_reusable_variant_proposals_report.json"
$M11ReceiptPath = Join-Path $RuntimeDir "m11_effective_readiness_exact_head_receipt.json"
$M11ReportPath = Join-Path $RuntimeDir "m11_effective_readiness_report.json"
$M11Runner = Join-Path $PSScriptRoot "verify_m11_effective_readiness.ps1"
$RepositoryName = "RomanShe19/job-search-os"
$ExpectedM11ReportSha256 = "d992e6db2b5636b70fbf1368d81c52014def01765f3f61b71d5951f7a6abb548"
$ExpectedM1ReportSha256 = "427ac0fa6028be427fc2088430fc78996110742730708ea9b0d072a86707851d"

if ([string]::IsNullOrWhiteSpace($M1ReportPath)) {
    $M1ReportPath = Join-Path $RuntimeDir "p1-dry-run-v5.json"
}
if ([string]::IsNullOrWhiteSpace($P1InputPath)) {
    $P1InputPath = Join-Path $env:LOCALAPPDATA "JobSearchOS\resume-adaptation-eval\p1-input-2026-09-10.json"
}
if ([string]::IsNullOrWhiteSpace($VerificationRoot)) {
    $VerificationRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\hh_verification"
}
if ([string]::IsNullOrWhiteSpace($M8SafeReportPath)) {
    $M8SafeReportPath = Join-Path $RuntimeDir "m8_coverage_decisions_safe_report.json"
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
    $json = $Receipt | ConvertTo-Json -Depth 14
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

function Invoke-M11Runner {
    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $M11Runner,
        "-M1ReportPath", $M1ReportPath,
        "-P1InputPath", $P1InputPath,
        "-VerificationRoot", $VerificationRoot,
        "-M8SafeReportPath", $M8SafeReportPath
    )
    $process = Start-Process `
        -FilePath "powershell.exe" `
        -ArgumentList $arguments `
        -Wait `
        -PassThru `
        -NoNewWindow
    if ($process.ExitCode -ne 0) {
        throw "M12_M11_REGRESSION_GATE_FAILED:$($process.ExitCode)"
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
        m11_regression_state = $null
        source_m11_report_sha256 = $null
        source_m1_report_sha256 = $null
        effective_candidate_count = $null
        grouped_opportunity_count = $null
        reuse_group_count = $null
        singleton_group_count = $null
        repeated_group_count = $null
        repeated_member_count = $null
        human_review_candidate_group_count = $null
        human_review_candidate_member_count = $null
        blocked_repeated_group_count = $null
        reusable_variant_approved_count = $null
        report_sha256 = $null
        external_write_count = $null
        materialization_authority = $false
        human_variant_approval_authority = $false
        steps = @()
        note = "M12 groups exact effective plan signatures only; no VariantSpec approval, live HH call, external write or materialization authority is created."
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
            throw "M12_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M12_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M12_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        Invoke-M11Runner
        foreach ($path in @($M11ReceiptPath, $M11ReportPath, $M1ReportPath)) {
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
                throw "M12_REQUIRED_ARTIFACT_MISSING:$path"
            }
        }

        $m11Receipt = Get-Content -LiteralPath $M11ReceiptPath -Raw | ConvertFrom-Json
        if (
            $m11Receipt.state -ne "PASS" -or
            $m11Receipt.head_sha -ne $headSha -or
            -not [bool]$m11Receipt.worktree_clean -or
            $m11Receipt.m10_regression_state -ne "PASS" -or
            [int]$m11Receipt.effective_candidate_count -ne 39 -or
            [int]$m11Receipt.semantic_identity_proven_count -ne 39 -or
            [int]$m11Receipt.coverage_gate_clear_count -ne 39 -or
            [int]$m11Receipt.source_projection_ready_count -ne 39 -or
            [int]$m11Receipt.current_freshness_ready_count -ne 0 -or
            [int]$m11Receipt.native_content_identity_ready_count -ne 0 -or
            [int]$m11Receipt.inventory_version_identity_ready_count -ne 0 -or
            [int]$m11Receipt.materialization_ready_count -ne 0 -or
            [int]$m11Receipt.external_write_count -ne 0 -or
            [bool]$m11Receipt.materialization_authority
        ) {
            throw "M12_M11_RECEIPT_INVALID"
        }

        $actualM11Hash = (
            Get-FileHash -LiteralPath $M11ReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        if ($actualM11Hash -ne $ExpectedM11ReportSha256) {
            throw "M12_ACCEPTED_M11_REPORT_HASH_MISMATCH:$actualM11Hash"
        }
        if ([string]$m11Receipt.report_sha256 -ne $ExpectedM11ReportSha256) {
            throw "M12_M11_RECEIPT_REPORT_HASH_MISMATCH"
        }
        $actualM1Hash = (
            Get-FileHash -LiteralPath $M1ReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        if ($actualM1Hash -ne $ExpectedM1ReportSha256) {
            throw "M12_ACCEPTED_M1_REPORT_HASH_MISMATCH:$actualM1Hash"
        }

        $receipt.m11_regression_state = "PASS"
        $receipt.source_m11_report_sha256 = $actualM11Hash
        $receipt.source_m1_report_sha256 = $actualM1Hash
        $receipt.steps += New-Step `
            -Name "m11_exact_head_regression" `
            -Passed $true `
            -Detail "M11 + M10 + M9 + M7 + M6 + M5 + M3 + M2 + M1 exact-head regression PASS; accepted M11 and M1 report hashes matched; no M4/live HH"

        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "M12_EXACT_HEAD_VENV_MISSING"
        }

        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $venvPython -m resume_adaptation.reusable_variant_proposal_cli `
            $M11ReportPath `
            $M1ReportPath `
            --expected-m11-report-sha256 $ExpectedM11ReportSha256 `
            --expected-m1-report-sha256 $ExpectedM1ReportSha256 `
            --output $ReportPath
        if ($LASTEXITCODE -ne 0) {
            throw "M12_REUSABLE_VARIANT_PROPOSAL_CLI_FAILED:$LASTEXITCODE"
        }
        if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
            throw "M12_PROPOSAL_REPORT_MISSING"
        }

        $reportRaw = Get-Content -LiteralPath $ReportPath -Raw
        $report = $reportRaw | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "effective-reusable-variant-proposal-v1" -or
            $report.write_mode -ne "READ_ONLY" -or
            $report.authorization_state -ne "ZERO_WRITE_ONLY" -or
            [bool]$report.human_variant_approval_authority -or
            [int]$report.external_write_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [string]$report.source_m11_report_sha256 -ne $ExpectedM11ReportSha256 -or
            [string]$report.source_m1_report_sha256 -ne $ExpectedM1ReportSha256 -or
            [int]$report.effective_candidate_count -ne 39 -or
            [int]$report.grouped_opportunity_count -ne 39 -or
            [int]$report.reusable_variant_approved_count -ne 0 -or
            [int]$report.approved_variant_ref_count -ne 0
        ) {
            throw "M12_PROPOSAL_REPORT_INVALID"
        }

        $reuseGroupCount = [int]$report.reuse_group_count
        $singletonGroupCount = [int]$report.singleton_group_count
        $repeatedGroupCount = [int]$report.repeated_group_count
        $repeatedMemberCount = [int]$report.repeated_member_count
        $candidateGroupCount = [int]$report.human_review_candidate_group_count
        $candidateMemberCount = [int]$report.human_review_candidate_member_count
        $blockedRepeatedGroupCount = [int]$report.blocked_repeated_group_count
        if ($reuseGroupCount -lt 1 -or $reuseGroupCount -gt 39) {
            throw "M12_REUSE_GROUP_COUNT_INVALID:$reuseGroupCount"
        }
        if ($singletonGroupCount + $repeatedGroupCount -ne $reuseGroupCount) {
            throw "M12_GROUP_CLASSIFICATION_COUNT_MISMATCH"
        }
        if ($candidateGroupCount + $blockedRepeatedGroupCount -ne $repeatedGroupCount) {
            throw "M12_REPEATED_GROUP_CLASSIFICATION_MISMATCH"
        }
        if ($candidateGroupCount -gt $repeatedGroupCount) {
            throw "M12_CANDIDATE_GROUP_COUNT_INVALID"
        }
        if ($candidateMemberCount -gt $repeatedMemberCount) {
            throw "M12_CANDIDATE_MEMBER_COUNT_INVALID"
        }

        $groups = @($report.groups)
        if ($groups.Count -ne $reuseGroupCount) {
            throw "M12_GROUP_ARRAY_COUNT_INVALID:$($groups.Count)"
        }
        $seenGroups = @{}
        $seenOpportunities = @{}
        $memberTotal = 0
        foreach ($group in $groups) {
            $groupId = [string]$group.group_id
            $signature = [string]$group.effective_plan_signature
            if ($groupId -notmatch '^RVG-[0-9a-f]{16}$') {
                throw "M12_GROUP_ID_INVALID:$groupId"
            }
            if ($signature -notmatch '^[0-9a-f]{64}$') {
                throw "M12_GROUP_SIGNATURE_INVALID:$groupId"
            }
            if ($seenGroups.ContainsKey($groupId)) {
                throw "M12_DUPLICATE_GROUP_ID:$groupId"
            }
            $seenGroups[$groupId] = $true

            $members = @($group.opportunity_ids)
            $memberCount = [int]$group.member_count
            if ($memberCount -ne $members.Count -or $memberCount -lt 1) {
                throw "M12_GROUP_MEMBER_COUNT_INVALID:$groupId"
            }
            $memberTotal += $memberCount
            foreach ($opportunityIdRaw in $members) {
                $opportunityId = [string]$opportunityIdRaw
                if ([string]::IsNullOrWhiteSpace($opportunityId)) {
                    throw "M12_GROUP_OPPORTUNITY_EMPTY:$groupId"
                }
                if ($seenOpportunities.ContainsKey($opportunityId)) {
                    throw "M12_DUPLICATE_GROUP_MEMBERSHIP:$opportunityId"
                }
                $seenOpportunities[$opportunityId] = $true
            }

            if ([int]$group.coverage_gate_clear_count -ne $memberCount) {
                throw "M12_GROUP_COVERAGE_NOT_CLEAR:$groupId"
            }
            if ([bool]$group.reusable_variant_approved) {
                throw "M12_GROUP_APPROVAL_PREMATURE:$groupId"
            }
            if ($null -ne $group.approved_variant_ref) {
                throw "M12_GROUP_APPROVED_VARIANT_REF_PREMATURE:$groupId"
            }
            if ([int]$group.external_write_count -ne 0 -or [bool]$group.materialization_authority) {
                throw "M12_GROUP_AUTHORITY_INVALID:$groupId"
            }

            $eligible = [bool]$group.eligible_for_human_variant_review
            $repeated = [bool]$group.repeated_transform
            $blockers = @($group.blockers | ForEach-Object { [string]$_ })
            $proposalId = $group.proposal_id
            if ($eligible) {
                if (-not $repeated -or $blockers.Count -ne 0 -or -not [bool]$group.requires_human_approval) {
                    throw "M12_ELIGIBLE_GROUP_STATE_INVALID:$groupId"
                }
                if ([string]$proposalId -notmatch '^RVP-[0-9a-f]{16}$') {
                    throw "M12_PROPOSAL_ID_INVALID:$groupId"
                }
                if ([int]$group.material_or_unknown_gap_member_count -ne 0) {
                    throw "M12_ELIGIBLE_GROUP_HAS_BLOCKING_GAP:$groupId"
                }
            }
            else {
                if ($null -ne $proposalId -or [bool]$group.requires_human_approval) {
                    throw "M12_INELIGIBLE_GROUP_PROPOSAL_STATE_INVALID:$groupId"
                }
                if ($blockers.Count -eq 0) {
                    throw "M12_INELIGIBLE_GROUP_WITHOUT_BLOCKER:$groupId"
                }
                if (-not $repeated -and $blockers -notcontains "SINGLETON_TRANSFORMATION") {
                    throw "M12_SINGLETON_BLOCKER_MISSING:$groupId"
                }
            }
        }
        if ($memberTotal -ne 39 -or $seenOpportunities.Count -ne 39) {
            throw "M12_GROUP_MEMBERSHIP_TOTAL_INVALID:$memberTotal/$($seenOpportunities.Count)"
        }

        foreach ($forbidden in @(
            '"text"',
            '"rationale"',
            '"fact_refs"',
            '"requirement"',
            '"description"',
            '"material_gaps"',
            '"company_name"',
            '"vacancy_title"',
            '"hh_resume_id"',
            '"version_token"'
        )) {
            if ($reportRaw.Contains($forbidden)) {
                throw "M12_SAFE_REPORT_SCHEMA_LEAK:$forbidden"
            }
        }

        $receipt.effective_candidate_count = 39
        $receipt.grouped_opportunity_count = 39
        $receipt.reuse_group_count = $reuseGroupCount
        $receipt.singleton_group_count = $singletonGroupCount
        $receipt.repeated_group_count = $repeatedGroupCount
        $receipt.repeated_member_count = $repeatedMemberCount
        $receipt.human_review_candidate_group_count = $candidateGroupCount
        $receipt.human_review_candidate_member_count = $candidateMemberCount
        $receipt.blocked_repeated_group_count = $blockedRepeatedGroupCount
        $receipt.reusable_variant_approved_count = 0
        $receipt.external_write_count = 0
        $receipt.materialization_authority = $false
        $receipt.human_variant_approval_authority = $false
        $receipt.report_sha256 = (
            Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        $receipt.steps += New-Step `
            -Name "m12_reusable_variant_proposals" `
            -Passed $true `
            -Detail "39/39 effective opportunities grouped by exact plan signature; proposal eligibility classified conservatively; 0 reusable variants approved; external_write_count=0"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M12_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M12_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "M12 reusable-variant proposal grouping passed. Exact repeated transformations are classified for later human review only; no VariantSpec approval, materialization authority or external write was created."
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "Receipt: $ReceiptPath"
        Write-Host "Safe report: $ReportPath"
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
        Write-Error $receipt.note
        exit 2
    }
}
finally {
    Pop-Location
}
