param(
    [string]$ChromePath,
    [string]$ProfilePath,
    [int]$DebugPort = 9222,
    [int]$SampleSize = 5,
    [int]$ControlCount = 2,
    [switch]$SkipDependencyInstall
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ToolRoot = Split-Path -Parent $PSScriptRoot
$SourceRoot = Join-Path $ToolRoot "src"

if ($env:OS -ne "Windows_NT") {
    throw "Phase15 browser spike requires Windows."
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

function Test-DedicatedChromeProcess {
    param(
        [string]$ExpectedProfilePath,
        [int]$ExpectedDebugPort
    )

    $EscapedProfile = [regex]::Escape($ExpectedProfilePath)
    $EscapedPort = [regex]::Escape([string]$ExpectedDebugPort)
    $AddressPattern = '(?i)(?:^|\s)"?--remote-debugging-address=127\.0\.0\.1"?(?=\s|$)'
    $PortPattern = '(?i)(?:^|\s)"?--remote-debugging-port=' + $EscapedPort + '"?(?=\s|$)'
    $ProfilePattern = '(?i)(?:^|\s)"?--user-data-dir=(?:"' + $EscapedProfile + '"|' + $EscapedProfile + ')"?(?=\s|$)'

    $Processes = Get-CimInstance Win32_Process -Filter "Name = 'chrome.exe'" -ErrorAction SilentlyContinue
    foreach ($Process in $Processes) {
        $CommandLine = [string]$Process.CommandLine
        if (
            $CommandLine -and
            $CommandLine -match $AddressPattern -and
            $CommandLine -match $PortPattern -and
            $CommandLine -match $ProfilePattern
        ) {
            return $true
        }
    }
    return $false
}

py -3.11 -c "import sys; assert sys.version_info[:2] == (3, 11)"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.11 is required."
}
$env:PYTHONPATH = $SourceRoot

if (-not $SkipDependencyInstall) {
    & py -3.11 -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('websocket') else 1)"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Installing the bounded browser-spike dependency..."
        & py -3.11 -m pip install --disable-pip-version-check -e "$ToolRoot[browser-spike]"
        if ($LASTEXITCODE -ne 0) {
            throw "Browser-spike dependency installation failed."
        }
    }
}

$DebugEndpoint = "http://127.0.0.1:$DebugPort/json/version"
$ChromeReady = $false
try {
    Invoke-RestMethod -Uri $DebugEndpoint -TimeoutSec 1 | Out-Null
    $ChromeReady = $true
} catch {
    $ChromeReady = $false
}

if ($ChromeReady -and -not (Test-DedicatedChromeProcess -ExpectedProfilePath $ProfilePath -ExpectedDebugPort $DebugPort)) {
    throw "The requested debug port is already owned by a different Chrome process. Choose another -DebugPort."
}

if (-not $ChromeReady) {
    $ChromeArgs = @(
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=$DebugPort",
        "--user-data-dir=$ProfilePath",
        "--no-first-run",
        "--no-default-browser-check",
        "https://hh.ru/applicant/profile/me"
    )
    Start-Process -FilePath $ChromePath -ArgumentList $ChromeArgs | Out-Null

    $Deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $Deadline) {
        Start-Sleep -Milliseconds 500
        try {
            Invoke-RestMethod -Uri $DebugEndpoint -TimeoutSec 1 | Out-Null
            $ChromeReady = $true
            break
        } catch {
            $ChromeReady = $false
        }
    }
}

if (-not $ChromeReady) {
    throw "Local Chrome debugging endpoint did not become ready."
}
if (-not (Test-DedicatedChromeProcess -ExpectedProfilePath $ProfilePath -ExpectedDebugPort $DebugPort)) {
    throw "Chrome debugging endpoint is not bound to the dedicated Phase15 profile."
}

Write-Host ""
Write-Host "In the separate Chrome profile, sign in to hh.ru normally."
Write-Host "Keep the Chrome window open. Return here after sign-in succeeds."
Read-Host "Press Enter when HH is open and authenticated" | Out-Null

& py -3.11 -m hh_retrieval.phase15_browser_spike `
    --debug-host 127.0.0.1 `
    --debug-port $DebugPort `
    --sample-size $SampleSize `
    --control-count $ControlCount
$SpikeExit = $LASTEXITCODE

if ($SpikeExit -eq 0) {
    Write-Host "PHASE15_BROWSER_SPIKE_LOCAL=PASS"
    exit 0
}

Write-Host "PHASE15_BROWSER_SPIKE_LOCAL=NOT_PASS"
exit $SpikeExit
