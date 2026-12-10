param(
    [Parameter(Mandatory = $true)]
    [string]$ExpectedHead
)

$ErrorActionPreference = "Stop"

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)]
        [scriptblock]$Command,
        [Parameter(Mandatory = $true)]
        [string]$Label
    )

    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Label failed with exit code $LASTEXITCODE"
    }
}

$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\..\.."))
$package = [IO.Path]::GetFullPath((Join-Path $repo "tools\hh_retrieval"))
$actual = (git -C $repo rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0) {
    throw "git rev-parse failed"
}
if ($actual -ne $ExpectedHead) {
    throw "HEAD mismatch: expected $ExpectedHead, got $actual"
}

$tracked = git -C $repo status --porcelain --untracked-files=no
if ($LASTEXITCODE -ne 0) {
    throw "git status failed"
}
if ($tracked) {
    throw "Tracked working tree is dirty"
}

Set-Location $package
$env:PYTHONPATH = [IO.Path]::GetFullPath((Join-Path $package "src"))

Write-Host "=== COMPILE ==="
Invoke-Checked -Label "compileall" -Command {
    python -m compileall -q src tests scripts
}

Write-Host "=== TARGETED TESTS ==="
Invoke-Checked -Label "targeted pytest" -Command {
    python -m pytest `
        tests/test_pipeline_refresh.py `
        tests/test_qualification_config.py `
        tests/test_process_cli.py `
        tests/test_process_progress_cli_wiring.py `
        tests/test_process_failure_recovery.py `
        tests/test_qualification_inputs.py
}

Write-Host "=== FULL PYTEST ==="
Invoke-Checked -Label "full pytest" -Command {
    python -m pytest
}

Write-Host "=== RUFF ==="
Invoke-Checked -Label "ruff" -Command {
    python -m ruff check .
}

Write-Host ""
Write-Host "==== PIPELINE FRESHNESS LOCAL RELEASE GATE PASS ===="
Write-Host "Exact head: $actual"
