from __future__ import annotations

from pathlib import Path

import hh_retrieval


def test_pytest_imports_hh_retrieval_from_same_repository_checkout() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    expected = (repo_root / "tools" / "hh_retrieval" / "src" / "hh_retrieval").resolve()
    actual = Path(hh_retrieval.__file__).resolve().parent

    assert actual == expected
