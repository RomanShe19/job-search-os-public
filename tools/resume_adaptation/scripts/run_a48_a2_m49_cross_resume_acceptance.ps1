[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ExpectedHead,
    [string]$PreflightSafeReport = (Join-Path (Join-Path $env:USERPROFILE ".runtime") "m49_preflight_safe.json"),
    [int]$TimeoutSeconds = 45
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$Runner = Join-Path $PSScriptRoot "run_a48_a2_m49_experience_evidence.ps1"
$SafeOutput = Join-Path (Join-Path $PackageRoot ".runtime") "m49_current_membership_preserve_identity_safe_report.json"

function Get-OptionalPropertyValue {
    param(
        [Parameter(Mandatory = $true)][object]$Object,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][object]$Default
    )
    $Property = $Object.PSObject.Properties[$Name]
    if ($null -eq $Property) {
        return $Default
    }
    return $Property.Value
}

$HeadOutput = @(& git -C $RepoRoot rev-parse HEAD 2>&1)
if ($LASTEXITCODE -ne 0) {
    Write-Host "A48_A2_M49_ACCEPTANCE_GIT_HEAD_FAILED"
    exit 2
}
$Head = (($HeadOutput | ForEach-Object { [string]$_ }) -join "`n").Trim()
if ($Head -ne $ExpectedHead) {
    Write-Host ("A48_A2_M49_ACCEPTANCE_HEAD_MISMATCH expected=" + $ExpectedHead + " actual=" + $Head)
    exit 2
}

if (-not (Test-Path -LiteralPath $PreflightSafeReport -PathType Leaf)) {
    Write-Host ("A48_A2_M49_ACCEPTANCE_PREFLIGHT_MISSING:" + $PreflightSafeReport)
    exit 2
}

$PythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction SilentlyContinue)
if ($PythonCommand.Count -lt 1) {
    Write-Host "A48_A2_M49_ACCEPTANCE_PYTHON_MISSING"
    exit 2
}
$Python = $PythonCommand[0].Source

Push-Location $PackageRoot
try {
    & $Python -m compileall -q src tests
    if ($LASTEXITCODE -ne 0) {
        Write-Host "A48_A2_M49_ACCEPTANCE_COMPILE_FAILED"
        exit $LASTEXITCODE
    }

    & $Python -m pytest -q
    if ($LASTEXITCODE -ne 0) {
        Write-Host "A48_A2_M49_ACCEPTANCE_PYTEST_FAILED"
        exit $LASTEXITCODE
    }

    & $Python -m ruff check .
    if ($LASTEXITCODE -ne 0) {
        Write-Host "A48_A2_M49_ACCEPTANCE_RUFF_FAILED"
        exit $LASTEXITCODE
    }
} finally {
    Pop-Location
}

Write-Host "A48_A2_M49_CODE_GATES_PASS"

& powershell.exe `
    -NoProfile `
    -ExecutionPolicy Bypass `
    -File $Runner `
    -PreflightSafeReport $PreflightSafeReport `
    -TimeoutSeconds $TimeoutSeconds
$ProbeExit = $LASTEXITCODE

if (Test-Path -LiteralPath $SafeOutput -PathType Leaf) {
    $Safe = Get-Content -LiteralPath $SafeOutput -Raw -Encoding UTF8 | ConvertFrom-Json
    $Result = [ordered]@{
        schema_version = 1
        state = [string](Get-OptionalPropertyValue -Object $Safe -Name "state" -Default "UNKNOWN")
        head_sha = $Head
        authenticated_get_count = [int](Get-OptionalPropertyValue -Object $Safe -Name "authenticated_get_count" -Default 0)
        transport_authenticated_get_count = [int](Get-OptionalPropertyValue -Object $Safe -Name "transport_authenticated_get_count" -Default 0)
        cross_resume_detail_get_count = [int](Get-OptionalPropertyValue -Object $Safe -Name "m49_cross_resume_detail_get_count" -Default 0)
        item_editor_get_budget = [int](Get-OptionalPropertyValue -Object $Safe -Name "m49_item_editor_get_budget" -Default 0)
        membership_evidence_kind = [string](Get-OptionalPropertyValue -Object $Safe -Name "m49_membership_evidence_kind" -Default "")
        experience_membership_ready = [bool](Get-OptionalPropertyValue -Object $Safe -Name "experience_membership_ready" -Default $false)
        primary_education_membership_ready = [bool](Get-OptionalPropertyValue -Object $Safe -Name "primary_education_membership_ready" -Default $false)
        certificate_identity_ready = [bool](Get-OptionalPropertyValue -Object $Safe -Name "certificate_identity_ready" -Default $false)
        auxiliary_preserve_identity_ready = [bool](Get-OptionalPropertyValue -Object $Safe -Name "auxiliary_preserve_identity_ready" -Default $false)
        remaining_stage2_blockers = @(Get-OptionalPropertyValue -Object $Safe -Name "remaining_stage2_blockers" -Default @())
        external_write_count = [int](Get-OptionalPropertyValue -Object $Safe -Name "external_write_count" -Default 0)
        pipeline_write_count = [int](Get-OptionalPropertyValue -Object $Safe -Name "pipeline_write_count" -Default 0)
        hh_mutation_count = [int](Get-OptionalPropertyValue -Object $Safe -Name "hh_mutation_count" -Default 0)
        materialization_authority = [bool](Get-OptionalPropertyValue -Object $Safe -Name "materialization_authority" -Default $false)
        mutation_authority = [bool](Get-OptionalPropertyValue -Object $Safe -Name "mutation_authority" -Default $false)
        error = [string](Get-OptionalPropertyValue -Object $Safe -Name "error" -Default "")
        probe_exit_code = $ProbeExit
    }
    Write-Host "A48_A2_M49_ACCEPTANCE_RESULT"
    Write-Host ($Result | ConvertTo-Json -Compress -Depth 10)
}

exit $ProbeExit
