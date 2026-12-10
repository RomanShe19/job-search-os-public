param(
    [ValidateSet("Baseline", "Validate")]
    [string]$Mode = "Baseline",
    [string]$Store = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ToolRoot = Split-Path -Parent $PSScriptRoot
$SourceRoot = Join-Path $ToolRoot "src"

py -3.11 -c "import sys; assert sys.version_info[:2] == (3, 11)"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.11 is required."
}

$env:PYTHONPATH = $SourceRoot

$RunnerArgs = @(
    "-3.11",
    "-m",
    "hh_retrieval.phase18_acceptance",
    $Mode.ToLowerInvariant()
)

if ($Store) {
    $RunnerArgs += @("--store", $Store)
}

& py @RunnerArgs
$ExitCode = $LASTEXITCODE
if ($ExitCode -ne 0) {
    Write-Error "Phase18/19 G2 acceptance stopped fail-closed. Review the final safe JSON line."
}
exit $ExitCode
