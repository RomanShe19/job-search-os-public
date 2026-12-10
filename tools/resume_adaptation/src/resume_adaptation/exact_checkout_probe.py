from __future__ import annotations

from pathlib import Path

import hh_retrieval


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def main() -> int:
    repo_root = _repo_root()
    expected_resume = (
        repo_root / "tools" / "resume_adaptation" / "src" / "resume_adaptation"
    ).resolve()
    actual_resume = Path(__file__).resolve().parent
    if actual_resume != expected_resume:
        print(
            "RESUME_ADAPTATION_PACKAGE_PATH_MISMATCH:"
            f"actual={actual_resume};expected={expected_resume}"
        )
        return 2

    expected_hh = (repo_root / "tools" / "hh_retrieval" / "src" / "hh_retrieval").resolve()
    module_file = getattr(hh_retrieval, "__file__", None)
    if not module_file:
        print("HH_RUNTIME_PACKAGE_FILE_MISSING")
        return 2
    actual_hh = Path(module_file).resolve().parent
    if actual_hh != expected_hh:
        print(f"HH_RUNTIME_PACKAGE_PATH_MISMATCH:actual={actual_hh};expected={expected_hh}")
        return 2

    print(actual_hh)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
