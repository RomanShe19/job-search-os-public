from __future__ import annotations

import argparse
import json
from pathlib import Path

from hh_retrieval.qualification_benchmark import (
    QualificationBenchmarkError,
    benchmark_exact_operation,
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Compare sequential and bounded-parallel HH semantic qualification on an exact "
            "saved CandidateBatch. This command performs no HH retrieval and writes only to "
            "temporary qualification roots."
        )
    )
    parser.add_argument("--operation-id", required=True)
    parser.add_argument("--operator-root")
    parser.add_argument("--qualification-config")
    parser.add_argument("--repo-root", default=str(_repo_root()))
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--sample-size", type=int)
    parser.add_argument("--min-speedup", type=float, default=1.30)
    parser.add_argument("--output-json")
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        report = benchmark_exact_operation(
            operation_id=args.operation_id,
            operator_root=args.operator_root,
            qualification_config_path=args.qualification_config,
            repo_root=args.repo_root,
            workers=args.workers,
            sample_size=args.sample_size,
            min_speedup=args.min_speedup,
        )
    except QualificationBenchmarkError as exc:
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "benchmark_kind": "EXACT_SAVED_CANDIDATE_BATCH_NO_RETRIEVAL",
                    "accepted": False,
                    "error": str(exc),
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
        return 2

    payload = report.as_dict()
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    print(rendered)

    if args.output_json:
        target = Path(args.output_json).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered + "\n", encoding="utf-8")

    return 0 if report.accepted else 3


if __name__ == "__main__":
    raise SystemExit(main())
