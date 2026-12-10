[CmdletBinding()]
param(
    [string]$CurlFilePath = "$env:USERPROFILE\hh-curl.txt",
    [string]$M1ReportPath,
    [string]$P1InputPath,
    [string]$VerificationRoot
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$ResumeSourceRoot = (Resolve-Path (Join-Path $PackageRoot "src")).Path
$HHSourceRoot = (Resolve-Path (Join-Path $RepoRoot "tools\hh_retrieval\src")).Path
$Runner = Join-Path $PSScriptRoot "verify_m4_curl_inventory_probe.ps1"
$ReceiptPath = Join-Path $PackageRoot ".runtime\m4_curl_inventory_exact_head_receipt.json"

# The isolated Codex account may prepare this checkout before the interactive user
# runs it under the CurrentUser DPAPI identity. Trust only this exact repository for
# this process and its nested runners; do not mutate the user's global Git config.
$env:GIT_CONFIG_COUNT = "1"
$env:GIT_CONFIG_KEY_0 = "safe.directory"
$env:GIT_CONFIG_VALUE_0 = $RepoRoot

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = @(& git @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw "GIT_COMMAND_FAILED: git $($Arguments -join ' ')"
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

Push-Location $RepoRoot
try {
    $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
    if (-not [string]::IsNullOrWhiteSpace($status)) {
        throw "WORKTREE_DIRTY"
    }

    $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
    if ($headSha -notmatch "^[0-9a-f]{40}$") {
        throw "HEAD_SHA_INVALID"
    }

    $priorPythonPath = $env:PYTHONPATH
    $priorNoUserSite = $env:PYTHONNOUSERSITE
    try {
        $env:PYTHONPATH = (
            $ResumeSourceRoot + [System.IO.Path]::PathSeparator + $HHSourceRoot
        )
        $env:PYTHONNOUSERSITE = "1"
        Write-Host "Refreshing the user-local HH session vault from local file for exact head $headSha."
        Write-Host "Session source: $CurlFilePath"
        & python -m resume_adaptation.session_file_refresh --input-file $CurlFilePath
        if ($LASTEXITCODE -ne 0) {
            throw "HH_SESSION_FILE_REFRESH_FAILED:$LASTEXITCODE"
        }
    }
    finally {
        $env:PYTHONPATH = $priorPythonPath
        $env:PYTHONNOUSERSITE = $priorNoUserSite
    }

    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $Runner
    )
    if (-not [string]::IsNullOrWhiteSpace($M1ReportPath)) {
        $arguments += @("-M1ReportPath", $M1ReportPath)
    }
    if (-not [string]::IsNullOrWhiteSpace($P1InputPath)) {
        $arguments += @("-P1InputPath", $P1InputPath)
    }
    if (-not [string]::IsNullOrWhiteSpace($VerificationRoot)) {
        $arguments += @("-VerificationRoot", $VerificationRoot)
    }

    & powershell.exe @arguments
    $runnerExit = $LASTEXITCODE
    if (Test-Path -LiteralPath $ReceiptPath -PathType Leaf) {
        Get-Content -LiteralPath $ReceiptPath
    }
    if ($runnerExit -ne 0) {
        exit $runnerExit
    }
    Write-Host "M4_PASS. Delete the plaintext cURL source file when no longer needed: $CurlFilePath"
    exit 0
}
finally {
    Pop-Location
}
