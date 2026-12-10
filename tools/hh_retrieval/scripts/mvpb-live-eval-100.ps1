$ErrorActionPreference = "Stop"

$python = Get-Command python -ErrorAction SilentlyContinue
if ($null -eq $python) {
    Write-Error "Python 3.11+ is required."
    exit 1
}

& $python.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) {
    Write-Error "Python 3.11+ is required."
    exit 1
}

$sourceRoot = Join-Path $PSScriptRoot "..\src"
$runner = Join-Path $PSScriptRoot "mvpb-live-eval-100.py"
$previousPythonPath = $env:PYTHONPATH
$exitCode = 1
try {
    if ([string]::IsNullOrEmpty($previousPythonPath)) {
        $env:PYTHONPATH = $sourceRoot
    } else {
        $env:PYTHONPATH = "$sourceRoot;$previousPythonPath"
    }

    & $python.Source $runner @args
    $exitCode = $LASTEXITCODE
} finally {
    if ($null -eq $previousPythonPath) {
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONPATH = $previousPythonPath
    }
}

exit $exitCode
