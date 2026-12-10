param(
    [switch]$AllowRecovery
)

$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
$hh = Join-Path $repoRoot "hh.ps1"
if (-not (Test-Path -LiteralPath $hh -PathType Leaf)) {
    throw "Root hh.ps1 was not found."
}
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw "LOCALAPPDATA is required for the Windows live acceptance smoke."
}
$runtimeRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA "JobSearchOS\hh_operator"))

function Invoke-HhJson {
    param(
        [string[]]$Arguments,
        [int[]]$AllowedExitCodes
    )

    $lines = & $hh @Arguments 2>&1
    $exitCode = $LASTEXITCODE
    $text = (($lines | Out-String).Trim())
    if ($AllowedExitCodes -notcontains $exitCode) {
        throw "HH Operator command failed closed with exit code $exitCode."
    }
    try {
        # Keep this compatible with Windows PowerShell 5.1. ConvertFrom-Json there
        # does not support the -Depth parameter available in newer PowerShell.
        return $text | ConvertFrom-Json
    } catch {
        throw "HH Operator did not return valid machine JSON."
    }
}

function Assert-SafeObject {
    param([object]$Value)

    $forbidden = @(
        "cookie", "cookies", "authorization", "auth_headers", "headers",
        "raw_html", "authenticated_html", "session_secret", "ssr"
    )
    if ($null -eq $Value) {
        return
    }
    if ($Value -is [string] -or $Value -is [ValueType]) {
        return
    }
    if ($Value -is [System.Collections.IDictionary]) {
        foreach ($key in $Value.Keys) {
            if ($forbidden -contains ([string]$key).ToLowerInvariant()) {
                throw "CandidateBatch contains a forbidden runtime/auth field."
            }
            Assert-SafeObject $Value[$key]
        }
        return
    }
    if ($Value -is [System.Collections.IEnumerable]) {
        foreach ($item in $Value) {
            Assert-SafeObject $item
        }
        return
    }
    foreach ($property in $Value.PSObject.Properties) {
        if ($forbidden -contains $property.Name.ToLowerInvariant()) {
            throw "CandidateBatch contains a forbidden runtime/auth field."
        }
        Assert-SafeObject $property.Value
    }
}

$statusBefore = Invoke-HhJson -Arguments @("status", "--json") -AllowedExitCodes @(0, 2, 3)
if ($statusBefore.state -in @("BOOTSTRAP_REQUIRED", "RECOVERY_REQUIRED")) {
    if (-not $AllowRecovery) {
        throw "Explicit recovery is required. Re-run this exact smoke command with -AllowRecovery."
    }
    $recovery = Invoke-HhJson -Arguments @("recover", "--json") -AllowedExitCodes @(0)
    if ($recovery.state -ne "BASELINE_ESTABLISHED") {
        throw "Recovery did not establish a trusted baseline."
    }
    if ($null -ne $recovery.candidate_batch_ref) {
        throw "Recovery emitted an unexpected CandidateBatch."
    }
} elseif ($statusBefore.state -notin @("READY", "RUNNING")) {
    throw "HH Operator status is fail-closed; live smoke will not start network retrieval."
}

$result = Invoke-HhJson -Arguments @("run", "--json") -AllowedExitCodes @(0)
if ($result.state -notin @("RESULTS_READY", "NO_CHANGES")) {
    throw "ROUTINE did not complete successfully."
}

$ready = [int]$result.counts.ready
if ($ready -eq 0) {
    if ($result.state -ne "NO_CHANGES") {
        throw "Zero-delta ROUTINE returned an inconsistent state."
    }
    if ($null -ne $result.candidate_batch_ref -or $null -ne $result.output_digest) {
        throw "Zero-delta ROUTINE emitted an unexpected CandidateBatch reference or digest."
    }
} else {
    if ([string]::IsNullOrWhiteSpace([string]$result.candidate_batch_ref)) {
        throw "ROUTINE returned vacancies without a CandidateBatch reference."
    }
    $relative = ([string]$result.candidate_batch_ref).Replace('/', [IO.Path]::DirectorySeparatorChar)
    $candidatePath = [IO.Path]::GetFullPath((Join-Path $runtimeRoot $relative))
    $rootPrefix = $runtimeRoot.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
    if (-not $candidatePath.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "CandidateBatch path escapes the user-local runtime root."
    }
    if (-not (Test-Path -LiteralPath $candidatePath -PathType Leaf)) {
        throw "CandidateBatch artifact is missing."
    }
    $actualDigest = "sha256:" + (Get-FileHash -LiteralPath $candidatePath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualDigest -ne [string]$result.output_digest) {
        throw "CandidateBatch digest read-back failed."
    }
    $rows = @(Get-Content -LiteralPath $candidatePath -Encoding UTF8 | Where-Object { $_.Trim().Length -gt 0 })
    if ($rows.Count -ne $ready) {
        throw "CandidateBatch row count differs from ROUTINE ready count."
    }
    $ids = @{}
    foreach ($line in $rows) {
        $item = $line | ConvertFrom-Json
        Assert-SafeObject $item
        if ($item.disposition -notin @("NEW", "CHANGED")) {
            throw "CandidateBatch contains a non-actionable disposition."
        }
        if ($null -ne $item.candidate.full_jd -or $null -ne $item.candidate.full_jd_source_kind) {
            throw "CandidateBatch contains unexpected full-JD evidence."
        }
        $vacancyId = [string]$item.candidate.vacancy_id
        if ([string]::IsNullOrWhiteSpace($vacancyId) -or $ids.ContainsKey($vacancyId)) {
            throw "CandidateBatch vacancy identities are invalid or duplicated."
        }
        $ids[$vacancyId] = $true
    }
}

$statusAfter = Invoke-HhJson -Arguments @("status", "--json") -AllowedExitCodes @(0)
if ($statusAfter.state -ne "READY") {
    throw "Post-run status is not READY."
}

$safeReport = [ordered]@{
    state = "HH_OPERATOR_MVPA_LIVE_SMOKE_PASS"
    operation_id = $result.operation_id
    retrieval_run_id = $result.retrieval_run_id
    new = [int]$result.counts.new
    changed = [int]$result.counts.changed
    ready = $ready
    candidate_batch_ref = $result.candidate_batch_ref
    output_digest = $result.output_digest
    active_epoch_id = $statusAfter.active_epoch_id
    post_run_state = $statusAfter.state
}
$safeReport | ConvertTo-Json -Compress
