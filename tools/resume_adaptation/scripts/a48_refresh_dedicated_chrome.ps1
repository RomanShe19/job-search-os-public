[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $env:LOCALAPPDATA) {
    Write-Host "A48_RUNTIME_REFRESH_STOPPED_SAFE:LOCALAPPDATA_MISSING"
    exit 2
}

$ProfileRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\hh_phase15\chrome-cdp-profile"
if (-not (Test-Path -LiteralPath $ProfileRoot -PathType Container)) {
    Write-Host "A48_RUNTIME_REFRESH_STOPPED_SAFE:PROFILE_MISSING"
    exit 2
}

function Get-DedicatedChromeProcesses {
    @(
        Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" |
            Where-Object {
                $_.CommandLine -and
                $_.CommandLine.IndexOf(
                    $ProfileRoot,
                    [StringComparison]::OrdinalIgnoreCase
                ) -ge 0
            }
    )
}

$Dedicated = @(Get-DedicatedChromeProcesses)
$Browser = @(
    $Dedicated | Where-Object {
        $_.CommandLine -notmatch '(?:^|\s)--type='
    }
)

if ($Browser.Count -gt 1) {
    Write-Host "A48_RUNTIME_REFRESH_STOPPED_SAFE:MULTIPLE_BROWSER_PROCESSES"
    exit 2
}

$ChromeExe = $null

if ($Browser.Count -eq 1) {
    $ChromeExe = $Browser[0].ExecutablePath
    $BrowserPid = [int]$Browser[0].ProcessId
    $BrowserProcess = Get-Process -Id $BrowserPid -ErrorAction Stop

    Write-Host "A48_RUNTIME_REFRESH=CLOSING_DEDICATED_CHROME"

    if (-not $BrowserProcess.CloseMainWindow()) {
        Write-Host "A48_RUNTIME_REFRESH_STOPPED_SAFE:GRACEFUL_CLOSE_REJECTED"
        exit 2
    }

    $Deadline = (Get-Date).AddSeconds(25)
    do {
        Start-Sleep -Milliseconds 500
        $Remaining = @(Get-DedicatedChromeProcesses)
    }
    while ($Remaining.Count -gt 0 -and (Get-Date) -lt $Deadline)

    if ($Remaining.Count -gt 0) {
        Write-Host "A48_RUNTIME_REFRESH_STOPPED_SAFE:DEDICATED_CHROME_STILL_RUNNING"
        exit 2
    }

    Write-Host "A48_RUNTIME_REFRESH=DEDICATED_CHROME_FULLY_STOPPED"
}
elseif ($Dedicated.Count -gt 0) {
    Write-Host "A48_RUNTIME_REFRESH_STOPPED_SAFE:CHILD_PROCESSES_WITHOUT_BROWSER"
    exit 2
}

if (-not $ChromeExe) {
    $ProgramFilesX86 = [Environment]::GetEnvironmentVariable("ProgramFiles(x86)")
    $Candidates = @(
        (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe")
        $(if ($ProgramFilesX86) {
            Join-Path $ProgramFilesX86 "Google\Chrome\Application\chrome.exe"
        })
        (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
    ) | Where-Object {
        $_ -and (Test-Path -LiteralPath $_ -PathType Leaf)
    }
    $ChromeExe = $Candidates | Select-Object -First 1
}

if (-not $ChromeExe -or -not (Test-Path -LiteralPath $ChromeExe -PathType Leaf)) {
    Write-Host "A48_RUNTIME_REFRESH_STOPPED_SAFE:CHROME_EXECUTABLE_NOT_FOUND"
    exit 2
}

Write-Host "A48_RUNTIME_REFRESH=STARTING_FRESH_DEDICATED_CHROME"
Start-Process `
    -FilePath $ChromeExe `
    -ArgumentList @(
        "--user-data-dir=`"$ProfileRoot`""
        "--profile-directory=Default"
        "--no-first-run"
        "--no-default-browser-check"
        "about:blank"
    ) | Out-Null

Start-Sleep -Seconds 4

$Started = @(Get-DedicatedChromeProcesses)
$StartedBrowser = @(
    $Started | Where-Object {
        $_.CommandLine -notmatch '(?:^|\s)--type='
    }
)
if ($StartedBrowser.Count -ne 1) {
    Write-Host "A48_RUNTIME_REFRESH_STOPPED_SAFE:FRESH_BROWSER_NOT_PROVEN"
    exit 2
}

Write-Host "A48_RUNTIME_REFRESH=PASS"
Write-Host "A48_RUNTIME_REFRESH_PROFILE=Default"
Write-Host "A48_RUNTIME_REFRESH_FORCE_KILL_COUNT=0"
Write-Host "A48_RUNTIME_REFRESH_HH_MUTATION_COUNT=0"
Write-Host "A48_RUNTIME_REFRESH_MUTATION_AUTHORITY=FALSE"
exit 0
