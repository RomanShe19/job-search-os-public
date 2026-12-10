[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PackageRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $PackageRoot "..\..")).Path
$HhPackageRoot = Join-Path $RepoRoot "tools\hh_retrieval"
$RuntimeDir = Join-Path $PackageRoot ".runtime"
$PrivatePacketPath = Join-Path $RuntimeDir "m23_browser_native_resume_observation.local.json"
$ReportPath = Join-Path $RuntimeDir "m24_current_native_mapping_evidence_report.json"
$ReceiptPath = Join-Path $RuntimeDir "m24_current_native_mapping_exact_head_receipt.json"
$ExpectedM23PrivateSha256 = "4cb9e6c14b4a1987dfe16a7d47e1c362c134384ad02bf6410094d3d590383224"

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = @(& git @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw ("GIT_COMMAND_FAILED: git " + ($Arguments -join " "))
    }
    return (($output | ForEach-Object { [string]$_ }) -join "`n").Trim()
}

function Write-Receipt {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Receipt)
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    [System.IO.File]::WriteAllText(
        $ReceiptPath,
        ($Receipt | ConvertTo-Json -Depth 12) + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
}

Push-Location $PackageRoot
try {
    New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    $receipt = [ordered]@{
        schema_version = 1
        repository = "RomanShe19/job-search-os"
        generated_at = [DateTimeOffset]::UtcNow.ToString("o")
        state = "STARTED"
        head_sha = $null
        worktree_clean = $false
        source_m23_private_packet_sha256 = $null
        report_sha256 = $null
        required_section_count = $null
        exact_structural_field_mapping_count = $null
        presentation_mapping_ready_count = $null
        native_field_presentation_mapping_complete = $false
        unresolved_sections = @()
        external_write_count = 0
        pipeline_write_count = 0
        hh_mutation_count = 0
        materialization_authority = $false
        mutation_authority = $false
        steps = @()
    }

    try {
        $headSha = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $repoTop = Invoke-GitText -Arguments @("rev-parse", "--show-toplevel")
        $status = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($headSha -notmatch "^[0-9a-f]{40}$") { throw "M24_HEAD_SHA_INVALID" }
        if (-not [string]::Equals((Resolve-Path $repoTop).Path, $RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "M24_REPO_ROOT_IDENTITY_MISMATCH"
        }
        if (-not [string]::IsNullOrWhiteSpace($status)) { throw "M24_WORKTREE_DIRTY" }
        $receipt.head_sha = $headSha
        $receipt.worktree_clean = $true
        $receipt.steps += [ordered]@{ name = "clean_exact_head_preflight"; passed = $true; detail = $headSha }

        if (-not (Test-Path -LiteralPath $PrivatePacketPath -PathType Leaf)) { throw "M24_M23_PRIVATE_PACKET_MISSING" }
        $privateSha = (Get-FileHash -LiteralPath $PrivatePacketPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($privateSha -ne $ExpectedM23PrivateSha256) { throw ("M24_M23_PRIVATE_PACKET_SHA256_MISMATCH:" + $privateSha) }
        $receipt.source_m23_private_packet_sha256 = $privateSha
        $receipt.steps += [ordered]@{ name = "accepted_m23_private_binding"; passed = $true; detail = "Accepted M23 private packet hash pinned." }

        $pythonCommand = @(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]
        $python = $pythonCommand.Source
        $resumeSrc = (Resolve-Path (Join-Path $PackageRoot "src")).Path
        $hhSrc = (Resolve-Path (Join-Path $HhPackageRoot "src")).Path
        $env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc
        $env:PYTHONNOUSERSITE = "1"
        & $python -m compileall -q src tests
        if ($LASTEXITCODE -ne 0) { throw ("M24_COMPILEALL_FAILED:" + $LASTEXITCODE) }
        & $python -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw ("M24_PYTEST_FAILED:" + $LASTEXITCODE) }
        & $python -m ruff check .
        if ($LASTEXITCODE -ne 0) { throw ("M24_RUFF_FAILED:" + $LASTEXITCODE) }
        $receipt.steps += [ordered]@{ name = "python_quality_gates"; passed = $true; detail = "resume_adaptation compileall + full pytest + ruff PASS" }

        Remove-Item -LiteralPath $ReportPath -Force -ErrorAction SilentlyContinue
        & $python -m resume_adaptation.current_native_mapping_evidence_cli `
            --m23-private-packet $PrivatePacketPath `
            --output $ReportPath
        if ($LASTEXITCODE -ne 0) { throw ("M24_MAPPING_CLI_FAILED:" + $LASTEXITCODE) }
        if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) { throw "M24_REPORT_MISSING" }

        $rawReport = Get-Content -LiteralPath $ReportPath -Raw -Encoding UTF8
        $report = $rawReport | ConvertFrom-Json
        if (
            $report.state -ne "PASS" -or
            $report.source_contract_ref -ne "current-hh-native-field-presentation-mapping-v1" -or
            $report.source_m23_private_packet_sha256 -ne $ExpectedM23PrivateSha256 -or
            [int]$report.sample_count -ne 3 -or
            [int]$report.required_section_count -ne 7 -or
            [int]$report.native_content_identity_ready_count -ne 0 -or
            [int]$report.expected_content_hash_ready_count -ne 0 -or
            [int]$report.inventory_version_identity_ready_count -ne 0 -or
            [int]$report.write_surface_ready_count -ne 0 -or
            [int]$report.post_write_readback_ready_count -ne 0 -or
            [int]$report.ready_for_explicit_authorization_count -ne 0 -or
            [int]$report.external_write_count -ne 0 -or
            [int]$report.pipeline_write_count -ne 0 -or
            [int]$report.hh_mutation_count -ne 0 -or
            [bool]$report.materialization_authority -or
            [bool]$report.mutation_authority -or
            [bool]$report.serialization_ready
        ) { throw "M24_REPORT_INVALID" }
        if (@($report.sections).Count -ne 7) { throw "M24_SECTION_ACCOUNTING_INVALID" }
        $forbidden = '"(resume_ref|resume_id|exact_url|cookie|authorization|hhtoken|raw_curl|authenticated_html|dpapi|html|text)"\s*:'
        if ($rawReport -match $forbidden) { throw ("M24_REPORT_FORBIDDEN_KEY:" + $Matches[1]) }

        $receipt.report_sha256 = (Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $receipt.required_section_count = [int]$report.required_section_count
        $receipt.exact_structural_field_mapping_count = [int]$report.exact_structural_field_mapping_count
        $receipt.presentation_mapping_ready_count = [int]$report.presentation_mapping_ready_count
        $receipt.native_field_presentation_mapping_complete = [bool]$report.native_field_presentation_mapping_complete
        $receipt.unresolved_sections = @($report.unresolved_sections | ForEach-Object { [string]$_ })
        $receipt.steps += [ordered]@{
            name = "m24_native_mapping_evidence_assessment"
            passed = $true
            detail = ("field={0}/7 presentation={1}/7 complete={2}" -f $receipt.exact_structural_field_mapping_count, $receipt.presentation_mapping_ready_count, $receipt.native_field_presentation_mapping_complete)
        }

        $readbackHead = Invoke-GitText -Arguments @("rev-parse", "HEAD")
        $readbackStatus = Invoke-GitText -Arguments @("status", "--porcelain=v1", "--untracked-files=all")
        if ($readbackHead -ne $headSha) { throw "M24_HEAD_DRIFT" }
        if (-not [string]::IsNullOrWhiteSpace($readbackStatus)) { throw "M24_WORKTREE_DIRTY_AFTER_RUN" }
        $receipt.steps += [ordered]@{ name = "clean_exact_head_readback"; passed = $true; detail = $readbackHead }
        $receipt.state = "PASS"
        Write-Receipt -Receipt $receipt
        Write-Host ($receipt | ConvertTo-Json -Compress -Depth 12)
        exit 0
    }
    catch {
        $receipt.state = "STOPPED_SAFE"
        $receipt.note = [string]$_.Exception.Message
        Write-Receipt -Receipt $receipt
        throw
    }
}
finally {
    Pop-Location
}
