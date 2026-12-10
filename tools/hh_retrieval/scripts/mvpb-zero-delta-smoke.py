from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))


def main() -> int:
    from tests.qualification_helpers import establish_zero_delta_operator

    temp = Path(tempfile.mkdtemp())
    operator_root = temp / "operator"
    qualification_root = temp / "qualification"
    establish_zero_delta_operator(operator_root)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "hh_retrieval.operator_cli",
            "qualify",
            "--runtime-root",
            str(operator_root),
            "--qualification-root",
            str(qualification_root),
            "--json",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return 1
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return 1
    expected = {
        "state": "QUALIFICATION_NO_CANDIDATES",
        "reason_code": "NO_CANDIDATE_BATCH",
        "actionable_ids": [],
    }
    if any(payload.get(key) != value for key, value in expected.items()):
        return 1
    if qualification_root.exists():
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
