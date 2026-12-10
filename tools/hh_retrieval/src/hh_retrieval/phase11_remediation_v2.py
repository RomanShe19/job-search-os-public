from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from .bootstrap import SessionInputError, parse_session_input
from .contracts import FailureKind
from .phase1 import DEFAULT_TIMEOUT_SECONDS, Phase1InputError, _load_local_secret
from .phase3 import (
    DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    DEFAULT_TRANSIENT_RETRIES,
    MAX_TRANSIENT_RETRIES,
    TransportACircuitBreaker,
)
from .phase5 import SQLiteRetrievalStore, StoreIntegrityError
from .phase8 import Phase8InputError, manifest_fingerprint
from .phase9_cli import Phase9TransportAClient
from .phase11 import Phase11IntegrityError
from .phase11_remediation import (
    DEFAULT_REMEDIATION_CONTRACT,
    _add_common_arguments,
    _prepare_context,
    _require_safe_id,
    _validate_runtime_store_path,
    _write_safe_json,
    build_preflight_report,
    evaluate_coverage,
)
from .phase11_site_convergence import (
    CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2,
    SiteStablePartitionConvergenceRunner,
)
from .runtime import LiveNetworkDenied, RuntimePolicy

PHASE11_REMEDIATION_V2_REVISION = "phase11-remediation-v2"
PHASE11_REMEDIATION_V2_RUN_ID = "phase11-remediation-20260824-02"


@dataclass(frozen=True, slots=True)
class RemediationV2RunReport:
    state: str
    remediation_revision: str
    convergence_policy_version: str
    candidate_manifest_fingerprint: str
    sample_digest: str
    relevant_miss_digest: str
    confirmed_miss_count: int
    scheduled_partition_count: int
    attempted_partition_count: int
    completed_partition_count: int
    precision_unique_id_count: int
    covered_count: int
    uncovered_count: int
    existing_lane_covered_count: int
    new_lane_covered_count: int
    circuit_open: bool
    circuit_failure: str | None
    failure: str | None
    failure_reason: str | None

    @property
    def passed(self) -> bool:
        return self.state == "PHASE11_REMEDIATION_PASS"

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "remediation_revision": self.remediation_revision,
            "convergence_policy_version": self.convergence_policy_version,
            "candidate_manifest_fingerprint": self.candidate_manifest_fingerprint,
            "sample_digest": self.sample_digest,
            "relevant_miss_digest": self.relevant_miss_digest,
            "confirmed_miss_count": self.confirmed_miss_count,
            "scheduled_partition_count": self.scheduled_partition_count,
            "attempted_partition_count": self.attempted_partition_count,
            "completed_partition_count": self.completed_partition_count,
            "precision_unique_id_count": self.precision_unique_id_count,
            "covered_count": self.covered_count,
            "uncovered_count": self.uncovered_count,
            "existing_lane_covered_count": self.existing_lane_covered_count,
            "new_lane_covered_count": self.new_lane_covered_count,
            "circuit_open": self.circuit_open,
            "circuit_failure": self.circuit_failure,
            "failure": self.failure,
            "failure_reason": self.failure_reason,
        }


def build_preflight_v2(**common) -> dict[str, object]:
    base = build_preflight_report(**common).as_dict()
    base["remediation_revision"] = PHASE11_REMEDIATION_V2_REVISION
    base["convergence_policy_version"] = CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2
    return base


