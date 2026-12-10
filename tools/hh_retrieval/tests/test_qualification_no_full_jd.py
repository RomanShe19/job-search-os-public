from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "src" / "hh_retrieval"


def test_mvpb_service_does_not_import_exact_verification_components() -> None:
    text = (ROOT / "qualification_service.py").read_text(encoding="utf-8")

    assert "phase10" not in text
    assert "FullJDEvidence" not in text
    assert "exact live" not in text.casefold()
    assert "run_retrieval" not in text
