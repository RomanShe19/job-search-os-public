[CmdletBinding()]
param(
    [string]$TargetHead,
    [ValidateSet(
        "ReadOnlyPreflight",
        "ProfessionalRoleChooserProbe",
        "ProfessionalRoleQueryProbe",
        "ProfessionalRoleSelectionPreview",
        "ProfessionalRoleCommit",
        "CloneSurfaceRead",
        "CanonicalCopy",
        "CanonicalReadback",
        "CanonicalTitle",
        "CanonicalVerify",
        "CorrectedLivePath",
        "ForkRecovery",
        "LegacyVerify"
    )]
    [string]$Mode = "ReadOnlyPreflight"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$SourceExtension = Join-Path $RepoRoot "tools\hh_retrieval\browser_extension\phase15_native"
$InnerName = switch ($Mode) {
    "ReadOnlyPreflight" { "run_issue130_read_only_preflight.ps1" }
    "ProfessionalRoleChooserProbe" { "run_issue130_professional_role_chooser_probe.ps1" }
    "ProfessionalRoleQueryProbe" { "run_issue130_professional_role_query_probe.ps1" }
    "ProfessionalRoleSelectionPreview" { "run_issue130_professional_role_selection_preview.ps1" }
    "ProfessionalRoleCommit" { "run_issue130_professional_role_commit.ps1" }
    "CloneSurfaceRead" { "run_issue130_clone_surface_read.ps1" }
    "CanonicalCopy" { "run_issue130_canonical_copy.ps1" }
    "CanonicalReadback" { "run_issue130_canonical_readback.ps1" }
    "CanonicalTitle" { "run_issue130_canonical_title.ps1" }
    "CanonicalVerify" { "run_issue130_canonical_verify.ps1" }
    "CorrectedLivePath" { "run_issue130_corrected_live_path.ps1" }
    "ForkRecovery" { "run_issue130_fork_recovery.ps1" }
    "LegacyVerify" { "run_issue130_legacy_verify.ps1" }
    default { throw "ISSUE130_MODE_INVALID" }
}
$Inner = Join-Path $PSScriptRoot $InnerName
$Files = @(
    "manifest.json",
    "service_worker.js",
    "m23_reload.html",
    "m23_reload.js",
    "m23_wake.html",
    "m23_wake.js",
    "application_wake.html",
    "application_wake.js",
    "application_content.js",
    "issue130_content.js",
    "application_state_bridge.js"
)

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [Parameter(Mandatory = $true)][string]$FailureCode
    )
    $output = @(& $FilePath @Arguments 2>&1)
    $exitCode = $LASTEXITCODE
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
if (-not (Test-Path -LiteralPath $Inner -PathType Leaf)) {
    throw ("ISSUE130_INNER_SCRIPT_MISSING:" + $InnerName)
}

$SavedPythonPath = $env:PYTHONPATH
$BackupRoot = $null
$InstalledExtension = $null
$Original = @{}

try {
    $env:PYTHONPATH = (
        (Join-Path $PackageRoot "src") +
        [IO.Path]::PathSeparator +
        (Join-Path $RepoRoot "tools\hh_retrieval\src")
    )
    $discoveryText = Invoke-Native -FilePath $Python -Arguments @(
        "-m", "resume_adaptation.issue130_installed_extension"
    ) -FailureCode "ISSUE130_EXTENSION_DISCOVERY_FAILED"
    $discovery = $discoveryText | ConvertFrom-Json
    if ([string]$discovery.state -ne "PASS") {
        throw "ISSUE130_EXTENSION_DISCOVERY_INVALID"
    }
    $InstalledExtension = (Resolve-Path -LiteralPath ([string]$discovery.installed_extension_root)).Path
    $SourceExtension = (Resolve-Path -LiteralPath $SourceExtension).Path

    if ($InstalledExtension -ne $SourceExtension) {
        $BackupRoot = Join-Path $env:LOCALAPPDATA (
            "JobSearchOS\issue130-extension-backup-" + $Head.Substring(0, 12)
        )
        if (Test-Path -LiteralPath $BackupRoot) {
            throw "ISSUE130_EXTENSION_BACKUP_ALREADY_EXISTS"
        }
        New-Item -ItemType Directory -Path $BackupRoot | Out-Null

        foreach ($name in $Files) {
            $source = Join-Path $SourceExtension $name
            $target = Join-Path $InstalledExtension $name
            if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
                throw ("ISSUE130_EXTENSION_SOURCE_FILE_MISSING:" + $name)
            }
            $exists = Test-Path -LiteralPath $target -PathType Leaf
            $hash = $null
            if ($exists) {
                $hash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
                Copy-Item -LiteralPath $target -Destination (Join-Path $BackupRoot $name)
            }
            $Original[$name] = [pscustomobject]@{
                Exists = $exists
                Sha256 = $hash
            }
            Copy-Item -LiteralPath $source -Destination $target -Force
            $sourceHash = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash
            $targetHash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
            if ($sourceHash -ne $targetHash) {
                throw ("ISSUE130_EXTENSION_SYNC_HASH_MISMATCH:" + $name)
            }
        }
    }

    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Inner -TargetHead $Head
    if ($LASTEXITCODE -ne 0) {
        throw ("ISSUE130_INNER_SCRIPT_FAILED:" + $Mode + ":" + [string]$LASTEXITCODE)
    }
}
finally {
    $env:PYTHONPATH = $SavedPythonPath
    if ($null -ne $InstalledExtension -and $null -ne $BackupRoot) {
        foreach ($name in $Files) {
            if (-not $Original.ContainsKey($name)) { continue }
            $target = Join-Path $InstalledExtension $name
            $record = $Original[$name]
            if ([bool]$record.Exists) {
                $backup = Join-Path $BackupRoot $name
                if (Test-Path -LiteralPath $backup -PathType Leaf) {
                    Copy-Item -LiteralPath $backup -Destination $target -Force
                    $restored = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
                    if ($restored -ne [string]$record.Sha256) {
                        Write-Error ("ISSUE130_EXTENSION_RESTORE_HASH_MISMATCH:" + $name)
                    }
                }
            }
            elseif (Test-Path -LiteralPath $target -PathType Leaf) {
                Remove-Item -LiteralPath $target -Force
            }
        }
        Remove-Item -LiteralPath $BackupRoot -Recurse -Force
    }
}
