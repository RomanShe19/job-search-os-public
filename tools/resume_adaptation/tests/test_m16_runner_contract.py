from __future__ import annotations

from pathlib import Path


def test_m16_quality_gates_do_not_use_dependency_free_m2_venv() -> None:
    runner = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "verify_m16_first_write_foundations.ps1"
    ).read_text(encoding="utf-8")

    assert '@(Get-Command "python" -CommandType Application -ErrorAction Stop)[0]' in runner
    assert '$env:PYTHONPATH = $resumeSrc + [System.IO.Path]::PathSeparator + $hhSrc' in runner
    assert '& $qualityPython -m compileall -q src tests' in runner
    assert '& $qualityPython -m pytest -q' in runner
    assert '& $qualityPython -m ruff check .' in runner
    assert '& $venvPython -m pytest' not in runner
    assert '& $venvPython -m ruff' not in runner
