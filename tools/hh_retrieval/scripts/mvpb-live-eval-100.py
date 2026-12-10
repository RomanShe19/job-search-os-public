from __future__ import annotations

import json
import sys

from hh_retrieval.qualification_live_eval_v5 import run_live_eval_100_v5
from hh_retrieval.redaction import safe_exception_message


def main() -> int:
    try:
        report, path = run_live_eval_100_v5()
    except Exception as exc:
        print("MVP-B live 100 evaluation stopped safely.", file=sys.stderr)
        print(f"Reason: {safe_exception_message(exc)}", file=sys.stderr)
        return 1

    summary = {
        "state": report["state"],
        "target_count": report["target_count"],
        "adapter_ref": report["adapter_ref"],
        "counts": report["counts"],
        "runtime_summary": report["runtime_summary"],
        "report_path": str(path),
    }
    print("MVP-B live 100 evaluation complete")
    runtime = report["runtime_summary"]
    print(
        f"{runtime['cards_newly_evaluated_this_run']} cards evaluated this run; "
        f"{runtime['cards_reused_from_checkpoint']} cards reused from v5 checkpoints"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
