$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$required = @(
    (Join-Path $repo 'tools\resume_adaptation\src'),
    (Join-Path $repo 'tools\hh_retrieval\src'),
    (Join-Path $repo 'tools\jobsync_quality'),
    (Join-Path $repo 'tools\resume_adaptation\src\resume_adaptation\semantic_p7_batch_two_preflight.py')
)
foreach ($path in $required) {
    if (!(Test-Path -LiteralPath $path)) { throw "P7_LOCAL_COMPONENT_MISSING: $path" }
}
$python = Get-Command python -ErrorAction Stop
$oldPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = @($required[0], $required[1], $required[2]) -join [IO.Path]::PathSeparator
    Push-Location -LiteralPath $repo
    try {
        & $python.Source -m resume_adaptation.semantic_p7_batch_two_preflight
        if ($LASTEXITCODE -ne 0) { throw 'P7_TWO_READONLY_PREFLIGHT_NOT_PASS' }
    } finally { Pop-Location }
} finally {
    $env:PYTHONPATH = $oldPythonPath
}