def run_remediation_v2(
    *,
    phase9_store_path: str | Path,
    phase10_store_path: str | Path,
    base_manifest_path: str | Path,
    candidate_manifest_path: str | Path,
    attribution_state_path: str | Path,
    output_store_path: str | Path,
    session_material,
    run_id: str,
    policy: RuntimePolicy,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    inter_page_delay_seconds: float = DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    transient_retries: int = DEFAULT_TRANSIENT_RETRIES,
) -> RemediationV2RunReport:
    _require_safe_id(run_id, "run_id")
    _, _, candidate, decisions, geographies, schedule = _prepare_context(
        phase9_store_path=phase9_store_path,
        phase10_store_path=phase10_store_path,
        base_manifest_path=base_manifest_path,
        candidate_manifest_path=candidate_manifest_path,
        attribution_state_path=attribution_state_path,
    )
    store_path = _validate_runtime_store_path(output_store_path)
    store = SQLiteRetrievalStore(store_path)
    circuit = TransportACircuitBreaker()
    client = Phase9TransportAClient(
        session_material,
        policy=policy,
        timeout_seconds=timeout_seconds,
        retry_delay_seconds=inter_page_delay_seconds,
        transient_retries=transient_retries,
        circuit=circuit,
    )

    attempted = 0
    completed = 0
    stop_failure: str | None = None
    stop_reason: str | None = None
    for index, partition in enumerate(schedule, start=1):
        if circuit.is_open:
            stop_failure = FailureKind.CIRCUIT_OPEN.value
            stop_reason = "SHARED_CIRCUIT_OPEN"
            break
        print(
            "PHASE11_REMEDIATION_V2_PROGRESS "
            f"partition={index}/{len(schedule)} lane={partition.lane_id} "
            f"geography={partition.geography_lane_id}",
            file=sys.stderr,
        )
        attempted += 1
        runner = SiteStablePartitionConvergenceRunner(
            fetcher=client,
            store=store,
            inter_page_delay_seconds=inter_page_delay_seconds,
        )
        result = runner.run(
            run_id=run_id,
            scope_revision=PHASE11_REMEDIATION_V2_REVISION,
            query_id=partition.query_id,
            partition_id=partition.partition_id,
            base_url=partition.base_url,
            sorting=candidate.sorting,
            max_page=partition.max_page,
        )
        if not result.complete:
            stop_failure = result.failure.value if result.failure is not None else "INCOMPLETE"
            stop_reason = result.reason.value
            break
        completed += 1

    seen_ids_by_partition: dict[tuple[str, str], frozenset[str]] = {}
    precision_union: set[str] = set()
    for partition in schedule:
        ids = frozenset(
            store.seen_ids(
                run_id=run_id,
                query_id=partition.query_id,
                partition_id=partition.partition_id,
            )
        )
        seen_ids_by_partition[(partition.lane_id, partition.geography_lane_id)] = ids
        precision_union.update(ids)

    coverage = evaluate_coverage(
        decisions=decisions,
        geographies_by_vacancy=geographies,
        seen_ids_by_partition=seen_ids_by_partition,
    )
    if stop_failure is not None:
        state = "PHASE11_REMEDIATION_RUN_STOPPED"
    elif coverage.passed and completed == len(schedule):
        state = "PHASE11_REMEDIATION_PASS"
    else:
        state = "PHASE11_REMEDIATION_COVERAGE_FAILED"

    return RemediationV2RunReport(
        state=state,
        remediation_revision=PHASE11_REMEDIATION_V2_REVISION,
        convergence_policy_version=CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2,
        candidate_manifest_fingerprint=manifest_fingerprint(candidate),
        sample_digest=DEFAULT_REMEDIATION_CONTRACT.sample_digest,
        relevant_miss_digest=DEFAULT_REMEDIATION_CONTRACT.relevant_miss_digest,
        confirmed_miss_count=coverage.confirmed_miss_count,
        scheduled_partition_count=len(schedule),
        attempted_partition_count=attempted,
        completed_partition_count=completed,
        precision_unique_id_count=len(precision_union),
        covered_count=coverage.covered_count,
        uncovered_count=coverage.uncovered_count,
        existing_lane_covered_count=coverage.existing_lane_covered_count,
        new_lane_covered_count=coverage.new_lane_covered_count,
        circuit_open=circuit.is_open,
        circuit_failure=circuit.failure.value if circuit.failure is not None else None,
        failure=stop_failure,
        failure_reason=stop_reason,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase11-remediate-v2",
        description=(
            "User-local Phase 11 remediation using site-stable exact-reread convergence."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    preflight = sub.add_parser("preflight", help="Validate v2 policy and measured scope.")
    _add_common_arguments(preflight)

    run = sub.add_parser("run", help="Rerun affected precision partitions under v2 policy.")
    _add_common_arguments(run)
    run.add_argument("--store", required=True)
    run.add_argument("--run-id", default=PHASE11_REMEDIATION_V2_RUN_ID)
    source = run.add_mutually_exclusive_group()
    source.add_argument("--input-file")
    source.add_argument("--hidden-cookie-prompt", action="store_true")
    run.add_argument("--host", default="hh.ru")
    run.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    run.add_argument("--delay", type=float, default=DEFAULT_INTER_REQUEST_DELAY_SECONDS)
    run.add_argument(
        "--transient-retries",
        type=int,
        choices=range(MAX_TRANSIENT_RETRIES + 1),
        default=DEFAULT_TRANSIENT_RETRIES,
    )
    run.add_argument("--live", action="store_true")
    run.add_argument("--ack-platform-risk", action="store_true")
    run.add_argument("--output-json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        common = {
            "phase9_store_path": args.phase9_store,
            "phase10_store_path": args.phase10_store,
            "base_manifest_path": args.phase8_manifest,
            "candidate_manifest_path": args.candidate_manifest,
            "attribution_state_path": args.attribution_state,
        }
        if args.command == "preflight":
            payload = build_preflight_v2(**common)
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return 0

        if args.input_file is None and not args.hidden_cookie_prompt:
            raise ValueError("live remediation requires --hidden-cookie-prompt or restricted input file")
        raw = _load_local_secret(
            input_file=args.input_file,
            hidden_cookie_prompt=args.hidden_cookie_prompt,
            stdin=sys.stdin,
        )
        material = parse_session_input(raw, default_host=args.host)
        policy = RuntimePolicy(
            execution_mode="local",
            live_hh_enabled=bool(args.live),
            platform_risk_acknowledged=bool(args.ack_platform_risk),
        )
        report = run_remediation_v2(
            **common,
            output_store_path=args.store,
            session_material=material,
            run_id=args.run_id,
            policy=policy,
            timeout_seconds=args.timeout,
            inter_page_delay_seconds=args.delay,
            transient_retries=args.transient_retries,
        )
        payload = report.as_dict()
        if args.output_json:
            _write_safe_json(args.output_json, payload)
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0 if report.passed else 3
    except (
        ValueError,
        Phase1InputError,
        Phase8InputError,
        SessionInputError,
        StoreIntegrityError,
    ) as exc:
        print(f"PHASE11_REMEDIATION_V2_INPUT_ERROR: {exc}", file=sys.stderr)
        return 2
    except (Phase11IntegrityError, LiveNetworkDenied) as exc:
        print(f"PHASE11_REMEDIATION_V2_INTEGRITY_ERROR: {exc}", file=sys.stderr)
        return 3
    except OSError:
        print("PHASE11_REMEDIATION_V2_ERROR: local file operation failed safely.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE11_REMEDIATION_V2_ERROR: remediation failed safely.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
