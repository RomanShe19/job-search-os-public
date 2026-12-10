[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$PreflightSafeReport,
    [int]$TimeoutSeconds = 45
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$Runtime = Join-Path $PackageRoot ".runtime"

$M47SafeName = "m47_scoped_editor_source_correlation_safe_report.json"
$M47PrivateName = "m47_scoped_editor_source_correlation.local.json"
$ExpectedM47SafeSha256 = "19c882f78611ece8cfef9910e2ab283e9e066ccf20622a9b6eb9f5dfe52388a2"
$ExpectedM47PrivateSha256 = "381315458bf3d43ef6916b653cd751470cad57337a1836025583556cbb6ac763"

$SafeOutput = Join-Path $Runtime "m49_current_membership_preserve_identity_safe_report.json"
$PrivateOutput = Join-Path $Runtime "m49_current_membership_preserve_identity.local.json"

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
    foreach ($line in @($worktreeText -split "`n")) {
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
    throw ("M49_ACCEPTED_ARTIFACT_NOT_FOUND:" + $FileName)
}

$PreflightPath = (Resolve-Path -LiteralPath $PreflightSafeReport).Path
$Preflight = Get-Content -LiteralPath $PreflightPath -Raw -Encoding UTF8 | ConvertFrom-Json
if (
    $Preflight.state -ne "PASS" -or
    $Preflight.source_contract_ref -ne "m49-direct-worker-v1" -or
    $Preflight.semantic_subject -ne "31fabaa0eff85a49fc769d3afe6c6941cacdc39f" -or
    [int]$Preflight.direct_session_start_count -ne 1 -or
    [int]$Preflight.authenticated_get_count -lt 1 -or
    [bool]$Preflight.worker_session_ready -ne $true -or
    [bool]$Preflight.allowlist_validation_active -ne $true -or
    [bool]$Preflight.extension_lifecycle_page_dependency -or
    [bool]$Preflight.webdriver_dependency -or
    [bool]$Preflight.cdp_dependency -or
    [int]$Preflight.external_write_count -ne 0 -or
    [int]$Preflight.pipeline_write_count -ne 0 -or
    [int]$Preflight.hh_mutation_count -ne 0 -or
    [bool]$Preflight.materialization_authority -or
    [bool]$Preflight.mutation_authority
) {
    Write-Host "A48_A2_M49_PREFLIGHT_NOT_ACCEPTED"
    exit 2
}

foreach ($HashName in @(
    "source_attestation_sha256",
    "runtime_attestation_sha256",
    "browser_identity_sha256"
)) {
    $HashValue = [string]$Preflight.$HashName
    if ($HashValue -notmatch "^[0-9a-fA-F]{64}$") {
        Write-Host ("A48_A2_M49_PREFLIGHT_HASH_INVALID:" + $HashName)
        exit 2
    }
}

$PythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction SilentlyContinue)
if ($PythonCommand.Count -lt 1) {
    Write-Host "A48_A2_M49_PYTHON_MISSING"
    exit 2
}
$Python = $PythonCommand[0].Source

$roots = @(Get-CandidateRoots)
$M47Safe = Find-RuntimeArtifact -FileName $M47SafeName -ExpectedSha256 $ExpectedM47SafeSha256 -Roots $roots
$M47Private = Find-RuntimeArtifact -FileName $M47PrivateName -ExpectedSha256 $ExpectedM47PrivateSha256 -Roots $roots

New-Item -ItemType Directory -Force -Path $Runtime | Out-Null
Remove-Item -LiteralPath $SafeOutput -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $PrivateOutput -Force -ErrorAction SilentlyContinue

& $Python -m resume_adaptation.m49_current_membership_preserve_identity_cli `
    --m47-safe-report $M47Safe `
    --m47-private $M47Private `
    --safe-output $SafeOutput `
    --private-output $PrivateOutput `
    --preflight-source-attestation-sha256 ([string]$Preflight.source_attestation_sha256) `
    --preflight-runtime-attestation-sha256 ([string]$Preflight.runtime_attestation_sha256) `
    --preflight-browser-identity-sha256 ([string]$Preflight.browser_identity_sha256) `
    --timeout $TimeoutSeconds

$ProbeExit = $LASTEXITCODE
if ($ProbeExit -ne 0) {
    if (Test-Path -LiteralPath $SafeOutput -PathType Leaf) {
        Get-Content -LiteralPath $SafeOutput -Raw -Encoding UTF8 | Write-Host
    }
    Write-Host ("A48_A2_M49_STOPPED_SAFE:" + $ProbeExit)
    exit $ProbeExit
}

$Safe = Get-Content -LiteralPath $SafeOutput -Raw -Encoding UTF8 | ConvertFrom-Json
$result = [ordered]@{
    schema_version = 1
    state = [string]$Safe.state
    safe_report_sha256 = Get-FileSha256Lower -Path $SafeOutput
    private_packet_sha256 = Get-FileSha256Lower -Path $PrivateOutput
    authenticated_get_count = [int]$Safe.authenticated_get_count
    transport_authenticated_get_count = [int]$Safe.transport_authenticated_get_count
    transport_direct_session_start_count = [int]$Safe.transport_direct_session_start_count
    transport_control_poll_count = [int]$Safe.transport_control_poll_count
    cross_resume_detail_get_count = [int]$Safe.m49_cross_resume_detail_get_count
    item_editor_get_budget = [int]$Safe.m49_item_editor_get_budget
    membership_evidence_kind = [string]$Safe.m49_membership_evidence_kind
    native_content_identity_ready_count = [int]$Safe.native_content_identity_ready_count
    experience_membership_ready = [bool]$Safe.experience_membership_ready
    primary_education_membership_ready = [bool]$Safe.primary_education_membership_ready
    certificate_identity_ready = [bool]$Safe.certificate_identity_ready
    auxiliary_preserve_identity_ready = [bool]$Safe.auxiliary_preserve_identity_ready
    remaining_stage2_blockers = @($Safe.remaining_stage2_blockers)
    external_write_count = [int]$Safe.external_write_count
    pipeline_write_count = [int]$Safe.pipeline_write_count
    hh_mutation_count = [int]$Safe.hh_mutation_count
    materialization_authority = [bool]$Safe.materialization_authority
    mutation_authority = [bool]$Safe.mutation_authority
}
Write-Host ($result | ConvertTo-Json -Compress -Depth 10)

if ([bool]$Safe.experience_membership_ready -ne $true) {
    Write-Host "A48_A2_M49_EXPERIENCE_NOT_READY"
    exit 3
}

Write-Host "A48_A2_M49_PASS"
exit 0
