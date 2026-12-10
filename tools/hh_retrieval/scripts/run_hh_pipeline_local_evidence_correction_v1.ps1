param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [Parameter(Mandatory = $true)]
    [string]$PythonPath
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0

$RequiredBase = "4a0edc845784960e04dcdcecbee7b6c7cd923b66"
$InvalidRemoteCommits = @(
    "f7df5941b9713f38854249373fa774cf3b81432a",
    "898f60a8d3d0877c0d2ece9b2c3c4ff6a456370a",
    "5f37a3f65b06c5344368cdbb8c9188a59b2f9a22",
    "5b8b99caba1b7ce58cb3ddefd15d6d86d7282923",
    "cd0f43bcf6f1998690ed16230502057976fa4fe8",
    "4ce5ec0ab83c7d2bc13e05e6d21b79b7bcb18361"
)
$AllowedChanged = @(
    "research/process/HH_PIPELINE_LOCAL_EVIDENCE_ARCHITECTURE_CORRECTION_2026-09-22.md",
    "tools/hh_retrieval/scripts/run_hh_pipeline_local_evidence_correction_v1.ps1",
    "tools/hh_retrieval/tests/test_pipeline_architecture_guard.py"
)
$ProtectedProductionFiles = @(
    "tools/hh_retrieval/config/qualification.example.json",
    "tools/hh_retrieval/pyproject.toml",
    "tools/hh_retrieval/src/hh_retrieval/pipeline_refresh.py",
    "tools/hh_retrieval/src/hh_retrieval/qualification_config.py"
)

if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) {
    throw ("WINDOWS_POWERSHELL_5_1_REQUIRED actual=" + $PSVersionTable.PSVersion.ToString())
}

$gitCommands = @(Get-Command git.exe -CommandType Application -All -ErrorAction SilentlyContinue)
if ($gitCommands.Count -eq 0) {
    $gitCommands = @(Get-Command git -CommandType Application -All -ErrorAction SilentlyContinue)
}
if ($gitCommands.Count -eq 0) {
    throw "GIT_NOT_FOUND"
}
$GitExe = [string]$gitCommands[0].Source
if ([string]::IsNullOrWhiteSpace($GitExe) -or -not (Test-Path -LiteralPath $GitExe -PathType Leaf)) {
    throw "GIT_PATH_INVALID"
}

if ([string]::IsNullOrWhiteSpace($PythonPath)) {
    throw "PYTHON_PATH_EMPTY"
}
$PythonExe = [IO.Path]::GetFullPath($PythonPath)
if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw ("PYTHON_PATH_NOT_FOUND " + $PythonExe)
}

$repoOutput = @(& $GitExe -C $PSScriptRoot rev-parse --show-toplevel)
if ($LASTEXITCODE -ne 0) {
    throw "GIT_REPO_RESOLUTION_FAILED"
}
$RepoRoot = ($repoOutput -join "`n").Trim()
if ([string]::IsNullOrWhiteSpace($RepoRoot) -or -not (Test-Path -LiteralPath $RepoRoot -PathType Container)) {
    throw "REPO_ROOT_INVALID"
}

$runnerPath = Join-Path $RepoRoot "tools\hh_retrieval\scripts\run_hh_pipeline_local_evidence_correction_v1.ps1"
if (-not (Test-Path -LiteralPath $runnerPath -PathType Leaf)) {
    throw "RUNNER_NOT_FOUND"
}
$tokens = $null
$parseErrors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile(
    $runnerPath,
    [ref]$tokens,
    [ref]$parseErrors
)
if ($parseErrors.Count -ne 0) {
    $messages = (($parseErrors | ForEach-Object { $_.Message }) -join " | ")
    throw ("POWERSHELL_PARSE_FAILED " + $messages)
}

$headOutput = @(& $GitExe -C $RepoRoot rev-parse HEAD)
if ($LASTEXITCODE -ne 0) {
    throw "GIT_HEAD_READ_FAILED"
}
$Head = ($headOutput -join "`n").Trim()
if ($Head -ne $ExpectedHead) {
    throw ("EXACT_HEAD_MISMATCH expected=" + $ExpectedHead + " actual=" + $Head)
}

& $GitExe -C $RepoRoot merge-base --is-ancestor $RequiredBase $Head
if ($LASTEXITCODE -ne 0) {
    throw "REQUIRED_BASE_ANCESTRY_FAILED"
}

foreach ($invalidCommit in $InvalidRemoteCommits) {
    & $GitExe -C $RepoRoot merge-base --is-ancestor $invalidCommit $Head
    $ancestorExit = $LASTEXITCODE
    if ($ancestorExit -eq 0) {
        throw ("INVALID_REMOTE_PIPELINE_COMMIT_PRESENT " + $invalidCommit)
    }
    if ($ancestorExit -ne 1) {
        throw ("INVALID_REMOTE_PIPELINE_ANCESTRY_CHECK_FAILED commit=" + $invalidCommit + " exit=" + $ancestorExit)
    }
}

$statusOutput = @(& $GitExe -C $RepoRoot status --porcelain --untracked-files=no)
if ($LASTEXITCODE -ne 0) {
    throw "GIT_STATUS_FAILED"
}
if ($statusOutput.Count -ne 0) {
    throw ("TRACKED_WORKTREE_DIRTY " + ($statusOutput -join " | "))
}

