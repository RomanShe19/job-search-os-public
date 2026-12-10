param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Run
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Run) {
    throw "EXPLICIT_PHASE4_READ_MODEL_ACCEPTANCE_RUN_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$AvitoRuntime = Join-Path $QualityRoot ".runtime\avito_br"
$SberRuntime = Join-Path $QualityRoot ".runtime\sber_br"

function Assert-LastExitCode {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Step
    )
    if ($LASTEXITCODE -ne 0) {
        throw ($Step + " failed with exit code " + $LASTEXITCODE)
    }
}

$headLines = & git -C $RepoRoot rev-parse HEAD 2>&1
Assert-LastExitCode -Step "git rev-parse HEAD"
$Head = ($headLines -join "").Trim()
if ($Head -ne $ExpectedHead) {
    throw ("WRONG_HEAD expected=" + $ExpectedHead + " actual=" + $Head)
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status preflight"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY before Phase 4 read-model acceptance: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $AvitoRuntime,
    $SberRuntime
)) {
    if (-not (Test-Path -LiteralPath $requiredFile)) {
        throw ("MISSING_REQUIRED_PATH " + $requiredFile)
    }
}

Push-Location $QualityRoot
try {
    # One material read-layer boundary: cheap static checks first.
    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"

    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"

    & $PythonExe -m pytest -q `
        tests/test_corporate_source_health_read_model.py `
        tests/test_program_milestone_p.py `
        tests/test_avito_generation_revalidation.py `
        tests/test_sber_generation_revalidation.py
    Assert-LastExitCode -Step "targeted Phase 4 pytest"

    # One full regression suite at the Phase-4 topology/value acceptance boundary.
    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "full pytest"

    # Live local projection is read-only. It reads accepted runtime evidence and emits
    # one derived JSON view; it cannot mutate SOURCE_SWEEP_LOG or application owners.
    $readModelOutput = & $PythonExe -m jobsync_quality.corporate_source_health_read_model `
        --repo-root $RepoRoot `
        --avito-br-runtime-root $AvitoRuntime `
        --sber-br-runtime-root $SberRuntime 2>&1
    $readModelExitCode = $LASTEXITCODE
    $readModelOutput | ForEach-Object { Write-Output $_ }
    if ($readModelExitCode -ne 0) {
        throw ("Phase 4 read model failed with exit code " + $readModelExitCode)
    }

    $jsonLine = ($readModelOutput | Select-Object -Last 1)
    $projection = $jsonLine | ConvertFrom-Json
    if ($projection.state -ne "PASS_PHASE4_CORPORATE_SOURCE_HEALTH_READ_MODEL") {
        throw ("Unexpected Phase 4 state: " + $projection.state)
    }
    if ($projection.read_only -ne $true) {
        throw "Phase 4 projection is not read-only"
    }
    if ($projection.historical_program_verdict.state -ne "PASS_PRODUCTIONIZATION") {
        throw "Historical Milestone P verdict drifted"
    }
    if ($projection.authority_boundary.source_sweep_log_authority -ne $false) {
        throw "Phase 4 projection unexpectedly claims SOURCE_SWEEP_LOG authority"
    }
    if ($projection.authority_boundary.pipeline_authority -ne $false) {
        throw "Phase 4 projection unexpectedly claims Pipeline authority"
    }
    if ($projection.authority_boundary.application_log_authority -ne $false) {
        throw "Phase 4 projection unexpectedly claims ApplicationLog authority"
    }
    if ($projection.source_sweep_log_mutation_count -ne 0) {
        throw "Phase 4 projection reports SOURCE_SWEEP_LOG mutation"
    }
    if ($projection.pipeline_mutation_count -ne 0) {
        throw "Phase 4 projection reports Pipeline mutation"
    }
    if ($projection.application_log_mutation_count -ne 0) {
        throw "Phase 4 projection reports ApplicationLog mutation"
    }
    if ($projection.employer_site_write_count -ne 0) {
        throw "Phase 4 projection reports employer-site write"
    }
    if ($projection.external_write_count -ne 0) {
        throw "Phase 4 projection reports external write"
    }

    $yandex = @($projection.sources | Where-Object { $_.source_id -eq "corp-yandex" })
    if ($yandex.Count -ne 1) {
        throw "Phase 4 projection must contain exactly one Yandex source"
    }
    if ($yandex[0].automated_batch_coverage_authority -ne $false) {
        throw "Phase 4 projection unexpectedly elevates Yandex coverage authority"
    }
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after Phase 4 read-model acceptance: " + $status)
}
