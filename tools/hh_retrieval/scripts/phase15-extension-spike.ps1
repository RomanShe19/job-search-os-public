param(
    [string]$ChromePath,
    [string]$ProfilePath,
    [switch]$ExtensionReady,
    [int]$SampleSize = 5,
    [int]$ControlCount = 2
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ToolRoot = Split-Path -Parent $PSScriptRoot
$SourceRoot = Join-Path $ToolRoot "src"
$ExtensionPath = Join-Path $ToolRoot "browser_extension\phase15_native"

if ($env:OS -ne "Windows_NT") {
    throw "Phase15 extension spike requires Windows."
}
if (-not (Test-Path -LiteralPath (Join-Path $ExtensionPath "manifest.json") -PathType Leaf)) {
    throw "Phase15 browser-native extension files are missing."
}
$ExtensionPath = (Resolve-Path $ExtensionPath).Path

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

if (-not $ExtensionReady) {
    $SetupArgs = @(
        "--user-data-dir=$ProfilePath",
        "--no-first-run",
        "--no-default-browser-check",
        "chrome://extensions/"
    )
    Start-Process -FilePath $ChromePath -ArgumentList $SetupArgs | Out-Null
    Wait-DedicatedChrome -ExpectedProfilePath $ProfilePath
    Write-Host ""
    Write-Host "PHASE15_EXTENSION_SETUP_REQUIRED=1"
    Write-Host "Open Developer mode, click Load unpacked, and select this folder:"
    Write-Host $ExtensionPath
    Write-Host "After the extension is loaded, rerun this launcher with -ExtensionReady."
    exit 3
}

$ChromeArgs = @(
    "--user-data-dir=$ProfilePath",
    "--no-first-run",
    "--no-default-browser-check",
    "https://hh.ru/applicant/profile/me"
)
Start-Process -FilePath $ChromePath -ArgumentList $ChromeArgs | Out-Null
Wait-DedicatedChrome -ExpectedProfilePath $ProfilePath

Write-Host ""
Write-Host "Browser-native Phase15 extension mode is active in the dedicated Chrome profile."
Write-Host "Confirm HH is signed in. Keep this Chrome window open."
Read-Host "Press Enter when the HH profile page is ready" | Out-Null

& py -3.11 -m hh_retrieval.phase15_extension_runtime `
    --sample-size $SampleSize `
    --control-count $ControlCount
$SpikeExit = $LASTEXITCODE

if ($SpikeExit -eq 0) {
    Write-Host "PHASE15_EXTENSION_SPIKE_LOCAL=PASS"
    exit 0
}

Write-Host "PHASE15_EXTENSION_SPIKE_LOCAL=NOT_PASS"
exit $SpikeExit
