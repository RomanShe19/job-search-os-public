from __future__ import annotations

import pytest

from resume_adaptation.cover_format_gate import (
    CLOSING,
    CoverFormatError,
    validate_cover_format,
)

BODY1 = "В OSMI Cards координирую B2B IT-проекты, контролируя сроки и задачи команды."
BODY2 = "В Tapper выстроил последовательность внедрения, сократив сроки запуска на 35%."
GOOD = "Здравствуйте!\n\n" + BODY1 + "\n\n" + BODY2 + "\n\n" + CLOSING


def test_valid_russian_cover_is_four_separate_paragraphs():
    assert validate_cover_format(GOOD) == GOOD
    assert GOOD.split("\n\n")[0] == "Здравствуйте!"
    assert GOOD.split("\n\n")[-1] == CLOSING


@pytest.mark.parametrize(("text","error"), [
    (BODY1 + " " + BODY2 + " " + CLOSING,"COVER_FORMAT_PARAGRAPHS_MISSING"),
    (BODY1 + "\n\n" + BODY2 + "\n\n" + CLOSING,"COVER_FORMAT_GREETING_REQUIRED"),
    ("Здравствуйте!\n" + BODY1 + "\n" + BODY2 + "\n" + CLOSING,
     "COVER_FORMAT_PARAGRAPHS_MISSING"),
    ("Здравствуйте! " + BODY1 + "\n\n" + BODY2 + "\n\n" + CLOSING,
     "COVER_FORMAT_GREETING_REQUIRED"),
    ("Здравствуйте!\n\n" + BODY1 + "\n\n" + BODY2 + " " + CLOSING,
     "COVER_FORMAT_CANONICAL_CLOSING_REQUIRED"),
    ("Здравствуйте!\n\n" + BODY1 + "\n\n" + CLOSING,
     "COVER_FORMAT_BODY_PARAGRAPHS_REQUIRED"),
    ("Здравствуйте!\n\nЗаинтересовала позиция в IT-компании.\n\n" + BODY2 +
      "\n\n" + CLOSING,"COVER_FORMAT_SUBSTANTIVE_FIRST_SENTENCE_REQUIRED"),
    (GOOD.replace("\n\n","\r\n\r\n"),"COVER_FORMAT_USE_LF_ONLY"),
    (GOOD.replace("\n\n","\n\n\n",1),"COVER_FORMAT_EXCESS_BLANK_LINES"),
])
def test_critical_cover_typography_is_a_hard_pre_send_failure(text,error):
    with pytest.raises(CoverFormatError, match=error):
        validate_cover_format(text)


def test_exact_bad_sent_wall_of_text_is_not_retroactively_accepted():
    # Reproduces the submitted 2026-10-08 OPP-0065 form factor, not a rewrite
    # of historical Pipeline T / ApplicationLog F.
    bad = (
        "В OSMI Cards координирую B2B IT-проекты от согласования задач "
        "с заказчиками до внедрения. В Tapper стандартизировал процессы. "
        + CLOSING
    )
    with pytest.raises(CoverFormatError,match="COVER_FORMAT_PARAGRAPHS_MISSING"):
        validate_cover_format(bad)


def test_new_format_does_not_suppress_first_substantive_evidence():
    assert GOOD.split("\n\n")[1].startswith("В OSMI Cards")


def test_validator_never_silently_strips_bad_outer_whitespace():
    with pytest.raises(CoverFormatError,match="COVER_FORMAT_OUTER_WHITESPACE"):
        validate_cover_format(GOOD+" \n")
