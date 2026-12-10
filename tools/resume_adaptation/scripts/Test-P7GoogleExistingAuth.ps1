# Read-only ADC probe; does not install software or initiate login.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Push-Location -LiteralPath $root
try {
    $env:PYTHONPATH = @(
        (Resolve-Path '.\src').Path
        (Resolve-Path '..\hh_retrieval\src').Path
        (Resolve-Path '..\jobsync_quality').Path
    ) -join [System.IO.Path]::PathSeparator

    & python -c 'import google.auth; import requests'
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'P7_GOOGLE_DEPENDENCIES_NOT_INSTALLED'
        Write-Host 'Optional setup: python -m pip install -r requirements-p7-google-readonly.txt'
        exit 2
    }
    & python -m resume_adaptation.semantic_p7_google_readonly
    if ($LASTEXITCODE -ne 0) { throw 'P7_GOOGLE_EXISTING_AUTH_READONLY_NOT_AVAILABLE' }
} finally {
    Pop-Location
}
