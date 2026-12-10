[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ReceiptDir = Join-Path $PackageRoot ".runtime"
$ReceiptPath = Join-Path $ReceiptDir "m1_exact_head_receipt.json"
$RepositoryName = "RomanShe19/job-search-os"
$MaxOutputLines = 200
$MaxOutputCharsPerLine = 2000

function Convert-ToBoundedLines {
    param([object[]]$Values)

    $lines = @(
        $Values | ForEach-Object {
            $text = [string]$_
            if ($text.Length -gt $MaxOutputCharsPerLine) {
                $text.Substring(0, $MaxOutputCharsPerLine) + "...[truncated]"
            }
            else {
                $text
            }
        }
    )
    if ($lines.Count -le $MaxOutputLines) {
        return $lines
    }
    $start = $lines.Count - $MaxOutputLines
    return @("...[earlier output truncated]"; $lines[$start..($lines.Count - 1)])
}

function Invoke-CapturedCommand {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Executable,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )

    $started = [DateTimeOffset]::UtcNow
    try {
        $output = @(& $Executable @Arguments 2>&1)
        $exitCode = $LASTEXITCODE
        if ($null -eq $exitCode) {
            $exitCode = 0
        }
        return [ordered]@{
            name = $Name
            executable = $Executable
            arguments = $Arguments
            started_at = $started.ToString("o")
            completed_at = [DateTimeOffset]::UtcNow.ToString("o")
            exit_code = [int]$exitCode
            passed = ([int]$exitCode -eq 0)
            output = @(Convert-ToBoundedLines -Values $output)
        }
    }
    catch {
        return [ordered]@{
            name = $Name
            executable = $Executable
            arguments = $Arguments
            started_at = $started.ToString("o")
            completed_at = [DateTimeOffset]::UtcNow.ToString("o")
            exit_code = -1
            passed = $false
            output = @([string]$_.Exception.Message)
        }
    }
}

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)

    $result = Invoke-CapturedCommand -Name "git" -Executable "git" -Arguments $Arguments
    if (-not $result.passed) {
        throw "GIT_COMMAND_FAILED: git $($Arguments -join ' ')"
    }
    return (($result.output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)

    New-Item -ItemType Directory -Force -Path $ReceiptDir | Out-Null
    $json = $Receipt | ConvertTo-Json -Depth 8
    [System.IO.File]::WriteAllText(
        $ReceiptPath,
        $json + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
}

function Write-Stderr {
    param([Parameter(Mandatory = $true)][string]$Message)
    [Console]::Error.WriteLine($Message)
}

Push-Location $PackageRoot
try {
    $generatedAt = [DateTimeOffset]::UtcNow.ToString("o")
    $receipt = [ordered]@{
        schema_version = 1
        repository = $RepositoryName
        generated_at = $generatedAt
        state = "STARTED"
        head_sha = $null
        branch = $null
        worktree_clean = $false
        exact_checkout_pythonpath = $null
        commands = @()
        note = "Receipt proves only the commands recorded here on the captured clean exact HEAD."
    }

    try {
        $repoRoot = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $branch = Invoke-GitText -Arguments @("branch", "--show-current")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")

        $resolvedRepoRoot = (Resolve-Path $repoRoot).Path
        $expectedPackageRoot = (Resolve-Path (Join-Path $resolvedRepoRoot "tools\resume_adaptation")).Path
        if (-not [string]::Equals(
            $PackageRoot,
            $expectedPackageRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            throw "PACKAGE_ROOT_IDENTITY_MISMATCH"
        }
        if ($headSha -notmatch "^[0-9a-f]{40}$") {
            throw "HEAD_SHA_INVALID"
        }

        $receipt.head_sha = $headSha
        $receipt.branch = $branch
        $receipt.worktree_clean = [string]::IsNullOrWhiteSpace($status)
        if (-not $receipt.worktree_clean) {
            $receipt.state = "STOPPED_DIRTY"
            $receipt.note = "Exact-head verification requires a clean Git worktree before any gate command runs."
            Write-Receipt -Receipt $receipt
            Write-Stderr "STOPPED_DIRTY: clean the worktree before exact-head verification. Receipt: $ReceiptPath"
            exit 2
        }

        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $resolvedRepoRoot "tools\hh_retrieval\src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"
        $receipt.exact_checkout_pythonpath = @($resumeSrc, $hhSrc)

        $commands = @(
            [ordered]@{ name = "python_version"; executable = "python"; arguments = @("--version") },
            [ordered]@{ name = "exact_checkout_import_binding"; executable = "python"; arguments = @("-m", "resume_adaptation.exact_checkout_probe") },
            [ordered]@{ name = "compileall"; executable = "python"; arguments = @("-m", "compileall", "-q", "src", "tests") },
            [ordered]@{ name = "pytest"; executable = "python"; arguments = @("-m", "pytest", "-q") },
            [ordered]@{ name = "ruff_version"; executable = "python"; arguments = @("-m", "ruff", "--version") },
            [ordered]@{ name = "ruff"; executable = "python"; arguments = @("-m", "ruff", "check", ".") }
        )

        $results = @()
        $failed = $false
        foreach ($command in $commands) {
            $result = Invoke-CapturedCommand `
                -Name $command.name `
                -Executable $command.executable `
                -Arguments $command.arguments
            $results += $result
            if (-not $result.passed) {
                $failed = $true
                break
            }
        }

        $receipt.commands = $results
        $headAfter = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $statusAfter = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headAfter -ne $headSha) {
            $receipt.state = "FAIL_HEAD_MOVED"
            $receipt.note = "Git HEAD changed while verification commands were running."
            Write-Receipt -Receipt $receipt
            Write-Stderr "FAIL_HEAD_MOVED. Receipt: $ReceiptPath"
            exit 3
        }
        if (-not [string]::IsNullOrWhiteSpace($statusAfter)) {
            $receipt.state = "FAIL_WORKTREE_MUTATED"
            $receipt.note = "Tracked/untracked non-ignored files changed while verification commands were running."
            Write-Receipt -Receipt $receipt
            Write-Stderr "FAIL_WORKTREE_MUTATED. Receipt: $ReceiptPath"
            exit 4
        }

        if ($failed) {
            $failedCommand = @($results | Where-Object { -not $_.passed } | Select-Object -First 1)
            $failedName = if ($failedCommand.Count -eq 1) { [string]$failedCommand[0].name } else { "unknown" }
            $receipt.state = "FAIL"
            $receipt.note = "Exact-head verification command failed: $failedName. See commands[].output for bounded diagnostics."
            Write-Receipt -Receipt $receipt
            Write-Stderr "M1 verification failed at $failedName. Receipt: $ReceiptPath"
            exit 1
        }

        $receipt.state = "PASS"
        $receipt.note = "Exact-checkout import binding, compileall, pytest and Ruff passed on the captured clean exact HEAD."
        Write-Receipt -Receipt $receipt
        Write-Host "PASS $headSha"
        Write-Host "Receipt: $ReceiptPath"
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.note = [string]$_.Exception.Message
        Write-Receipt -Receipt $receipt
        Write-Stderr "STOPPED_SAFE: $($_.Exception.Message). Receipt: $ReceiptPath"
        exit 5
    }
}
finally {
    Pop-Location
}
