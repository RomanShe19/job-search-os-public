param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [switch]$Run
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

if (-not $Run) {
    throw "EXPLICIT_AVITO_SBER_MILESTONE_P_RUN_REQUIRED"
}

$QualityRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $QualityRoot "..\..")).Path
$PythonExe = Join-Path $QualityRoot ".venv\Scripts\python.exe"
$RuffExe = Join-Path $QualityRoot ".venv\Scripts\ruff.exe"
$AvitoRuntime = Join-Path $QualityRoot ".runtime\avito_br"
$AvitoReadinessAnchor = Join-Path $QualityRoot `
    "fixtures\avito_v3_generation1_sweep_start_readiness_anchor_v1.json"
$AvitoBasis = Join-Path $QualityRoot "fixtures\avito_br_candidate_basis_v3.json"
$AvitoRefreshIntent = Join-Path $QualityRoot "fixtures\avito_candidate_refresh_intent.json"
$SberRuntime = Join-Path $QualityRoot ".runtime\sber_br"
$SberContract = Join-Path $QualityRoot `
    "fixtures\sber_gate_br_production_bundle_contract_v1.json"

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
    throw ("TRACKED_WORKTREE_DIRTY before Milestone P block: " + $status)
}

foreach ($requiredFile in @(
    $PythonExe,
    $RuffExe,
    $AvitoReadinessAnchor,
    $AvitoBasis,
    $AvitoRefreshIntent,
    $SberContract
)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw ("MISSING_REQUIRED_FILE " + $requiredFile)
    }
}

Push-Location $QualityRoot
try {
    # Cheap failures first; the user should not spend network time on static defects.
    & $RuffExe check .
    Assert-LastExitCode -Step "ruff"

    & $PythonExe -m compileall -q jobsync_quality tests
    Assert-LastExitCode -Step "compileall"

    & $PythonExe -m pytest -q `
        tests/test_avito_generation_revalidation.py `
        tests/test_sber_generation_revalidation.py `
        tests/test_program_milestone_p.py `
        tests/test_avito_source_closeout.py `
        tests/test_sber_generation_bundle.py `
        tests/test_sber_production_wave.py
    Assert-LastExitCode -Step "targeted Milestone P pytest"

    # One full regression suite at this program-level trust boundary.
    & $PythonExe -m pytest -q
    Assert-LastExitCode -Step "full pytest"

    # Fresh generation-scoped Avito revalidation. Read-only network evidence only;
    # no delivery, consumer, SOURCE_SWEEP_LOG, Pipeline or ApplicationLog mutation.
    # A transport timeout gets one fresh immutable revalidation sequence. Route-level
    # max_retries remains zero; the failed sequence stays durable and superseded.
    $avitoOutput = & $PythonExe -m jobsync_quality.avito_generation_revalidation `
        --repo-root $RepoRoot `
        --br-runtime-root $AvitoRuntime `
        --readiness-anchor $AvitoReadinessAnchor `
        --basis $AvitoBasis `
        --refresh-intent $AvitoRefreshIntent `
        --run-network 2>&1
    $avitoExitCode = $LASTEXITCODE
    $avitoOutput | ForEach-Object { Write-Output $_ }
    if ($avitoExitCode -ne 0) {
        $avitoText = ($avitoOutput -join "`n")
        if ($avitoText -notmatch "(?i)timed out") {
            throw ("Avito generation revalidation failed with exit code " + $avitoExitCode)
        }
        Write-Host "Avito revalidation timed out; retrying once as a new immutable sequence."
        Start-Sleep -Seconds 5
        & $PythonExe -m jobsync_quality.avito_generation_revalidation `
            --repo-root $RepoRoot `
            --br-runtime-root $AvitoRuntime `
            --readiness-anchor $AvitoReadinessAnchor `
            --basis $AvitoBasis `
            --refresh-intent $AvitoRefreshIntent `
            --run-network
        Assert-LastExitCode -Step "Avito generation revalidation retry"
    }

    # Fresh Sber generation-scoped revalidation keeps simultaneous trust independent
    # from the original candidate seed clock used by the production acceptance run.
    # As with Avito, one timeout may start one new immutable revalidation sequence.
    $sberOutput = & $PythonExe -m jobsync_quality.sber_generation_revalidation `
        --repo-root $RepoRoot `
        --br-runtime-root $SberRuntime `
        --contract $SberContract `
        --run-network 2>&1
    $sberExitCode = $LASTEXITCODE
    $sberOutput | ForEach-Object { Write-Output $_ }
    if ($sberExitCode -ne 0) {
        $sberText = ($sberOutput -join "`n")
        if ($sberText -notmatch "(?i)timed out") {
            throw ("Sber generation revalidation failed with exit code " + $sberExitCode)
        }
        Write-Host "Sber revalidation timed out; retrying once as a new immutable sequence."
        Start-Sleep -Seconds 5
        & $PythonExe -m jobsync_quality.sber_generation_revalidation `
            --repo-root $RepoRoot `
            --br-runtime-root $SberRuntime `
            --contract $SberContract `
            --run-network
        Assert-LastExitCode -Step "Sber generation revalidation retry"
    }

    # Program receipt is historical/as-of acceptance. It does not mutate sourcing or
    # application owners and records Yandex honestly as pilot-only/manual fallback.
    & $PythonExe -m jobsync_quality.program_milestone_p `
        --repo-root $RepoRoot `
        --avito-br-runtime-root $AvitoRuntime `
        --sber-br-runtime-root $SberRuntime `
        --record
    Assert-LastExitCode -Step "Milestone P program acceptance"
}
finally {
    Pop-Location
}

$statusLines = & git -C $RepoRoot status --porcelain --untracked-files=no 2>&1
Assert-LastExitCode -Step "git status readback"
$status = ($statusLines -join "`n").Trim()
if ($status) {
    throw ("TRACKED_WORKTREE_DIRTY after Milestone P block: " + $status)
}
