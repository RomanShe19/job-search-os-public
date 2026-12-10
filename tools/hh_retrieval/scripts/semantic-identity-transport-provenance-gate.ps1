param(
    [Parameter(Mandatory = $true)]
    [string]$ExpectedHead,
    [string]$TargetOperation = "op-hh-inc-20260908T114340-e398b35fd7"
)

$ErrorActionPreference = "Stop"
$ProvenSchemaHead = "44f02bbddeb0110912ceaca05a855a36e7a25493"
$ProvenContractDigest = "sha256:988d54a197cd20f4fa5046b5521b3de1863a4a3df07fbf51e9462f0c50d6aa44"
$ProvenSchemaBytes = 1367
$KeyedPath = "tools/hh_retrieval/src/hh_retrieval/qualification_codex_keyed.py"

function Fail-Gate([string]$Reason) {
    Write-Output "HH_SEMANTIC_IDENTITY_PROVENANCE_GATE_STOPPED_SAFE reason=$Reason head=$ExpectedHead operation=$TargetOperation"
    exit 2
}

$RepoRoot = (& git rev-parse --show-toplevel).Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($RepoRoot)) {
    Fail-Gate "REPO_ROOT_NOT_FOUND"
}
Set-Location -LiteralPath $RepoRoot

$Dirty = @(& git status --porcelain --untracked-files=no)
if ($LASTEXITCODE -ne 0) { Fail-Gate "GIT_STATUS_FAILED" }
if ($Dirty.Count -gt 0) {
    $Dirty | ForEach-Object { Write-Output "TRACKED_DIRTY $_" }
    Fail-Gate "TRACKED_WORKTREE_DIRTY"
}

$Actual = (& git rev-parse HEAD).Trim()
if ($Actual -ne $ExpectedHead) {
    Write-Output "EXPECTED_HEAD=$ExpectedHead"
    Write-Output "ACTUAL_HEAD=$Actual"
    Fail-Gate "CHECKOUT_HEAD_MISMATCH"
}

$ProvenBlob = (& git rev-parse "$ProvenSchemaHead`:$KeyedPath").Trim()
if ($LASTEXITCODE -ne 0) { Fail-Gate "PROVEN_SCHEMA_BLOB_UNAVAILABLE" }
$CurrentBlob = (& git rev-parse "$ExpectedHead`:$KeyedPath").Trim()
if ($LASTEXITCODE -ne 0) { Fail-Gate "CURRENT_SCHEMA_BLOB_UNAVAILABLE" }
if ($CurrentBlob -ne $ProvenBlob) {
    Write-Output "PROVEN_SCHEMA_BLOB=$ProvenBlob"
    Write-Output "CURRENT_SCHEMA_BLOB=$CurrentBlob"
    Fail-Gate "LIVE_PROBE_EVIDENCE_NOT_REUSABLE"
}

Push-Location (Join-Path $RepoRoot "tools\hh_retrieval")
$PreviousPythonPath = $env:PYTHONPATH
$SourceRoot = Join-Path (Get-Location) "src"
if ([string]::IsNullOrEmpty($PreviousPythonPath)) {
    $env:PYTHONPATH = $SourceRoot
} else {
    $env:PYTHONPATH = "$SourceRoot;$PreviousPythonPath"
}

