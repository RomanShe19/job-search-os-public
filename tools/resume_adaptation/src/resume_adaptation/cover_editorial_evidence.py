"""Integrity checks for independently authored per-final-letter editorial evidence.

No constructor of passing judgments. The editor supplies both complete skill
reviews, exact quotations and Master FactRefs; user approval is a separate gate.
This validates an accountable manual review artifact, not the editor's cognition.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from .cover_editorial_gate import (
    CANONICAL_SKILLS, PROJECT_POLICY, REDAKTURA_CHECKS, REDPOLITIKA_CHECKS,
    CoverEditorialError,
)
from .cover_format_gate import validate_cover_format
from .issue130_master_projection import MASTER_V2_HASH, load_issue130_master_projection

POLICY_FILES = (PROJECT_POLICY, "research/process/COVER_LETTER_RULES.md",
                "research/process/APPLICATION_PRE_SEND_GATE.md")
REVIEW_BASIS = "PER_VACANCY_FINAL_TEXT_TWO_SKILL_REVIEW"


def digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf8")).hexdigest()


def review_digest(review: Mapping[str, object]) -> str:
    return digest(json.dumps(review, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def verify_final_review(entry: Mapping, jd: Mapping) -> dict:
    """Strict new-wave gate; legacy checkbox receipts cannot be promoted."""
    from copy import deepcopy
    _require(isinstance(entry, Mapping) and isinstance(jd, Mapping), "CONTEXT_INVALID")
    _require(all(isinstance(entry.get(key), str) and bool(entry[key].strip())
                 for key in ("opp", "vacancy_id", "cover"))
             and isinstance(jd.get("description"), str) and bool(jd["description"].strip()),
             "CONTEXT_INVALID")
    review = entry.get("editorial_review")
    _require(isinstance(review, Mapping), "MISSING")
    verify_editorial_evidence(opportunity_id=entry["opp"], vacancy_id=entry["vacancy_id"],
                              cover_text=entry["cover"], review=review, jd_text=jd["description"])
    return deepcopy(dict(review))


def verify_packet_review(item: Mapping, opportunity_id: str, jd_text: str | None) -> None:
    """Recheck the authored artifact at native PRE_SEND and authorized preflight."""
    review = item.get("review")
    required = item.get("editorial_evidence_schema") == 2
    if not required and not (isinstance(review, Mapping) and review.get("schema_version") == 2):
        return  # Historical, separately contracted P7 artifacts are not promoted.
    _require(isinstance(jd_text, str) and bool(jd_text.strip()), "CURRENT_JD_MISSING")
    verify_editorial_evidence(opportunity_id=opportunity_id, vacancy_id=item["vacancy_id"],
                              cover_text=item["cover"], review=review, jd_text=jd_text)
    _require(item.get("editorial_review_sha256") == review_digest(review), "ARTIFACT_DRIFT")


def editorial_review_request(entry: Mapping, jd: Mapping) -> dict:
    """Export exact local context with NO passing judgments or review timestamp."""
    master = load_issue130_master_projection().snapshot.facts
    return {
        "schema_version": 2, "status": "UNREVIEWED", "review_id": "",
        "opportunity_id": entry["opp"], "vacancy_id": entry["vacancy_id"],
        "reviewer": "", "reviewer_identity": "", "reviewed_at": "",
        "review_basis": REVIEW_BASIS, "cover_text": entry["cover"],
        "cover_sha256": digest(entry["cover"]), "jd_text": jd["description"],
        "jd_sha256": digest(jd["description"]), "master_sha256": MASTER_V2_HASH,
        "canonical_skills": dict(CANONICAL_SKILLS), "project_policy": PROJECT_POLICY,
        "policy_sha256": editorial_policy_hash(),
        "available_master_evidence": {ref: fact.text for ref, fact in master.items()},
        "master_fact_refs": [], "master_evidence": {},
        "paragraph_evidence": [{"cover_quote": text, "fact_refs": [], "rationale": ""}
                               for text in entry["cover"].split("\n\n")[1:-1]],
        "checks": {skill: {name: {"decision": "UNREVIEWED", "rationale": "",
                                  "cover_quotes": [], "jd_quotes": [], "fact_refs": []}
                           for name in names}
                   for skill, names in (("redaktura", REDAKTURA_CHECKS),
                                        ("redpolitika", REDPOLITIKA_CHECKS))},
    }


def editorial_policy_hash() -> str:
    root = Path(__file__).resolve().parents[4]
    parts = {p: "sha256:" + hashlib.sha256((root / p).read_bytes()).hexdigest()
             for p in POLICY_FILES}
    return digest(json.dumps(parts, sort_keys=True, separators=(",", ":")))


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise CoverEditorialError("COVER_EDITORIAL_EVIDENCE_" + code)


def _rationale(value: object) -> None:
    _require(isinstance(value, str) and len(value.strip()) >= 40, "RATIONALE_MISSING")


def _quotes(value: object, text: str) -> None:
    _require(isinstance(value, list) and bool(value), "QUOTES_MISSING")
    for quote in value:
        _require(isinstance(quote, str) and len(quote.strip()) >= 12
                 and quote in text, "QUOTE_DRIFT")


def verify_editorial_evidence(
    *, opportunity_id: str, vacancy_id: str, cover_text: str,
    review: Mapping[str, object] | None, jd_text: str | None = None,
    now: datetime | None = None,
) -> None:
    """Verify immutable review content; supplied JD is an independent live witness.

    Intermediate format/cover gates can validate the self-contained artifact.
    The active runner and NativeSource additionally bind to the actual current JD
    before PREPARE and again during authorized preflight. No review is renewed.
    """
    _require(isinstance(cover_text, str) and bool(cover_text.strip()), "COVER_MISSING")
    _require(isinstance(review, Mapping), "MISSING")
    assert isinstance(review, Mapping)
    _require(type(review.get("schema_version")) is int and review.get("schema_version") == 2, "SCHEMA_INVALID")
    _require(review.get("status") == "PASS", "NOT_ACCEPTED")
    validate_cover_format(cover_text)
    _require(review.get("cover_text", cover_text) == cover_text, "COVER_CONTEXT_DRIFT")
    _require(review.get("opportunity_id") == opportunity_id
             and review.get("vacancy_id") == vacancy_id
             and review.get("cover_sha256") == digest(cover_text), "IDENTITY_OR_COVER_DRIFT")
    raw_jd = review.get("jd_text")
    _require(isinstance(raw_jd, str) and bool(raw_jd.strip()), "JD_MISSING")
    _require(review.get("jd_sha256") == digest(raw_jd)
             and (jd_text is None or raw_jd == jd_text), "CURRENT_JD_DRIFT")
    _require(review.get("master_sha256") == MASTER_V2_HASH, "MASTER_DRIFT")
    _require(review.get("canonical_skills") == CANONICAL_SKILLS
             and review.get("project_policy") == PROJECT_POLICY
             and review.get("policy_sha256") == editorial_policy_hash(), "POLICY_DRIFT")
    _require(review.get("review_basis") == REVIEW_BASIS, "REVIEW_BASIS_INVALID")
    _require(review.get("reviewer") in ("assistant_editorial_manual", "human_editorial_manual"),
             "REVIEWER_INVALID")
    _require(isinstance(review.get("reviewer_identity"), str)
             and len(review["reviewer_identity"].strip()) >= 3
             and isinstance(review.get("review_id"), str)
             and len(review["review_id"].strip()) >= 8, "REVIEWER_IDENTITY_MISSING")
    try:
        date = datetime.fromisoformat(str(review.get("reviewed_at", "")))
    except (ValueError, TypeError) as exc:
        raise CoverEditorialError("COVER_EDITORIAL_EVIDENCE_DATE_INVALID") from exc
    _require(date.tzinfo is not None and date <= (now or datetime.now(timezone.utc)), "DATE_INVALID")
    master = load_issue130_master_projection().snapshot.facts
    used_refs: set[str] = set()

    def refs(values: object, *, required: bool) -> None:
        _require(isinstance(values, list) and (bool(values) or not required), "FACTREFS_MISSING")
        _require(all(isinstance(ref, str) and ref in master for ref in values), "FACTREF_DRIFT")
        used_refs.update(values)

    paragraphs = cover_text.split("\n\n")[1:-1]
    evidence = review.get("paragraph_evidence")
    _require(isinstance(evidence, list) and len(evidence) == len(paragraphs), "PARAGRAPH_COVERAGE")
    for paragraph, item in zip(paragraphs, evidence, strict=True):
        _require(isinstance(item, Mapping) and item.get("cover_quote") == paragraph,
                 "PARAGRAPH_DRIFT")
        _rationale(item.get("rationale"))
        refs(item.get("fact_refs"), required=True)
    checks = review.get("checks")
    _require(isinstance(checks, Mapping) and set(checks) == set(CANONICAL_SKILLS), "TWO_SKILLS_REQUIRED")
    notes: set[str] = set()
    for skill, names in (("redaktura", REDAKTURA_CHECKS), ("redpolitika", REDPOLITIKA_CHECKS)):
        rows = checks.get(skill)
        _require(isinstance(rows, Mapping) and set(rows) == set(names), "CHECKS_INCOMPLETE")
        for name in names:
            judgment = rows[name]
            _require(isinstance(judgment, Mapping) and judgment.get("decision") == "PASS",
                     "CHECK_NOT_ACCEPTED")
            note = judgment.get("rationale")
            _rationale(note)
            _require(note.strip() not in notes, "DUPLICATED_JUDGMENT")
            notes.add(note.strip())
            _quotes(judgment.get("cover_quotes"), cover_text)
            _quotes(judgment.get("jd_quotes"), raw_jd)
            refs(judgment.get("fact_refs"), required=False)
    _require(review.get("master_fact_refs") == sorted(used_refs), "FACTREF_MANIFEST_DRIFT")
    _require(review.get("master_evidence") == {ref: master[ref].text for ref in used_refs},
             "MASTER_QUOTE_DRIFT")
