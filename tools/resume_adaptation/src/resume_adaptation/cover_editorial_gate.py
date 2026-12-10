"""Verified editorial decision for an exact new Russian cover letter.

Canonical sources:
 RomanShe19/codex-global-os-contract/shared/skills/redaktura/SKILL.md
 RomanShe19/codex-global-os-contract/shared/skills/redpolitika/SKILL.md
 job-search-os/.agents/redpolitika.md
 job-search-os/research/process/COVER_LETTER_RULES.md

This verifies provenance/integrity of a HUMAN-JUDGMENT editorial review;
it does not pretend deterministic code can perform semantic redaktura.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Mapping

EDITORIAL_SCHEMA = 1
REDAKTURA_CHECKS = (
    "reader_purpose", "vacancy_evidence", "structure", "tone",
    "sentence_clarity", "vocabulary", "rhythm", "neural_traces",
)
REDPOLITIKA_CHECKS = (
    "correct_cover_genre", "neutral_professional_voice", "career_vocabulary",
    "no_pandering_or_meta_fit", "accepted_master_provenance",
    "specificity_and_closing",
)
CANONICAL_SKILLS = {
    "redaktura": "shared/skills/redaktura/SKILL.md",
    "redpolitika": "shared/skills/redpolitika/SKILL.md",
}
PROJECT_POLICY = ".agents/redpolitika.md"


class CoverEditorialError(ValueError):
    """Hard block before PRE_SEND or irreversible send."""


def verify_editorial_review(
    *, opportunity_id: str, vacancy_id: str, cover_text: str,
    review: Mapping[str, object] | None, jd_text: str | None = None,
) -> None:
    if isinstance(review, Mapping) and review.get("schema_version") == 2:
        from .cover_editorial_evidence import verify_editorial_evidence
        verify_editorial_evidence(opportunity_id=opportunity_id, vacancy_id=vacancy_id,
                                  cover_text=cover_text, review=review, jd_text=jd_text)
        return
    if not isinstance(review, Mapping):
        raise CoverEditorialError("COVER_EDITORIAL_REVIEW_MISSING")
    if review.get("schema_version") != EDITORIAL_SCHEMA:
        raise CoverEditorialError("COVER_EDITORIAL_REVIEW_SCHEMA_INVALID")
    if review.get("status") != "PASS":
        raise CoverEditorialError("COVER_EDITORIAL_REVIEW_NOT_ACCEPTED")
    if (
        review.get("opportunity_id") != opportunity_id
        or review.get("vacancy_id") != vacancy_id
        or review.get("cover_sha256") !=
        "sha256:" + hashlib.sha256(cover_text.encode("utf8")).hexdigest()
    ):
        raise CoverEditorialError("COVER_EDITORIAL_REVIEW_PAYLOAD_OR_OPP_DRIFT")
    if (
        review.get("canonical_skills") != CANONICAL_SKILLS
        or review.get("project_policy") != PROJECT_POLICY
    ):
        raise CoverEditorialError("COVER_EDITORIAL_REVIEW_SKILL_PROVENANCE_MISSING")
    if review.get("reviewer") not in {"assistant_editorial_manual", "user_accepted"}:
        raise CoverEditorialError("COVER_EDITORIAL_REVIEWER_UNVERIFIED")
    try:
        reviewed_at = datetime.fromisoformat(str(review.get("reviewed_at", "")))
    except (ValueError, TypeError) as exc:
        raise CoverEditorialError("COVER_EDITORIAL_DATE_INVALID") from exc
    if reviewed_at.tzinfo is None:
        raise CoverEditorialError("COVER_EDITORIAL_DATE_MISSING_TZ")
    checks = review.get("checks")
    if not isinstance(checks, Mapping) or set(checks) != set(CANONICAL_SKILLS):
        raise CoverEditorialError("COVER_EDITORIAL_TWO_SKILLS_REQUIRED")
    for skill, names in (("redaktura", REDAKTURA_CHECKS),
                         ("redpolitika", REDPOLITIKA_CHECKS)):
        reviewed = checks.get(skill)
        if not isinstance(reviewed, Mapping) or set(reviewed) != set(names):
            raise CoverEditorialError("COVER_EDITORIAL_CHECKS_INCOMPLETE:" + skill)
        if any(reviewed[name] != "PASS" for name in names):
            raise CoverEditorialError("COVER_EDITORIAL_CHECK_FAILED:" + skill)
    note = review.get("evidence_note")
    if not isinstance(note, str) or len(note.strip()) < 75:
        raise CoverEditorialError("COVER_EDITORIAL_JUDGMENT_EVIDENCE_MISSING")
