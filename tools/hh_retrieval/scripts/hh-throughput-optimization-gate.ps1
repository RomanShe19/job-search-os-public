param(
    [Parameter(Mandatory = $true)]
    [string]$ExpectedHead
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ToolRoot = Split-Path -Parent $PSScriptRoot
$RepoRoot = Split-Path -Parent (Split-Path -Parent $ToolRoot)
$OriginalLocation = Get-Location
$PreviousPythonPath = $env:PYTHONPATH
$PreviousLocalAppData = $env:LOCALAPPDATA
$TestLocalAppData = Join-Path $env:TEMP "job-search-os-hh-throughput-localappdata-$($ExpectedHead.Substring(0,8))"

function Fail-Gate([string]$Reason) {
    Write-Host (ConvertTo-Json @{ gate = "HH_THROUGHPUT_OPTIMIZATION_GATE"; pass = $false; reason = $Reason } -Compress)
    Write-Host "HH_THROUGHPUT_OPTIMIZATION_GATE_STOPPED_SAFE reason=$Reason"
    exit 2
}

try {
    Set-Location $RepoRoot

    $Head = (git rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $Head -ne $ExpectedHead) {
        Fail-Gate "HEAD_MISMATCH"
    }

    $TrackedStatus = @(git status --porcelain --untracked-files=no)
    if ($LASTEXITCODE -ne 0 -or $TrackedStatus.Count -ne 0) {
        Fail-Gate "TRACKED_WORKTREE_DIRTY"
    }

    $SourceRoot = Join-Path $ToolRoot "src"
    if ([string]::IsNullOrEmpty($PreviousPythonPath)) {
        $env:PYTHONPATH = $SourceRoot
    } else {
        $env:PYTHONPATH = "$SourceRoot;$PreviousPythonPath"
    }

    if (Test-Path -LiteralPath $TestLocalAppData) {
        Remove-Item -LiteralPath $TestLocalAppData -Recurse -Force
    }
    New-Item -ItemType Directory -Path $TestLocalAppData | Out-Null

    # Full pytest includes CLI tests that intentionally use default runtime roots.
    # Isolate those roots from any live production HH process/lock. This sandbox is
    # disposable test state only and is restored before reading real READY evidence.
    $env:LOCALAPPDATA = $TestLocalAppData

    Set-Location $ToolRoot
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)"
    if ($LASTEXITCODE -ne 0) { Fail-Gate "PYTHON_311_REQUIRED" }

    python -m compileall -q src tests scripts
    if ($LASTEXITCODE -ne 0) { Fail-Gate "COMPILE_FAILED" }

    python -m pytest -q `
        tests/test_ready_cli.py `
        tests/test_process_semantic_first.py `
        tests/test_browser_extension_tab_cleanup_contract.py `
        tests/test_process_service.py `
        tests/test_browser_exact_transport.py `
        tests/test_browser_search_offscreen_ddos_guard.py `
        tests/test_browser_search_rendered_evidence.py `
        tests/test_browser_search_settle_retry.py
    if ($LASTEXITCODE -ne 0) { Fail-Gate "FOCUSED_TESTS_FAILED" }

    python -m pytest -q
    if ($LASTEXITCODE -ne 0) { Fail-Gate "FULL_PYTEST_FAILED" }

    ruff check .
    if ($LASTEXITCODE -ne 0) { Fail-Gate "RUFF_FAILED" }

    # Restore the user's real runtime root only for the final read-only READY surface.
    if ($null -eq $PreviousLocalAppData) {
        Remove-Item Env:LOCALAPPDATA -ErrorAction SilentlyContinue
        Fail-Gate "LOCALAPPDATA_REQUIRED_FOR_READY_READ"
    }
    $env:LOCALAPPDATA = $PreviousLocalAppData

    Set-Location $RepoRoot
    $ReadyRaw = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $RepoRoot "hh.ps1") ready --json
    if ($LASTEXITCODE -ne 0) { Fail-Gate "READY_READ_FAILED" }
    $Ready = $ReadyRaw | ConvertFrom-Json
    if ($null -eq $Ready -or $Ready.state -ne "COMPLETE") {
        Fail-Gate "READY_READ_INVALID"
    }

    $Result = [ordered]@{
        gate = "HH_THROUGHPUT_OPTIMIZATION_GATE"
        pass = $true
        exact_head = $Head
        compile = "PASS"
        focused_tests = "PASS"
        full_pytest = "PASS"
        ruff = "PASS"
        pytest_runtime_isolation = "PASS"
        ready_read = "PASS"
        ready_count = [int]$Ready.count
        ready_rows = @($Ready.rows)
        authenticated_browser_cleanup_smoke = "NOT_RUN"
    }
    Write-Host ($Result | ConvertTo-Json -Depth 12 -Compress)
    Write-Host "HH_THROUGHPUT_OPTIMIZATION_GATE_PASS head=$Head ready_count=$($Ready.count)"
    exit 0
} catch {
    Fail-Gate "UNEXPECTED_LOCAL_GATE_ERROR"
} finally {
    Set-Location $OriginalLocation
    if ($null -eq $PreviousPythonPath) {
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONPATH = $PreviousPythonPath
    }
    if ($null -eq $PreviousLocalAppData) {
        Remove-Item Env:LOCALAPPDATA -ErrorAction SilentlyContinue
    } else {
        $env:LOCALAPPDATA = $PreviousLocalAppData
    }
    if (Test-Path -LiteralPath $TestLocalAppData) {
        Remove-Item -LiteralPath $TestLocalAppData -Recurse -Force -ErrorAction SilentlyContinue
    }
}
