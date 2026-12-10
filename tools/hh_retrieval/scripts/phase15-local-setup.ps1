param(
    [switch]$ReuseExistingSessionVault
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ToolRoot = Split-Path -Parent $PSScriptRoot
$RuntimeRoot = Join-Path $ToolRoot ".runtime"
$SourceRoot = Join-Path $ToolRoot "src"

$AcceptedInputDigest = "sha256:03a66c806c7d20785ddbd824104a3eeecff407d002fc6fd74e1ba61d51381444"
$AcceptedTargetCount = 483
$HistoryVacancyId = "134371566"

py -3.11 -c "import sys; assert sys.version_info[:2] == (3, 11)"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.11 is required."
}

$env:PYTHONPATH = $SourceRoot

$BootstrapArgs = @(
    "-3.11",
    "-m",
    "hh_retrieval.phase15_bootstrap",
    "--runtime-root", $RuntimeRoot,
    "--expected-input-digest", $AcceptedInputDigest,
    "--expected-target-count", [string]$AcceptedTargetCount,
    "--exclude-vacancy-id", $HistoryVacancyId
)

if ($ReuseExistingSessionVault) {
    $BootstrapArgs += "--reuse-existing-session-vault"
} else {
    $BootstrapArgs += "--replace-session-vault"
}

& py @BootstrapArgs
if ($LASTEXITCODE -ne 0) {
    throw "Phase 15 bootstrap failed safely."
}

& py -3.11 -m hh_retrieval.phase15 --preflight
if ($LASTEXITCODE -ne 0) {
    throw "Phase 15 zero-network preflight failed safely."
}

Write-Host "PHASE15_LOCAL_SETUP=PASS"
Write-Host "ACCEPTED_INPUT_DIGEST=$AcceptedInputDigest"
Write-Host "TARGET_COUNT=$AcceptedTargetCount"
Write-Host "NETWORK_REQUESTS_PERFORMED=0"
