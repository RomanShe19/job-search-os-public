[CmdletBinding()]
param(
    [string]$TargetHead
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [Parameter(Mandatory = $true)][string]$FailureCode
    )
    $savedPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $output = @(& $FilePath @Arguments 2>&1)
        $exitCode = $LASTEXITCODE
    } finally { $ErrorActionPreference = $savedPreference }
    $text = (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
    if ($exitCode -ne 0) {
        if (-not [string]::IsNullOrWhiteSpace($text)) { Write-Host $text }
        throw ($FailureCode + ":" + [string]$exitCode)
    }
    return $text
}

$Git = [string](Get-Command git.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1 -ExpandProperty Source)
$Python = [string](Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1 -ExpandProperty Source)
$Head = (Invoke-Native -FilePath $Git -Arguments @("-C", $RepoRoot, "rev-parse", "HEAD") -FailureCode "ISSUE130_GIT_HEAD_FAILED").Trim()
if ($Head -notmatch "^[0-9a-f]{40}$") { throw "ISSUE130_HEAD_INVALID" }
if (-not [string]::IsNullOrWhiteSpace($TargetHead) -and $Head -ne $TargetHead) {
    throw "ISSUE130_HEAD_MISMATCH"
}

$SavedPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = (
        (Join-Path $PackageRoot "src") +
        [IO.Path]::PathSeparator +
        (Join-Path $RepoRoot "tools\hh_retrieval\src") +
        [IO.Path]::PathSeparator +
        (Join-Path $RepoRoot "tools\jobsync_quality")
    )

    Invoke-Native -FilePath $Python -Arguments @(
        "-m", "pytest", "-q",
        (Join-Path $PackageRoot "tests\test_hh_strict_resume.py"),
        (Join-Path $PackageRoot "tests\test_issue130_master_projection.py"),
        (Join-Path $PackageRoot "tests\test_issue130_opp0119_fork.py"),
        (Join-Path $PackageRoot "tests\test_issue130_professional_role_chooser_probe.py"),
        (Join-Path $PackageRoot "tests\test_issue130_professional_role_query_probe.py"),
        (Join-Path $PackageRoot "tests\test_issue130_professional_role_selection_preview.py"),
        (Join-Path $PackageRoot "tests\test_issue130_professional_role_commit.py"),
        (Join-Path $PackageRoot "tests\test_hh_application_submit_surface.py"),
        (Join-Path $RepoRoot "tools\jobsync_quality\tests\test_submission_snapshot.py"),
        (Join-Path $RepoRoot "tools\jobsync_quality\tests\test_full_visible_submission_snapshot.py")
    ) -FailureCode "ISSUE130_CANONICAL_READBACK_TARGETED_TESTS_FAILED" | Write-Host

    Invoke-Native -FilePath $Python -Arguments @(
        "-m", "resume_adaptation.issue130_canonical_readback"
    ) -FailureCode "ISSUE130_CANONICAL_READBACK_FAILED" | Write-Host
}
finally {
    $env:PYTHONPATH = $SavedPythonPath
}
