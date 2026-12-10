param([switch]$PrepareOnly)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
if (!(Test-Path -LiteralPath (Join-Path $root 'tools\resume_adaptation\src\resume_adaptation\semantic_p7_two_live_entry.py') -PathType Leaf)) { throw 'P7_TWO_E2E_RUNNER_MISSING' }
$oldPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = @(
        (Join-Path $root 'tools\resume_adaptation\src')
        (Join-Path $root 'tools\hh_retrieval\src')
        (Join-Path $root 'tools\jobsync_quality')
    ) -join [IO.Path]::PathSeparator
    Push-Location -LiteralPath $root
    try {
        & python -m compileall -q tools\resume_adaptation\src\resume_adaptation\semantic_p7_two_live_entry.py tools\resume_adaptation\src\resume_adaptation\semantic_p7_connected_backend.py tools\resume_adaptation\src\resume_adaptation\semantic_p7_google_write_transport.py
        if ($LASTEXITCODE -ne 0) { throw 'P7_E2E_COMPILATION_FAILED' }
        & python -m pytest -q tools\resume_adaptation\tests\test_semantic_p7_connected_backend.py tools\resume_adaptation\tests\test_semantic_native_host.py tools\resume_adaptation\tests\test_semantic_p7_google_write_transport.py tools\resume_adaptation\tests\test_semantic_p7_local_receipt_bound_port.py tools\resume_adaptation\tests\test_semantic_p7_windows_consent.py tools\resume_adaptation\tests\test_semantic_p7_batch_two_preflight.py tools\resume_adaptation\tests\test_semantic_p7_two_live_entry.py
        if ($LASTEXITCODE -ne 0) { throw 'P7_E2E_REGRESSION_FAILED_NO_SUBMIT' }
        & python -m ruff check tools\resume_adaptation\src\resume_adaptation\semantic_p7_two_live_entry.py tools\resume_adaptation\src\resume_adaptation\semantic_p7_connected_backend.py tools\resume_adaptation\src\resume_adaptation\semantic_p7_google_write_transport.py
        if ($LASTEXITCODE -ne 0) { throw 'P7_E2E_LINT_FAILED_NO_SUBMIT' }
        Write-Host 'P7_E2E_LOCAL_SAFETY_CHECKS=PASS'
        Write-Host 'P7_E2E_AUTOMATED_RUN=STARTING'
        if ($PrepareOnly) {
            & python -m resume_adaptation.semantic_p7_two_live_entry --prepare-only
        } else {
            & python -m resume_adaptation.semantic_p7_two_live_entry
        }
        if ($LASTEXITCODE -ne 0) { throw 'P7_E2E_STOPPED_SAFE_REVIEW_RESULT' }
    } finally { Pop-Location }
} finally { $env:PYTHONPATH = $oldPythonPath }
