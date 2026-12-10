from __future__ import annotations

import resume_adaptation.coverage_review_decision_cli as decision_cli


def test_terminal_safe_strips_ansi_carriage_return_and_bidi_controls() -> None:
    raw = "\x1b[31mRED\x1b[0m\rspoof\u202eabc\nnext\tfield"
    rendered = decision_cli._terminal_safe(raw)

    assert "\x1b" not in rendered
    assert "\r" not in rendered
    assert "\u202e" not in rendered
    assert "RED" in rendered
    assert "spoof" in rendered
    assert "\n" in rendered
    assert "\t" in rendered
