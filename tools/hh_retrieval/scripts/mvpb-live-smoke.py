"""User-local qualification only; never retrieve, recover, apply or fabricate a batch."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/hh_retrieval/src"))

from hh_retrieval.qualification_acceptance import validate_status  # noqa: E402
from hh_retrieval.qualification_inputs import load_latest_candidate_batch  # noqa: E402
from hh_retrieval.qualification_service import qualify  # noqa: E402
from hh_retrieval.qualification_state import read_decisions_bytes  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--operator-root", type=Path, required=True)
    parser.add_argument("--qualification-root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    for path in (args.operator_root, args.qualification_root, args.config):
        if path.resolve().is_relative_to(ROOT):
            parser.error("Live inputs and artifacts must remain outside the repository.")
    directory = ROOT / "research/evals/hh-mvpb"
    validate_status(directory)
    status = json.loads((directory / "eval_status.json").read_text(encoding="utf-8"))
    if status["live_model_status"] != "PASS":
        print('{"state":"BLOCKED_SEMANTIC_EVAL_NOT_PASS"}')
        return 3
    source = load_latest_candidate_batch(args.operator_root)
    if not source.candidates:
        print('{"state":"BLOCKED_NO_NONEMPTY_CANDIDATE_BATCH"}')
        return 3
    result = qualify(
        operator_root=args.operator_root,
        qualification_root=args.qualification_root,
        config_path=args.config,
        repo_root=ROOT,
    )
    if (
        not result.artifact_ref
        or not result.qualification_id
        or result.counts.get("semantic_evaluated", 0) == 0
    ):
        print('{"state":"BLOCKED_NO_SEMANTIC_LIVE_EVIDENCE"}')
        return 3
    raw = read_decisions_bytes(args.qualification_root, result.qualification_id)
    rows = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    if {r["vacancy_id"] for r in rows} != {c.vacancy_id for c in source.candidates}:
        raise ValueError("Live decision identities mismatch")
    print(
        json.dumps(
            {
                "state": "HH_OPERATOR_MVPB_LIVE_SMOKE_PASS",
                "source_operation_id": source.operation_id,
                "source_candidate_batch_digest": source.candidate_batch_digest,
                "counts": dict(result.counts),
                "output_digest": result.output_digest,
                "adapter_ref": result.adapter_ref,
                "model_ref": result.model_ref,
                "overall_acceptance": "PENDING_REVIEW",
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError):
        print('{"state":"HH_OPERATOR_MVPB_LIVE_SMOKE_STOPPED_SAFE"}')
        raise SystemExit(3)
