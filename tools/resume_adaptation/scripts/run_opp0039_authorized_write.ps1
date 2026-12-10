[CmdletBinding()]
param(
    [string]$TargetHead,
    [Parameter(Mandatory = $true)][string]$AuthorizationPhrase,
    [Parameter(Mandatory = $true)][string]$ApprovedSafeReportPath,
    [Parameter(Mandatory = $true)][string]$ApprovedPrivateReportPath,
    [double]$Timeout = 45.0
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$CanonicalRuntime = Join-Path $PackageRoot ".runtime"
$SafeName = "opp0039_authorized_write_safe_report.json"
$PrivateName = "opp0039_authorized_write.local.json"
$ExpectedState = "COMPLETED:OPP0039_AUTHORIZED_WRITE_READBACK_VERIFIED"
$ExpectedPlan = "5c938e60ac8438ab72d0a046c5e3c6f7ca4408b0db522c100017f0ffe4619df4"
$ExpectedPayload = "af54969208c4ab46d89fc623a715c04b28d35e89fff62021dd1d764dcdff1c1d"

$GitCommands = @(
    Get-Command git.exe -CommandType Application -All -ErrorAction Stop |
        Select-Object -First 1
)
if ($GitCommands.Count -ne 1) { throw "OPP0039_GIT_EXECUTABLE_NOT_FOUND" }
$GitExe = [string]$GitCommands[0].Source
if ([string]::IsNullOrWhiteSpace($GitExe)) { throw "OPP0039_GIT_EXECUTABLE_NOT_FOUND" }

function Invoke-NativeText {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [Parameter(Mandatory = $true)][string]$FailureCode
    )

    $savedPreference = $ErrorActionPreference
    $output = @()
    $exitCode = $null
    try {
        $ErrorActionPreference = "Continue"
        try {
            $output = @(& $FilePath @Arguments 2>&1)
            $exitCode = $LASTEXITCODE
        }
        catch {
            $output = @($_.Exception.Message)
            $exitCode = -1
        }
    }
    finally {
        $ErrorActionPreference = $savedPreference
    }

    $text = (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
    if ($exitCode -ne 0) {
        if (-not [string]::IsNullOrWhiteSpace($text)) { Write-Host $text }
        throw ($FailureCode + ":" + [string]$exitCode)
    }
    return $text
}

function Resolve-PythonExe {
    $commands = @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue)
    $seen = @{}
    foreach ($command in $commands) {
        $candidate = [string]$command.Source
        if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
        $key = $candidate.ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true

        $savedPreference = $ErrorActionPreference
        $exitCode = $null
        try {
            $ErrorActionPreference = "Continue"
            try {
                & $candidate -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 3)" *> $null
                $exitCode = $LASTEXITCODE
            }
            catch {
                $exitCode = -1
            }
        }
        finally {
            $ErrorActionPreference = $savedPreference
        }
        if ($exitCode -eq 0) { return $candidate }
    }
    throw "OPP0039_PYTHON_311_NOT_FOUND"
}

