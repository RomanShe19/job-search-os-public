param(
    [string]$Phase15Config = ""
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$toolRoot = (Resolve-Path (Join-Path $scriptDir "..")).Path
$env:PYTHONPATH = (Resolve-Path (Join-Path $toolRoot "src")).Path

if (-not $env:LOCALAPPDATA) {
    throw "LOCALAPPDATA is required for Phase16 local output."
}

$outputDir = Join-Path $env:LOCALAPPDATA "JobSearchOS\hh_phase16"
New-Item -ItemType Directory -Force -Path $outputDir | Out-Null
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssfffZ")
$outputPath = Join-Path $outputDir "phase16-downstream-$stamp.jsonl"
$safePath = Join-Path $outputDir "phase16-safe-$stamp.json"

$argsList = @(
    "-3.11",
    "-m",
    "hh_retrieval.phase16",
    "--output",
    $outputPath,
    "--safe-report",
    $safePath
)
if ($Phase15Config) {
    $argsList += @("--phase15-config", $Phase15Config)
}

Push-Location $toolRoot
try {
    & py @argsList
    if ($LASTEXITCODE -ne 0) {
        throw "Phase16 export failed with exit code $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}

Write-Host "PHASE16_LOCAL_EXPORT=PASS"
Write-Host "PHASE16_DOWNSTREAM_HANDOFF=$outputPath"
Write-Host "PHASE16_SAFE_REPORT=$safePath"