$changedOutput = @(& $GitExe -C $RepoRoot diff --name-only ($RequiredBase + "..." + $Head))
if ($LASTEXITCODE -ne 0) {
    throw "CHANGED_FILES_READ_FAILED"
}
$changedFiles = @($changedOutput | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
foreach ($path in $changedFiles) {
    if ($AllowedChanged -notcontains $path) {
        throw ("UNEXPECTED_CHANGED_FILE " + $path)
    }
}
foreach ($path in $AllowedChanged) {
    if ($changedFiles -notcontains $path) {
        throw ("MISSING_EXPECTED_CHANGED_FILE " + $path)
    }
}

foreach ($path in $ProtectedProductionFiles) {
    & $GitExe -C $RepoRoot diff --quiet $RequiredBase $Head -- $path
    if ($LASTEXITCODE -ne 0) {
        throw ("PROTECTED_PRODUCTION_FILE_DRIFT " + $path)
    }
}

$packageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$sourcePath = Join-Path $packageRoot "src\hh_retrieval\pipeline_refresh.py"
$pyprojectPath = Join-Path $packageRoot "pyproject.toml"
$configPath = Join-Path $packageRoot "config\qualification.example.json"
foreach ($path in @($sourcePath, $pyprojectPath, $configPath)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw ("REQUIRED_FILE_MISSING " + $path)
    }
}

$sourceText = Get-Content -LiteralPath $sourcePath -Raw
$pyprojectText = Get-Content -LiteralPath $pyprojectPath -Raw
$configText = Get-Content -LiteralPath $configPath -Raw
foreach ($token in @(
    "google.auth",
    "AuthorizedSession",
    "sheets.googleapis.com",
    "spreadsheets.readonly"
)) {
    if ($sourceText -match [regex]::Escape($token)) {
        throw ("GOOGLE_SHEETS_RUNTIME_PATH_REINTRODUCED " + $token)
    }
}
if ($pyprojectText -match [regex]::Escape("google-auth")) {
    throw "GOOGLE_AUTH_DEPENDENCY_REINTRODUCED"
}
if ($configText -notmatch [regex]::Escape('"pipeline_refresh_source"')) {
    throw "LOCAL_PIPELINE_REFRESH_SOURCE_REMOVED"
}

$versionOutput = @(& $PythonExe -c "import sys; print('.'.join(map(str, sys.version_info[:3]))); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)")
if ($LASTEXITCODE -ne 0) {
    throw "PYTHON_3_11_REQUIRED"
}
$PythonVersion = ($versionOutput -join "`n").Trim()

Push-Location $packageRoot
try {
    & $PythonExe -m compileall -q src tests scripts
    if ($LASTEXITCODE -ne 0) {
        throw "COMPILEALL_FAILED"
    }

    $targeted = @(
        "-m", "pytest", "-q",
        "tests/test_pipeline_architecture_guard.py",
        "tests/test_pipeline_refresh.py",
        "tests/test_qualification_config.py",
        "tests/test_process_cli.py"
    )
    & $PythonExe @targeted
    if ($LASTEXITCODE -ne 0) {
        throw "TARGETED_PYTEST_FAILED"
    }
    Write-Output "HH_PIPELINE_LOCAL_EVIDENCE_TARGETED_PASS"

    & $PythonExe -m pytest -q
    if ($LASTEXITCODE -ne 0) {
        throw "FULL_HH_PYTEST_FAILED"
    }

    & $PythonExe -m ruff check .
    if ($LASTEXITCODE -ne 0) {
        throw "RUFF_FAILED"
    }
    Write-Output "HH_PIPELINE_LOCAL_EVIDENCE_FULL_PASS"

    $preflight = @(
        "-m", "pytest", "-q",
        "tests/test_pipeline_refresh.py::test_fresh_configured_snapshot_requires_no_refresh_source",
        "tests/test_pipeline_refresh.py::test_stale_target_is_atomically_refreshed_from_newer_fresh_source",
        "tests/test_pipeline_refresh.py::test_newer_malformed_refresh_source_blocks_fresh_older_target",
        "tests/test_pipeline_refresh.py::test_same_timestamp_different_digest_fails_closed",
        "tests/test_pipeline_refresh.py::test_stale_target_and_stale_source_fail_closed_without_touching_target",
        "tests/test_pipeline_refresh.py::test_future_dated_refresh_source_cannot_create_false_freshness",
        "tests/test_pipeline_architecture_guard.py::test_local_refresh_succeeds_even_when_google_imports_are_forbidden"
    )
    & $PythonExe @preflight
    if ($LASTEXITCODE -ne 0) {
        throw "LOCAL_PIPELINE_PREFLIGHT_FAILED"
    }
    Write-Output "HH_PIPELINE_LOCAL_EVIDENCE_PREFLIGHT_PASS"
}
finally {
    Pop-Location
}

$postHeadOutput = @(& $GitExe -C $RepoRoot rev-parse HEAD)
if ($LASTEXITCODE -ne 0) {
    throw "POST_RUN_HEAD_READ_FAILED"
}
$PostHead = ($postHeadOutput -join "`n").Trim()
if ($PostHead -ne $ExpectedHead) {
    throw ("POST_RUN_HEAD_CHANGED expected=" + $ExpectedHead + " actual=" + $PostHead)
}

$postStatusOutput = @(& $GitExe -C $RepoRoot status --porcelain --untracked-files=no)
if ($LASTEXITCODE -ne 0) {
    throw "POST_RUN_STATUS_FAILED"
}
if ($postStatusOutput.Count -ne 0) {
    throw ("POST_RUN_TRACKED_WORKTREE_DIRTY " + ($postStatusOutput -join " | "))
}

Write-Output ("HH_PIPELINE_LOCAL_EVIDENCE_CORRECTION_EXACT_HEAD_PASS head=" + $ExpectedHead + " python=" + $PythonVersion)
