[CmdletBinding()]
param(
    [string]$M1ReportPath,
    [string]$P1InputPath,
    [string]$VerificationRoot
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$ReceiptDir = Join-Path $PackageRoot ".runtime"
$ReceiptPath = Join-Path $ReceiptDir "m2_foundation_exact_head_receipt.json"
$BridgeOutputPath = Join-Path $ReceiptDir "m2_foundation_live_dry_run.json"
$M1ReceiptPath = Join-Path $ReceiptDir "m1_exact_head_receipt.json"
$M1Runner = Join-Path $PSScriptRoot "verify_m1.ps1"
$RepositoryName = "RomanShe19/job-search-os"
$ExpectedM1ReportSha256 = "427ac0fa6028be427fc2088430fc78996110742730708ea9b0d072a86707851d"
$ExpectedP1InputSha256 = "8b41400863fd4b798783efa880df630a9bfb0e320a7f25ff143b45c910d3a722"

if ([string]::IsNullOrWhiteSpace($M1ReportPath)) {
    $M1ReportPath = Join-Path $ReceiptDir "p1-dry-run-v5.json"
}
if ([string]::IsNullOrWhiteSpace($P1InputPath)) {
    $P1InputPath = Join-Path $env:LOCALAPPDATA "JobSearchOS\resume-adaptation-eval\p1-input-2026-09-10.json"
}
if ([string]::IsNullOrWhiteSpace($VerificationRoot)) {
    $VerificationRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\hh_verification"
}

$VerificationIds = @(
    "verify-20260908T163704-849fcddb",
    "verify-20260908T200425-5a307f20",
    "verify-20260908T200425-fa8c867a",
    "verify-20260909T061647-22ce973f",
    "verify-20260909T061647-286cd937",
    "verify-20260909T061647-5871f54d",
    "verify-20260909T061647-60b2adb3",
    "verify-20260909T061647-7221f191",
    "verify-20260909T061647-78d50516",
    "verify-20260909T061647-81e6fc79",
    "verify-20260909T061647-82e1c105",
    "verify-20260909T061647-90fe0831",
    "verify-20260909T061647-96eb0ee5",
    "verify-20260909T061647-b655812c",
    "verify-20260909T061647-bbf04453",
    "verify-20260909T061647-c5ef4a39",
    "verify-20260909T061647-d26db67a",
    "verify-20260909T061647-dc551a71",
    "verify-20260909T112529-11860d21",
    "verify-20260909T112529-15490946",
    "verify-20260909T112529-23b1593e",
    "verify-20260909T112529-57b82978",
    "verify-20260909T112529-5a21f017",
    "verify-20260909T112529-70805653",
    "verify-20260909T112529-85c0f49b",
    "verify-20260909T112529-918772a3",
    "verify-20260909T112529-9d051cbc",
    "verify-20260909T112529-a3818f61",
    "verify-20260909T112529-a46f9f86",
    "verify-20260909T112529-ad8702a9",
    "verify-20260909T112529-b4a2a731",
    "verify-20260909T112529-bbc6c769",
    "verify-20260909T112529-c8aa24b6",
    "verify-20260909T112529-f29cfe65",
    "verify-20260909T112529-fb0cbdef"
)

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = @(& git @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw "GIT_COMMAND_FAILED: git $($Arguments -join ' ')"
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)
    New-Item -ItemType Directory -Force -Path $ReceiptDir | Out-Null
    $json = $Receipt | ConvertTo-Json -Depth 10
    [System.IO.File]::WriteAllText(
        $ReceiptPath,
        $json + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
}

function Assert-FileHash {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Expected,
        [Parameter(Mandatory = $true)][string]$Label
    )
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "${Label}_MISSING: $Path"
    }
    $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Expected) {
        throw "${Label}_SHA256_MISMATCH: $actual"
    }
    return $actual
}

function New-Step {
    param(
        [string]$Name,
        [bool]$Passed,
        [string]$Detail
    )
    return [ordered]@{
        name = $Name
        passed = $Passed
        detail = $Detail
        completed_at = [DateTimeOffset]::UtcNow.ToString("o")
    }
}

