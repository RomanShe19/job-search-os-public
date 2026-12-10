param(
    [ValidateSet('status','auth','verify')]
    [string]$Mode = 'status'
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Push-Location -LiteralPath $root
$previousPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = @(
        (Resolve-Path '.\src').Path
        (Resolve-Path '..\hh_retrieval\src').Path
        (Resolve-Path '..\jobsync_quality').Path
    ) -join [System.IO.Path]::PathSeparator
    & python -m resume_adaptation.semantic_p7_google_desktop $Mode
    if ($LASTEXITCODE -ne 0) { throw 'P7_GOOGLE_DESKTOP_OAUTH_NOT_READY' }
} finally {
    $env:PYTHONPATH = $previousPath
    Pop-Location
}