function Invoke-GitText {
    param([string]$WorkingDirectory, [string[]]$Arguments)
    return Invoke-NativeText `
        -FilePath $GitExe `
        -Arguments (@("-C", $WorkingDirectory) + $Arguments) `
        -FailureCode "OPP0039_GIT_COMMAND_FAILED"
}

$PythonExe = Resolve-PythonExe
$ApprovedSafe = (Resolve-Path -LiteralPath $ApprovedSafeReportPath).Path
$ApprovedPrivate = (Resolve-Path -LiteralPath $ApprovedPrivateReportPath).Path
$TempRoot = $null
$SavedPythonPath = $env:PYTHONPATH

try {
    if ([string]::IsNullOrWhiteSpace($TargetHead)) {
        $TargetHead = Invoke-GitText -WorkingDirectory $RepoRoot -Arguments @("rev-parse", "HEAD")
    }
    if ($TargetHead -notmatch "^[0-9a-f]{40}$") { throw "OPP0039_TARGET_HEAD_INVALID" }

    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
    $TempRoot = Join-Path $env:LOCALAPPDATA (
        "JobSearchOS\opp0039-authorized-write-" +
        $TargetHead.Substring(0, 12) +
        "-" +
        $stamp
    )

    Invoke-NativeText `
        -FilePath $GitExe `
        -Arguments @("-C", $RepoRoot, "worktree", "add", "--detach", $TempRoot, $TargetHead) `
        -FailureCode "OPP0039_WORKTREE_CREATE_FAILED" |
        Out-Null

    if ((Invoke-GitText $TempRoot @("rev-parse", "HEAD")) -ne $TargetHead) {
        throw "OPP0039_TEMP_HEAD_MISMATCH"
    }
    if (-not [string]::IsNullOrWhiteSpace(
        (Invoke-GitText $TempRoot @("status", "--porcelain=v1", "--untracked-files=all"))
    )) {
        throw "OPP0039_TEMP_WORKTREE_NOT_CLEAN"
    }

    $TempPackage = Join-Path $TempRoot "tools\resume_adaptation"
    $TempRuntime = Join-Path $TempPackage ".runtime"
    New-Item -ItemType Directory -Force -Path $TempRuntime | Out-Null

    $Payload = Join-Path `
        $TempRoot `
        "research\process\OPP0039_ACCEPTED_THREE_SURFACE_PAYLOAD_2026-09-25.json"
    if (-not (Test-Path -LiteralPath $Payload -PathType Leaf)) {
        throw "OPP0039_ACCEPTED_PAYLOAD_MISSING"
    }

    $env:PYTHONPATH = (
        Join-Path $TempPackage "src"
    ) + [IO.Path]::PathSeparator + (
        Join-Path $TempRoot "tools\hh_retrieval\src"
    )

    $SafePath = Join-Path $TempRuntime $SafeName
    $PrivatePath = Join-Path $TempRuntime $PrivateName
    $TimeoutText = [string]::Format(
        [Globalization.CultureInfo]::InvariantCulture,
        "{0}",
        $Timeout
    )

    try {
        $pythonOutput = Invoke-NativeText `
            -FilePath $PythonExe `
            -Arguments @(
                "-m", "resume_adaptation.opp0039_authorized_write",
                "--accepted-payload", $Payload,
                "--approved-safe-report", $ApprovedSafe,
                "--approved-private-report", $ApprovedPrivate,
                "--authorization-phrase", $AuthorizationPhrase,
                "--safe-output", $SafePath,
                "--private-output", $PrivatePath,
                "--executor-head-sha", $TargetHead,
                "--timeout", $TimeoutText
            ) `
            -FailureCode "OPP0039_AUTHORIZED_WRITE_STOPPED_SAFE"

        if (-not [string]::IsNullOrWhiteSpace($pythonOutput)) {
            Write-Host $pythonOutput
        }
    }
    catch {
        New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
        if (Test-Path -LiteralPath $SafePath) {
            Copy-Item $SafePath (Join-Path $CanonicalRuntime $SafeName) -Force
        }
        if (Test-Path -LiteralPath $PrivatePath) {
            Copy-Item $PrivatePath (Join-Path $CanonicalRuntime $PrivateName) -Force
        }
        throw
    }

    $report = Get-Content $SafePath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ([string]$report.state -ne $ExpectedState) { throw "OPP0039_WRITE_STATE_INVALID" }
    if ([string]$report.approved_plan_sha256 -ne $ExpectedPlan) {
        throw "OPP0039_WRITE_PLAN_MISMATCH"
    }
    if ([string]$report.accepted_payload_sha256 -ne $ExpectedPayload) {
        throw "OPP0039_WRITE_PAYLOAD_MISMATCH"
    }
    if (-not [bool]$report.authorization_verified) {
        throw "OPP0039_WRITE_AUTHORIZATION_NOT_VERIFIED"
    }
    if (-not [bool]$report.authorization_scope_exhausted) {
        throw "OPP0039_WRITE_AUTHORIZATION_NOT_EXHAUSTED"
    }
    if ([int]$report.hh_write_attempt_count -ne 2) {
        throw "OPP0039_WRITE_ATTEMPT_COUNT_INVALID"
    }
    if ([int]$report.hh_write_issued_count -ne 2) {
        throw "OPP0039_WRITE_ISSUED_COUNT_INVALID"
    }
    if ([int]$report.hh_readback_verified_count -ne 2) {
        throw "OPP0039_WRITE_READBACK_COUNT_INVALID"
    }
    if ([int]$report.hh_mutation_count -ne 2 -or -not [bool]$report.hh_mutation_count_exact) {
        throw "OPP0039_WRITE_MUTATION_COUNT_INVALID"
    }
    foreach ($name in @(
        "pipeline_write_count",
        "application_write_count",
        "application_submission_count",
        "master_resume_write_count"
    )) {
        if ([int]$report.$name -ne 0) {
            throw ("OPP0039_UNAUTHORIZED_WRITE_COUNTER_NONZERO:" + $name)
        }
    }
    if ([bool]$report.mutation_authority) {
        throw "OPP0039_WRITE_AUTHORITY_NOT_EXHAUSTED"
    }

    New-Item -ItemType Directory -Force -Path $CanonicalRuntime | Out-Null
    Copy-Item $SafePath (Join-Path $CanonicalRuntime $SafeName) -Force
    Copy-Item $PrivatePath (Join-Path $CanonicalRuntime $PrivateName) -Force
    Write-Host ($report | ConvertTo-Json -Compress -Depth 20)
}
finally {
    $env:PYTHONPATH = $SavedPythonPath
    if ($null -ne $TempRoot -and (Test-Path $TempRoot -PathType Container)) {
        try {
            Invoke-NativeText `
                -FilePath $GitExe `
                -Arguments @("-C", $RepoRoot, "worktree", "remove", "--force", $TempRoot) `
                -FailureCode "OPP0039_WORKTREE_CLEANUP_FAILED" |
                Out-Null
        }
        catch { }
    }
    try {
        Invoke-NativeText `
            -FilePath $GitExe `
            -Arguments @("-C", $RepoRoot, "worktree", "prune") `
            -FailureCode "OPP0039_WORKTREE_PRUNE_FAILED" |
            Out-Null
    }
    catch { }
}
