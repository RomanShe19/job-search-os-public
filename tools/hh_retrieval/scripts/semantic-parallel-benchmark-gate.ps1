param(
    [Parameter(Mandatory = $true)]
    [string]$ExpectedHead,

    [Parameter(Mandatory = $false)]
    [string]$OperationId = "op-hh-inc-20260905T152244-63798a8cbd"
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
    python -m compileall -q src tests
}

Write-Host "=== TARGETED TESTS ==="
Invoke-Checked -Label "targeted pytest" -Command {
    python -m pytest `
        tests/test_qualification_benchmark.py `
        tests/test_qualification_parallel.py `
        tests/test_qualification_parallel_process.py `
        tests/test_qualification_process.py `
        tests/test_semantic_transient_retry.py `
        tests/test_qualification_fastpath.py `
        tests/test_qualification_config.py
}

Write-Host "=== FULL PYTEST ==="
Invoke-Checked -Label "full pytest" -Command {
    python -m pytest
}

Write-Host "=== RUFF ==="
Invoke-Checked -Label "ruff" -Command {
    python -m ruff check .
}

Write-Host "=== EXACT NO-RETRIEVAL BENCHMARK ==="
Invoke-Checked -Label "semantic parallel benchmark" -Command {
    python scripts/semantic-parallel-benchmark.py `
        --operation-id $OperationId `
        --workers 2 `
        --min-speedup 1.30
}

Write-Host ""
Write-Host "==== PR29 LOCAL BENCHMARK GATE PASS ===="
Write-Host "Exact head: $actual"
Write-Host "Operation: $OperationId"
