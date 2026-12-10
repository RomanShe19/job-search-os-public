param(
    [Parameter(Mandatory = $true)]
    [string]$ExpectedHead,
    [string]$OperationId = "op-hh-inc-20260905T152244-63798a8cbd"
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
$HhRoot = Join-Path $RepoRoot "tools\hh_retrieval"

$ActualHead = (git -C $RepoRoot rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0) {
    throw "Could not read git HEAD."
}
if ($ActualHead -ne $ExpectedHead) {
    throw "Exact-head mismatch. Expected $ExpectedHead, got $ActualHead."
}

$TrackedDirty = @(git -C $RepoRoot status --porcelain --untracked-files=no)
if ($LASTEXITCODE -ne 0) {
    throw "Could not read tracked working-tree state."
}
if ($TrackedDirty.Count -ne 0) {
    throw "Tracked working tree is dirty; exact-head productionization gate is fail-closed."
}

Push-Location $HhRoot
try {
    $env:PYTHONPATH = (Join-Path $HhRoot "src")

    python -m compileall -q src tests scripts
    if ($LASTEXITCODE -ne 0) {
        throw "compileall failed."
    }

    python -m pytest -q `
        tests/test_qualification_config.py `
        tests/test_qualification_parallel.py `
        tests/test_qualification_parallel_process.py `
        tests/test_qualification_workers6_production.py `
        tests/test_qualification_process.py `
        tests/test_qualification_benchmark.py
    if ($LASTEXITCODE -ne 0) {
        throw "targeted workers=6 pytest gate failed."
    }

    python -m pytest -q
    if ($LASTEXITCODE -ne 0) {
        throw "full HH pytest gate failed."
    }

    ruff check .
    if ($LASTEXITCODE -ne 0) {
        throw "Ruff gate failed."
    }

    python scripts/semantic-workers-6-sustained-stress.py `
        --expected-head $ExpectedHead `
        --operation-id $OperationId `
        --repo-root $RepoRoot
    if ($LASTEXITCODE -ne 0) {
        throw "sustained workers=6 saved-batch stress failed."
    }

    python -m pytest -q tests/test_hh_repo_harness.py
    if ($LASTEXITCODE -ne 0) {
        throw "repository-harness executable gate failed."
    }
}
finally {
    Pop-Location
}

Write-Output "HH_WORKERS_6_PRODUCTIONIZATION_GATE_PASS head=$ActualHead operation=$OperationId"
