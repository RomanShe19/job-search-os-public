param(
    [string]$ChromePath,
    [string]$ProfilePath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ToolRoot = Split-Path -Parent $PSScriptRoot
$SourceRoot = Join-Path $ToolRoot "src"
$ExtensionPath = Join-Path $ToolRoot "browser_extension\phase15_native"

if ($env:OS -ne "Windows_NT") {
    throw "Phase15 browser-native live continuation requires Windows."
}
if (-not (Test-Path -LiteralPath (Join-Path $ExtensionPath "manifest.json") -PathType Leaf)) {
    throw "Phase15 browser-native extension files are missing."
}

if (-not $ProfilePath) {
    if (-not $env:LOCALAPPDATA) {
        throw "LOCALAPPDATA is required for the dedicated Chrome profile."
    }
    $ProfilePath = Join-Path $env:LOCALAPPDATA "JobSearchOS\hh_phase15\chrome-cdp-profile"
}
if (-not [System.IO.Path]::IsPathRooted($ProfilePath)) {
    throw "Chrome profile path must be absolute."
}
New-Item -ItemType Directory -Force -Path $ProfilePath | Out-Null
$ProfilePath = (Resolve-Path $ProfilePath).Path

if (-not $ChromePath) {
    $Candidates = @()
    if ($env:ProgramFiles) {
        $Candidates += Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe"
    }
    $ProgramFilesX86 = [Environment]::GetFolderPath("ProgramFilesX86")
    if ($ProgramFilesX86) {
        $Candidates += Join-Path $ProgramFilesX86 "Google\Chrome\Application\chrome.exe"
    }
    if ($env:LOCALAPPDATA) {
        $Candidates += Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe"
    }
    $ChromePath = $Candidates |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
        Select-Object -First 1
}
if (-not $ChromePath -or -not (Test-Path -LiteralPath $ChromePath -PathType Leaf)) {
    throw "Google Chrome executable was not found. Pass -ChromePath explicitly."
}
$ChromePath = (Resolve-Path $ChromePath).Path

function Get-DedicatedChromeProcesses {
    param([string]$ExpectedProfilePath)

    $EscapedProfile = [Regex]::Escape($ExpectedProfilePath)
    $ProfilePattern = '(?i)--user-data-dir=(?:"' + $EscapedProfile + '"|' + $EscapedProfile + ')(?:\s|$)'
    $Processes = Get-CimInstance Win32_Process -Filter "Name = 'chrome.exe'" -ErrorAction SilentlyContinue
    return @($Processes | Where-Object {
        $CommandLine = [string]$_.CommandLine
        $CommandLine -and [Regex]::IsMatch($CommandLine, $ProfilePattern)
    })
}

function Stop-DedicatedChrome {
    param([string]$ExpectedProfilePath)

    $Existing = @(Get-DedicatedChromeProcesses -ExpectedProfilePath $ExpectedProfilePath)
    foreach ($Process in $Existing) {
        try {
            $NativeProcess = Get-Process -Id $Process.ProcessId -ErrorAction Stop
            [void]$NativeProcess.CloseMainWindow()
        } catch {
        }
    }
    if (@($Existing).Count -gt 0) {
        $Deadline = (Get-Date).AddSeconds(10)
        do {
            Start-Sleep -Milliseconds 500
            $Remaining = @(Get-DedicatedChromeProcesses -ExpectedProfilePath $ExpectedProfilePath)
        } while (@($Remaining).Count -gt 0 -and (Get-Date) -lt $Deadline)
        if (@($Remaining).Count -gt 0) {
            throw "Close the dedicated Phase15 Chrome window and run this launcher again."
        }
    }
}

function Wait-DedicatedChrome {
    param([string]$ExpectedProfilePath)

    $Deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $Deadline) {
        Start-Sleep -Milliseconds 500
        $Current = @(Get-DedicatedChromeProcesses -ExpectedProfilePath $ExpectedProfilePath)
        if (@($Current).Count -gt 0) {
            return
        }
    }
    throw "Dedicated Phase15 Chrome did not start."
}

Stop-DedicatedChrome -ExpectedProfilePath $ProfilePath

py -3.11 -c "import sys; assert sys.version_info[:2] == (3, 11)"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.11 is required."
}
$env:PYTHONPATH = $SourceRoot

$ChromeArgs = @(
    "--user-data-dir=$ProfilePath",
    "--no-first-run",
    "--no-default-browser-check",
    "https://hh.ru/applicant/profile/me"
)
Start-Process -FilePath $ChromePath -ArgumentList $ChromeArgs | Out-Null
Wait-DedicatedChrome -ExpectedProfilePath $ProfilePath

Write-Host ""
Write-Host "Browser-native Phase15 durable continuation is ready."
Write-Host "Confirm HH is signed in and the Phase15 extension is loaded."
Write-Host "Existing Phase15 progress will be reused; only terminal exact evidence is persisted."
Read-Host "Press Enter when the HH profile page is ready" | Out-Null

& py -3.11 -m hh_retrieval.phase15_extension_live
$LiveExit = $LASTEXITCODE

if ($LiveExit -eq 0) {
    Write-Host "PHASE15_EXTENSION_LIVE_LOCAL=PASS_OR_PARTIAL"
    exit 0
}

Write-Host "PHASE15_EXTENSION_LIVE_LOCAL=STOPPED"
exit $LiveExit
