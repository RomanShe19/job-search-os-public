[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$AcceptedHead = "31fabaa0eff85a49fc769d3afe6c6941cacdc39f"
$CanonicalRunner = Join-Path $PSScriptRoot "run_m48_current_membership_preserve_identity.ps1"
$CompatInstaller = Join-Path $PSScriptRoot "a48_install_direct_tab_compat.py"
$RuntimeRefresh = Join-Path $PSScriptRoot "a48_refresh_dedicated_chrome.ps1"
$LifecyclePreflight = Join-Path $PSScriptRoot "a48_lifecycle_preflight_compat.py"
$RuntimeModeName = "JOB_SEARCH_OS_M48_EXTENSION_RUNTIME_MODE"
$RuntimeModeValue = "INSTALLED_ATTESTED_REUSE"

foreach ($RequiredPath in @($CanonicalRunner, $CompatInstaller, $RuntimeRefresh, $LifecyclePreflight)) {
    if (-not (Test-Path -LiteralPath $RequiredPath -PathType Leaf)) {
        Write-Host ("A48_A2_REQUIRED_FILE_MISSING:" + $RequiredPath)
        exit 2
    }
}

$PythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction SilentlyContinue)
if ($PythonCommand.Count -lt 1) {
    Write-Host "A48_A2_PYTHON_MISSING"
    exit 2
}
$Python = $PythonCommand[0].Source

Write-Host ("A48/A2 GET-only evidence; accepted baseline=" + $AcceptedHead)
Write-Host "Current checkout is not reset or checked out; the canonical M48 runner uses an isolated detached worktree."
Write-Host "A48_EXTENSION_SOURCE_MODE=INSTALLED_ATTESTED_REUSE"

& $Python $CompatInstaller
$CompatExit = $LASTEXITCODE
if ($CompatExit -ne 0) {
    Write-Host ("A48_EXTENSION_COMPAT_STOPPED_SAFE:" + $CompatExit)
    exit $CompatExit
}

& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $RuntimeRefresh
$RefreshExit = $LASTEXITCODE
if ($RefreshExit -ne 0) {
    Write-Host ("A48_RUNTIME_REFRESH_STOPPED_SAFE:" + $RefreshExit)
    exit $RefreshExit
}

& $Python $LifecyclePreflight
$PreflightExit = $LASTEXITCODE
if ($PreflightExit -ne 0) {
    Write-Host ("A48_LIFECYCLE_PREFLIGHT_STOPPED_SAFE:" + $PreflightExit)
    exit $PreflightExit
}

Write-Host "A48_RUNTIME_AND_LIFECYCLE_PREFLIGHT=PASS"

$SavedRuntimeMode = [Environment]::GetEnvironmentVariable($RuntimeModeName, "Process")
try {
    [Environment]::SetEnvironmentVariable($RuntimeModeName, $RuntimeModeValue, "Process")

    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $CanonicalRunner -TargetHead $AcceptedHead
    $RunnerExit = $LASTEXITCODE
    if ($RunnerExit -ne 0) {
        Write-Host ("A48_A2_STOPPED_SAFE:" + $RunnerExit)
        exit $RunnerExit
    }

    Write-Host "A48_A2_PASS"
    exit 0
}
finally {
    [Environment]::SetEnvironmentVariable($RuntimeModeName, $SavedRuntimeMode, "Process")
}
