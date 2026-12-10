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

function Convert-LastJson {
    param(
        [Parameter(Mandatory = $true)][string]$Text,
        [Parameter(Mandatory = $true)][string]$FailureCode
    )
    $line = @($Text -split "`r?`n" | Where-Object { $_.Trim().StartsWith("{") }) | Select-Object -Last 1
    if ([string]::IsNullOrWhiteSpace([string]$line)) { throw $FailureCode }
    try { return ([string]$line | ConvertFrom-Json) }
    catch { throw $FailureCode }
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
        (Join-Path $PackageRoot "tests\test_hh_application_submit_surface.py"),
        (Join-Path $RepoRoot "tools\jobsync_quality\tests\test_submission_snapshot.py"),
        (Join-Path $RepoRoot "tools\jobsync_quality\tests\test_full_visible_submission_snapshot.py")
    ) -FailureCode "ISSUE130_CORRECTED_PATH_TESTS_FAILED" | Write-Host

    # The technical canonical title was already persisted and authenticated on the
    # previous run. Resume from readback; do not create another title write.
    $readbackText = Invoke-Native -FilePath $Python -Arguments @(
        "-m", "resume_adaptation.issue130_canonical_readback"
    ) -FailureCode "ISSUE130_CANONICAL_READBACK_EXEC_FAILED"
    Write-Host $readbackText
    $readback = Convert-LastJson -Text $readbackText -FailureCode "ISSUE130_CANONICAL_READBACK_JSON_INVALID"
    if ([int]$readback.http_status -ne 200) {
        throw "ISSUE130_CANONICAL_READBACK_HTTP_INVALID"
    }

    $verifyText = Invoke-Native -FilePath $Python -Arguments @(
        "-m", "resume_adaptation.issue130_canonical_verify"
    ) -FailureCode "ISSUE130_CANONICAL_VERIFY_EXEC_FAILED"
    Write-Host $verifyText
    $verify = Convert-LastJson -Text $verifyText -FailureCode "ISSUE130_CANONICAL_VERIFY_JSON_INVALID"
    if ([string]$verify.state -ne "PASS_CANONICAL_BASE_PARITY") {
        $detailParts = @()
        if ($verify.PSObject.Properties.Name -contains "diffs") {
            $detailParts += @($verify.diffs)
        }
        if ($verify.PSObject.Properties.Name -contains "platform_representation_gaps") {
            $detailParts += @($verify.platform_representation_gaps)
        }
        if ($verify.PSObject.Properties.Name -contains "error") {
            $detailParts += [string]$verify.error
        }
        $detail = @($detailParts | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) }) -join ","
        if ([string]::IsNullOrWhiteSpace($detail)) { $detail = [string]$verify.state }
        throw ("ISSUE130_CANONICAL_PARITY_BLOCKED:" + $detail)
    }
    if (
        [int]$verify.counts.experience -ne 5 -or
        [int]$verify.counts.skills -ne 28 -or
        [int]$verify.counts.education -ne 1 -or
        [int]$verify.counts.courses -ne 4 -or
        [int]$verify.counts.languages -ne 2
    ) {
        throw "ISSUE130_CANONICAL_REQUIRED_COUNTS_INVALID"
    }

    $liveText = Invoke-Native -FilePath $Python -Arguments @(
        "-m", "resume_adaptation.issue130_opp0119_live"
    ) -FailureCode "ISSUE130_OPP0119_LIVE_PATH_FAILED"
    Write-Host $liveText
    $live = Convert-LastJson -Text $liveText -FailureCode "ISSUE130_OPP0119_LIVE_JSON_INVALID"
    if ([string]$live.state -ne "PASS_ISSUE130_CANONICAL_AND_OPP0119_FORK_VERIFIED") {
        $liveDetail = [string]$live.state
        if ($live.PSObject.Properties.Name -contains "error") {
            $liveDetail = [string]$live.error
        }
        throw ("ISSUE130_OPP0119_LIVE_NOT_PASS:" + $liveDetail)
    }
    if ([string]$live.pre_send.blocker -ne "ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE") {
        throw "ISSUE130_PRE_SEND_COVER_BLOCKER_DRIFT"
    }
    if ([int]$live.application_submissions -ne 0) { throw "ISSUE130_SUBMISSION_COUNT_NONZERO" }
    if ([int]$live.pipeline_writes -ne 0) { throw "ISSUE130_PIPELINE_WRITE_COUNT_NONZERO" }
    if ([int]$live.applicationlog_writes -ne 0) { throw "ISSUE130_APPLICATIONLOG_WRITE_COUNT_NONZERO" }
    if ([int]$live.historical_resume_mutations -ne 0) { throw "ISSUE130_HISTORICAL_MUTATION_COUNT_NONZERO" }

    [pscustomobject]@{
        state = "PASS_ISSUE130_CORRECTED_LIVE_PATH"
        head = $Head
        canonical_full_visible_hash = [string]$verify.full_visible_hash
        fork_fingerprint = [string]$live.fork.fingerprint
        fork_full_visible_hash = [string]$live.fork.full_visible_hash
        fork_creation_mode = [string]$live.fork.creation_mode
        pre_send_blocker = [string]$live.pre_send.blocker
        application_submissions = 0
        pipeline_writes = 0
        applicationlog_writes = 0
        historical_resume_mutations = 0
    } | ConvertTo-Json -Compress | Write-Host
}
finally {
    $env:PYTHONPATH = $SavedPythonPath
}