Push-Location $PackageRoot
try {
    $receipt = [ordered]@{
        schema_version = 1
        repository = $RepositoryName
        generated_at = [DateTimeOffset]::UtcNow.ToString("o")
        state = "STARTED"
        head_sha = $null
        worktree_clean = $false
        m1_report_sha256 = $null
        p1_input_sha256 = $null
        bridge_report_sha256 = $null
        candidate_count = $null
        blocked_count = $null
        freshness_expired_count = $null
        external_write_count = $null
        verification_id_count = $VerificationIds.Count
        steps = @()
        note = "M2 foundation runner is zero-write for external application state."
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        if ((Resolve-Path $repoTop).Path -ne $RepoRoot) {
            throw "M2_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "M2_HEAD_SHA_INVALID"
        }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            throw "M2_WORKTREE_DIRTY"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_preflight" -Passed $true -Detail $headSha

        $m1Hash = Assert-FileHash -Path $M1ReportPath -Expected $ExpectedM1ReportSha256 -Label "M1_REPORT"
        $inputHash = Assert-FileHash -Path $P1InputPath -Expected $ExpectedP1InputSha256 -Label "P1_INPUT"
        $receipt.m1_report_sha256 = $m1Hash
        $receipt.p1_input_sha256 = $inputHash
        $receipt.steps += New-Step -Name "accepted_source_hashes" -Passed $true -Detail "M1 report + P1 input hashes matched"

        $m1Process = Start-Process `
            -FilePath "powershell.exe" `
            -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $M1Runner) `
            -Wait `
            -PassThru `
            -NoNewWindow
        if ($m1Process.ExitCode -ne 0) {
            throw "M2_M1_EXACT_HEAD_GATE_FAILED:$($m1Process.ExitCode)"
        }
        if (-not (Test-Path -LiteralPath $M1ReceiptPath -PathType Leaf)) {
            throw "M2_M1_RECEIPT_MISSING"
        }
        $m1Receipt = Get-Content -LiteralPath $M1ReceiptPath -Raw | ConvertFrom-Json
        if ($m1Receipt.state -ne "PASS" -or $m1Receipt.head_sha -ne $headSha -or -not $m1Receipt.worktree_clean) {
            throw "M2_M1_RECEIPT_INVALID"
        }
        $receipt.steps += New-Step -Name "compile_pytest_ruff_exact_head" -Passed $true -Detail "verify_m1.ps1 PASS on same head"

        # Use a fresh, isolated venv per exact head. Do not expose global/site-user
        # editable hooks: a stale hh_retrieval editable install previously caused a
        # package-path provenance mismatch. Both runtime packages have zero declared
        # dependencies, so exact source paths can be injected without pip/index I/O.
        $shortSha = $headSha.Substring(0, 12)
        $venvRoot = Join-Path $env:LOCALAPPDATA "JobSearchOS\venvs\resume-adaptation-m2-$shortSha"
        $venvPython = Join-Path $venvRoot "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            & python -m venv $venvRoot
            if ($LASTEXITCODE -ne 0) {
                throw "M2_VENV_CREATE_FAILED:$LASTEXITCODE"
            }
        }
        $env:PYTHONPATH = $null
        $env:PYTHONNOUSERSITE = "1"
        $sitePackagesOutput = @(& $venvPython -c "import site; print(site.getsitepackages()[0])" 2>&1)
        if ($LASTEXITCODE -ne 0 -or $sitePackagesOutput.Count -ne 1) {
            throw "M2_VENV_SITE_PACKAGES_RESOLUTION_FAILED"
        }
        $sitePackages = ([string]$sitePackagesOutput[0]).Trim()
        if ([string]::IsNullOrWhiteSpace($sitePackages) -or -not (Test-Path -LiteralPath $sitePackages -PathType Container)) {
            throw "M2_VENV_SITE_PACKAGES_INVALID:$sitePackages"
        }
        $pthPath = Join-Path $sitePackages "job_search_os_exact_head.pth"
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $RepoRoot "tools\hh_retrieval\src")).Path
        [System.IO.File]::WriteAllText(
            $pthPath,
            $resumeSrc + [Environment]::NewLine + $hhSrc + [Environment]::NewLine,
            [System.Text.UTF8Encoding]::new($false)
        )
        $binding = @(& $venvPython -c "from resume_adaptation.runtime_binding import assert_hh_runtime_package_binding; print(assert_hh_runtime_package_binding())" 2>&1)
        if ($LASTEXITCODE -ne 0) {
            throw "M2_RUNTIME_BINDING_FAILED: $($binding -join ' ')"
        }
        $expectedBinding = (Resolve-Path (Join-Path $RepoRoot "tools\hh_retrieval\src\hh_retrieval")).Path
        $bindingText = (($binding | ForEach-Object { [string]$_ }) -join "`n").Trim()
        if (-not [string]::Equals($bindingText, $expectedBinding, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M2_RUNTIME_BINDING_PATH_MISMATCH:$bindingText"
        }
        $receipt.steps += New-Step -Name "same_checkout_runtime_binding" -Passed $true -Detail $bindingText

        New-Item -ItemType Directory -Force -Path $ReceiptDir | Out-Null
        $bridgeArgs = @(
            "-m", "resume_adaptation.materialization_from_m1_cli",
            $M1ReportPath,
            $P1InputPath,
            "--verification-root", $VerificationRoot,
            "--expected-candidates", "39",
            "--expected-m1-report-sha256", $ExpectedM1ReportSha256,
            "--expected-p1-input-sha256", $ExpectedP1InputSha256,
            "--output", $BridgeOutputPath
        )
        foreach ($verificationId in $VerificationIds) {
            $bridgeArgs += @("--verification-id", $verificationId)
        }
        & $venvPython @bridgeArgs
        if ($LASTEXITCODE -ne 0) {
            throw "M2_OPERATIONAL_BRIDGE_FAILED:$LASTEXITCODE"
        }
        if (-not (Test-Path -LiteralPath $BridgeOutputPath -PathType Leaf)) {
            throw "M2_BRIDGE_REPORT_MISSING"
        }
        $bridge = Get-Content -LiteralPath $BridgeOutputPath -Raw | ConvertFrom-Json
        if ($bridge.write_mode -ne "READ_ONLY") {
            throw "M2_BRIDGE_WRITE_MODE_INVALID:$($bridge.write_mode)"
        }
        if ($bridge.authorization_state -ne "ZERO_WRITE_ONLY") {
            throw "M2_BRIDGE_AUTHORIZATION_STATE_INVALID:$($bridge.authorization_state)"
        }
        if ([int]$bridge.external_write_count -ne 0) {
            throw "M2_BRIDGE_EXTERNAL_WRITE_COUNT_NONZERO:$($bridge.external_write_count)"
        }
        if ([int]$bridge.candidate_count -ne 39) {
            throw "M2_BRIDGE_CANDIDATE_COUNT_INVALID:$($bridge.candidate_count)"
        }
        if ([int]$bridge.summary.blocked -ne 39) {
            throw "M2_BRIDGE_BLOCKED_COUNT_INVALID:$($bridge.summary.blocked)"
        }
        $freshnessExpired = 0
        foreach ($item in @($bridge.items)) {
            $blockers = @($item.blockers)
            if ($blockers -contains "FRESHNESS_EXPIRED") {
                $freshnessExpired += 1
            }
            else {
                throw "M2_BRIDGE_ITEM_NOT_FRESHNESS_BLOCKED:$($item.opportunity_id)"
            }
            if ([bool]$item.requires_hh_write) {
                throw "M2_BRIDGE_BLOCKED_ITEM_REQUIRES_HH_WRITE:$($item.opportunity_id)"
            }
        }
        if ($freshnessExpired -ne 39) {
            throw "M2_BRIDGE_FRESHNESS_EXPIRED_COUNT_INVALID:$freshnessExpired"
        }
        $receipt.candidate_count = 39
        $receipt.blocked_count = 39
        $receipt.freshness_expired_count = 39
        $receipt.external_write_count = 0
        $receipt.bridge_report_sha256 = (Get-FileHash -LiteralPath $BridgeOutputPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.steps += New-Step -Name "live_39_p1_m1_to_m2_zero_write_bridge" -Passed $true -Detail "39/39 blocked; every item includes FRESHNESS_EXPIRED; external_write_count=0"

        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            throw "M2_HEAD_MOVED_DURING_VERIFICATION"
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            throw "M2_WORKTREE_MUTATED_DURING_VERIFICATION"
        }
        $receipt.steps += New-Step -Name "clean_exact_head_readback" -Passed $true -Detail $headAfter

        $receipt.state = "PASS"
        $receipt.worktree_clean = $true
        $receipt.note = "Exact-head compile/test/lint and the accepted 39-P1 zero-write M1->M2 bridge passed. No external application-state writes occurred."
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "M2 bridge report: $BridgeOutputPath"
        Write-Host "Receipt: $ReceiptPath"
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.note = [string]$_.Exception.Message
        try {
            $receipt.worktree_clean = [string]::IsNullOrWhiteSpace(
                (Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all"))
            )
        }
        catch {
            $receipt.worktree_clean = $false
        }
        Write-Receipt -Receipt $receipt
        [Console]::Error.WriteLine("STOPPED_SAFE: $($receipt.note). Receipt: $ReceiptPath")
        exit 2
    }
}
finally {
    Pop-Location
}
