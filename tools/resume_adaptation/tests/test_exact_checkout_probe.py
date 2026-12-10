from __future__ import annotations

from pathlib import Path

from resume_adaptation import exact_checkout_probe


def test_exact_checkout_probe_resolves_current_repo_and_sibling_hh(capsys) -> None:
    assert exact_checkout_probe.main() == 0
    output = capsys.readouterr().out.strip()

    repo_root = Path(__file__).resolve().parents[3]
    expected = (repo_root / "tools" / "hh_retrieval" / "src" / "hh_retrieval").resolve()
    assert Path(output).resolve() == expected