try {
    Write-Output "PHASE=COMPILE"
    python -m compileall -q src tests scripts
    if ($LASTEXITCODE -ne 0) { Fail-Gate "COMPILE_FAILED" }

    Write-Output "PHASE=TARGETED_TESTS"
    python -m pytest -q `
        tests/test_qualification_codex_keyed.py `
        tests/test_semantic_failure_taxonomy.py `
        tests/test_verification_qualification_contract_allowlist.py `
        tests/test_qualification_process.py `
        tests/test_hh_repo_harness.py
    if ($LASTEXITCODE -ne 0) { Fail-Gate "TARGETED_TESTS_FAILED" }

    Write-Output "PHASE=FULL_TESTS"
    python -m pytest -q
    if ($LASTEXITCODE -ne 0) { Fail-Gate "FULL_TESTS_FAILED" }

    Write-Output "PHASE=RUFF"
    ruff check .
    if ($LASTEXITCODE -ne 0) { Fail-Gate "RUFF_FAILED" }

    Write-Output "PHASE=LIVE_SCHEMA_EVIDENCE_REUSE"
    $env:HH_PROVEN_CONTRACT_DIGEST = $ProvenContractDigest
    $env:HH_PROVEN_SCHEMA_BYTES = [string]$ProvenSchemaBytes
    $EvidenceReuse = @'
from __future__ import annotations
import json
import os
from hh_retrieval import qualification_codex as base
from hh_retrieval import qualification_codex_keyed as keyed

cards = [
    base._model_card(
        {
            "vacancy_id": "900000001",
            "title": "Delivery Manager",
            "company_name": "Synthetic One",
            "area": "Москва",
            "work_format": "Удаленно",
            "salary": None,
            "published_at": None,
            "updated_at": None,
            "card_excerpt": "IT delivery coordination across engineering teams.",
        }
    ),
    base._model_card(
        {
            "vacancy_id": "900000002",
            "title": "Project Manager",
            "company_name": "Synthetic Two",
            "area": "Москва",
            "work_format": "Удаленно",
            "salary": None,
            "published_at": None,
            "updated_at": None,
            "card_excerpt": "Generic project card with insufficient functional detail.",
        }
    ),
]
schema_bytes = len(base.encode(keyed.response_schema(cards)))
expected_digest = os.environ["HH_PROVEN_CONTRACT_DIGEST"]
expected_bytes = int(os.environ["HH_PROVEN_SCHEMA_BYTES"])
if keyed.CONTRACT_DIGEST != expected_digest:
    raise SystemExit("PROVEN_CONTRACT_DIGEST_DRIFT")
if schema_bytes != expected_bytes:
    raise SystemExit("PROVEN_SCHEMA_BYTES_DRIFT")
print(json.dumps({
    "gate": "KEYED_CODEX_SCHEMA_EVIDENCE_REUSE",
    "pass": True,
    "proven_head": "44f02bbddeb0110912ceaca05a855a36e7a25493",
    "contract_digest": keyed.CONTRACT_DIGEST,
    "schema_bytes": schema_bytes,
    "live_probe_elapsed_ms": 7344,
    "live_probe_runtime_version": "codex-cli 0.150.1",
    "live_probe_model": "gpt-5.6-luna",
    "live_probe_identities_exact_unique": True,
    "live_probe_adapter_ref_preserved": True,
}, ensure_ascii=True, sort_keys=True))
'@
    $EvidenceReuse | python -
    if ($LASTEXITCODE -ne 0) { Fail-Gate "LIVE_SCHEMA_EVIDENCE_REUSE_FAILED" }

    Write-Output "PHASE=LOCAL_CONFIG_READBACK"
    $ConfigReadback = @'
from __future__ import annotations
import json
from hh_retrieval.qualification_config import load_qualification_config
from hh_retrieval.qualification_state import default_qualification_root, validate_qualification_root

expected = ("python", "-m", "hh_retrieval.qualification_codex_keyed")
qroot = validate_qualification_root(default_qualification_root())
config = load_qualification_config(qroot)
payload = {
    "gate": "KEYED_LOCAL_CONFIG_READBACK",
    "semantic_adapter": list(config.semantic_adapter),
    "semantic_workers": config.semantic_workers,
    "jit_limit": config.jit_limit,
    "structured_fact_pack": config.uses_structured_fact_pack,
    "pipeline_refresh_source_configured": config.pipeline_refresh_source is not None,
    "pass": (
        config.semantic_adapter == expected
        and config.semantic_workers == 6
        and config.jit_limit <= 20
        and config.uses_structured_fact_pack
        and config.pipeline_refresh_source is not None
    ),
}
print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
raise SystemExit(0 if payload["pass"] else 7)
'@
    $ConfigReadback | python -
    if ($LASTEXITCODE -ne 0) { Fail-Gate "LOCAL_CONFIG_READBACK_FAILED" }

    $env:HH_GATE_TARGET_OPERATION = $TargetOperation
    $env:HH_GATE_EXPECTED_HEAD = $ExpectedHead

    $ReadbackCode = @'
from __future__ import annotations
import json
import os
from collections import Counter
from hh_retrieval.cohort_receipt import CohortReceiptError, read_cohort_receipt
from hh_retrieval.operator_state import default_runtime_root, validate_runtime_root
from hh_retrieval.qualification_attempt import read_process_attempt, read_process_failure
from hh_retrieval.qualification_codex_keyed import CONTRACT_DIGEST
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_state import (
    default_qualification_root,
    read_qualification_manifest,
    validate_qualification_root,
)
from hh_retrieval.qualification_work_state import read_work_state
from hh_retrieval.verification_obligations import derive_verification_obligations
from hh_retrieval.verification_state import default_verification_root, validate_verification_root

op_id = os.environ["HH_GATE_TARGET_OPERATION"]
oroot = validate_runtime_root(default_runtime_root())
qroot = validate_qualification_root(default_qualification_root())
vroot = validate_verification_root(default_verification_root())
exact = load_candidate_batch_by_operation(oroot, op_id)
cohort = reconcile_candidate_batch(exact, qroot)
coverage = Counter()
refs = []
lifecycle = None
if cohort is not None:
    lifecycle = cohort.get("lifecycle_state")
    versions = cohort.get("candidate_versions")
    refs_raw = cohort.get("qualification_refs")
    if not isinstance(versions, list) or not isinstance(refs_raw, list):
        raise SystemExit("COHORT_INVALID")
    coverage.update(
        item.get("coverage_state") for item in versions if isinstance(item, dict)
    )
    refs = [str(item) for item in refs_raw]
if sum(coverage.values()) != len(exact.source.candidates):
    raise SystemExit("COVERAGE_CONSERVATION_FAILED")
state = read_work_state(qroot)
inventory = derive_verification_obligations(
    operator_root=oroot,
    qualification_root=qroot,
    verification_root=vroot,
    operation_ids=(op_id,),
)
latest_failure = None
incomplete = 0
failure_count = 0
keyed_completed_runs = 0
runs_root = qroot / "runs"
if runs_root.exists() and runs_root.is_dir() and not runs_root.is_symlink():
    failures = []
    for child in runs_root.iterdir():
        if not child.is_dir() or child.is_symlink():
            continue
        attempt_path = child / "process_attempt.json"
        manifest_path = child / "qualification.json"
        if manifest_path.exists():
            try:
                manifest = read_qualification_manifest(qroot, child.name)
            except Exception:
                continue
            if manifest.get("source_operation_id") != op_id:
                continue
            runtime = manifest.get("runtime_metadata")
            if isinstance(runtime, dict) and runtime.get("contract_digest") == CONTRACT_DIGEST:
                keyed_completed_runs += 1
            continue
        if not attempt_path.exists():
            continue
        try:
            attempt = read_process_attempt(qroot, child.name)
        except Exception:
            continue
        if attempt.get("source_operation_id") != op_id:
            continue
        incomplete += 1
        failure_path = child / "process_failure.json"
        if failure_path.exists():
            failure = read_process_failure(qroot, child.name)
            failure_count += 1
            failures.append((str(failure.get("failed_at") or ""), child.name, failure))
    if failures:
        failures.sort(key=lambda item: (item[0], item[1]))
        marker = failures[-1][2]
        latest_failure = {
            "qualification_id": failures[-1][1],
            "failed_at": marker.get("failed_at"),
            "qualification_reason_code": marker.get("qualification_reason_code"),
            "safe_detail_code": marker.get("safe_detail_code"),
        }
receipt = None
try:
    receipt = read_cohort_receipt(qroot, op_id, completed=True)
except CohortReceiptError:
    pass
operation_ids = []
operations_root = oroot / "operations"
if operations_root.exists() and operations_root.is_dir() and not operations_root.is_symlink():
    operation_ids = sorted(
        child.name
        for child in operations_root.iterdir()
        if child.is_dir() and not child.is_symlink()
    )
payload = {
    "gate": "KEYED_PROVENANCE_PRODUCTION_READBACK",
    "expected_head": os.environ["HH_GATE_EXPECTED_HEAD"],
    "operation_id": op_id,
    "candidate_count": len(exact.source.candidates),
    "lifecycle_state": lifecycle,
    "coverage": dict(coverage),
    "coverage_conserved": sum(coverage.values()) == len(exact.source.candidates),
    "qualification_ref_count": len(refs),
    "qualification_refs_unique": len(refs) == len(set(refs)),
    "verification_resolved": int(inventory.resolved_count),
    "verification_no_target": int(inventory.no_target_count),
    "verification_pending": int(inventory.verification_pending),
    "network_blocker": state.get("network_blocker"),
    "incomplete_attempts": incomplete,
    "failure_markers": failure_count,
    "latest_failure": latest_failure,
    "keyed_contract_completed_runs": keyed_completed_runs,
    "complete_receipt_present": receipt is not None,
    "complete_receipt": receipt,
    "operator_operation_ids": operation_ids,
}
print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
'@

    Write-Output "PHASE=PRODUCTION_READBACK_BEFORE"
    $BeforeRaw = $ReadbackCode | python -
    if ($LASTEXITCODE -ne 0) { Fail-Gate "PRODUCTION_READBACK_BEFORE_FAILED" }
    $BeforeRaw | Write-Output
    $Before = $BeforeRaw | ConvertFrom-Json
    if ([int]$Before.candidate_count -ne 4242) { Fail-Gate "CANDIDATE_COUNT_DRIFT" }
    if (-not [bool]$Before.coverage_conserved) { Fail-Gate "COVERAGE_NOT_CONSERVED" }
    if (-not [bool]$Before.qualification_refs_unique) { Fail-Gate "QUALIFICATION_REFS_NOT_UNIQUE" }
    if ($null -ne $Before.network_blocker) { Fail-Gate "NETWORK_BLOCKER_PRESENT" }

    $BeforePending = 0
    if ($null -ne $Before.coverage.PENDING) { $BeforePending = [int]$Before.coverage.PENDING }
    $BeforeCompleted = 0
    if ($null -ne $Before.coverage.SEMANTIC_COMPLETED) { $BeforeCompleted = [int]$Before.coverage.SEMANTIC_COMPLETED }
    $BeforeHistory = 0
    if ($null -ne $Before.coverage.HISTORY_DUPLICATE) { $BeforeHistory = [int]$Before.coverage.HISTORY_DUPLICATE }
    $BeforeKeyed = [int]$Before.keyed_contract_completed_runs
    $BeforeOperations = @($Before.operator_operation_ids)

    if ([bool]$Before.complete_receipt_present -or $BeforePending -eq 0) {
        Write-Output "PRODUCTION_RESUME_SKIPPED saved_cohort_already_terminal_or_no_pending=true"
    } else {
        Write-Output "PHASE=CANONICAL_SAVED_BACKLOG_RESUME"
        $Stdout = Join-Path $env:TEMP "hh-keyed-provenance-resume-stdout-$PID.log"
        $Stderr = Join-Path $env:TEMP "hh-keyed-provenance-resume-stderr-$PID.log"
        Remove-Item -LiteralPath $Stdout,$Stderr -Force -ErrorAction SilentlyContinue
        $Started = Get-Date
        $Process = Start-Process -FilePath "powershell.exe" -ArgumentList @(
            "-NoProfile",
            "-ExecutionPolicy", "Bypass",
            "-File", (Join-Path $RepoRoot "hh.ps1"),
            "process", "--json"
        ) -PassThru -RedirectStandardOutput $Stdout -RedirectStandardError $Stderr
        while (-not $Process.HasExited) {
            Start-Sleep -Seconds 30
            $Process.Refresh()
            $Elapsed = [Math]::Round(((Get-Date) - $Started).TotalSeconds, 1)
            Write-Output "KEYED_PROVENANCE_RESUME_HEARTBEAT elapsed_seconds=$Elapsed operation=$TargetOperation"
        }
        $Process.WaitForExit()
        Write-Output "----- PROCESS STDOUT -----"
        if (Test-Path -LiteralPath $Stdout) { Get-Content -LiteralPath $Stdout }
        Write-Output "----- PROCESS STDERR -----"
        if (Test-Path -LiteralPath $Stderr) { Get-Content -LiteralPath $Stderr }
        Remove-Item -LiteralPath $Stdout,$Stderr -Force -ErrorAction SilentlyContinue
    }

    Write-Output "PHASE=PRODUCTION_READBACK_AFTER"
    $AfterRaw = $ReadbackCode | python -
    if ($LASTEXITCODE -ne 0) { Fail-Gate "PRODUCTION_READBACK_AFTER_FAILED" }
    $AfterRaw | Write-Output
    $After = $AfterRaw | ConvertFrom-Json
    if (-not [bool]$After.coverage_conserved) { Fail-Gate "COVERAGE_NOT_CONSERVED_AFTER" }
    if (-not [bool]$After.qualification_refs_unique) { Fail-Gate "QUALIFICATION_REFS_NOT_UNIQUE_AFTER" }
    if ($null -ne $After.network_blocker) { Fail-Gate "NETWORK_BLOCKER_AFTER" }

    $AfterOperations = @($After.operator_operation_ids)
    $NewOperations = @($AfterOperations | Where-Object { $_ -notin $BeforeOperations })
    if ($NewOperations.Count -gt 0) {
        $NewOperations | ForEach-Object { Write-Output "UNEXPECTED_NEW_OPERATION $_" }
        Fail-Gate "FRESH_RETRIEVAL_DURING_SAVED_RESUME"
    }

    $AfterPending = 0
    if ($null -ne $After.coverage.PENDING) { $AfterPending = [int]$After.coverage.PENDING }
    $AfterCompleted = 0
    if ($null -ne $After.coverage.SEMANTIC_COMPLETED) { $AfterCompleted = [int]$After.coverage.SEMANTIC_COMPLETED }
    $AfterHistory = 0
    if ($null -ne $After.coverage.HISTORY_DUPLICATE) { $AfterHistory = [int]$After.coverage.HISTORY_DUPLICATE }
    $AfterKeyed = [int]$After.keyed_contract_completed_runs

    if ($AfterCompleted -lt $BeforeCompleted -or $AfterHistory -lt $BeforeHistory) {
        Fail-Gate "DURABLE_PROGRESS_REGRESSED"
    }
    if ($AfterPending -gt $BeforePending) { Fail-Gate "PENDING_RESURRECTED" }

    $Terminal = [ordered]@{
        gate = "HH_SEMANTIC_IDENTITY_PROVENANCE_PRODUCTION_GATE"
        pass = $true
        expected_head = $ExpectedHead
        operation_id = $TargetOperation
        reused_live_schema_evidence_head = $ProvenSchemaHead
        contract_digest = $ProvenContractDigest
        before_pending = $BeforePending
        after_pending = $AfterPending
        before_semantic_completed = $BeforeCompleted
        after_semantic_completed = $AfterCompleted
        before_history_duplicate = $BeforeHistory
        after_history_duplicate = $AfterHistory
        before_keyed_contract_completed_runs = $BeforeKeyed
        after_keyed_contract_completed_runs = $AfterKeyed
        qualification_refs_unique = [bool]$After.qualification_refs_unique
        verification_resolved = [int]$After.verification_resolved
        verification_no_target = [int]$After.verification_no_target
        verification_pending = [int]$After.verification_pending
        network_blocker = $After.network_blocker
        new_operator_operations = $NewOperations.Count
        latest_failure = $After.latest_failure
        complete_receipt_present = [bool]$After.complete_receipt_present
        complete_receipt = $After.complete_receipt
    }
    $Terminal | ConvertTo-Json -Depth 12 -Compress | Write-Output

    if ([bool]$After.complete_receipt_present -and $AfterPending -eq 0 -and [int]$After.verification_pending -eq 0) {
        Write-Output "HH_SEMANTIC_IDENTITY_PROVENANCE_GATE_PASS_COMPLETE head=$ExpectedHead operation=$TargetOperation"
        exit 0
    }
    if ($AfterKeyed -gt $BeforeKeyed -and $AfterPending -lt $BeforePending) {
        Write-Output "HH_SEMANTIC_IDENTITY_PROVENANCE_GATE_PASS_PROGRESS head=$ExpectedHead operation=$TargetOperation"
        exit 0
    }
    Fail-Gate "NO_NEW_KEYED_DURABLE_PROGRESS"
} finally {
    if ($null -eq $PreviousPythonPath) {
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONPATH = $PreviousPythonPath
    }
    Pop-Location
}
