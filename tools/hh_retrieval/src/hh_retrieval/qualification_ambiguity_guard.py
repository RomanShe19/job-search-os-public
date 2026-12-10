from __future__ import annotations

import re

from .qualification_models import QualificationCandidate, SemanticDecision, SemanticDecisionKind

# Search Scope explicitly makes these title families conditional on actual duties. When the
# source supplied no duty excerpt, a terminal scope rejection would infer missing duties from
# the title alone. Keep this list narrow and evidence-backed by the 2026-09-09 calibration set.
_PRODUCT_OWNER = re.compile(r"\b(?:product\s+owner|владелец\s+продукта)\b", re.IGNORECASE)
_PROJECT_OFFICE = re.compile(
    r"\b(?:проектн(?:ого|ый|ом)\s+офис(?:а|е)?|project\s+office|pmo)\b",
    re.IGNORECASE,
)
_CLIENT_ROLE = re.compile(
    r"\b(?:customer\s+success|аккаунт[-\s]?менеджер|account\s+manager|"
    r"клиентск(?:ий|ого)\s+менеджер|менеджер\s+по\s+работе\s+с\s+(?:ключевыми\s+)?клиентами)\b",
    re.IGNORECASE,
)
_EXPLICIT_COMMERCIAL = re.compile(
    r"\b(?:sales|продаж\w*|smm|маркет\w*|pre[-\s]?sale|presale|пресейл|"
    r"привлечени\w*\s+клиент\w*|business\s+development)\b",
    re.IGNORECASE,
)
_TECHNICAL_PARTNER = re.compile(r"\bтехническ\w*\s+партнер\w*\b", re.IGNORECASE)
_ENGINEERING_TRANSFORMATION = re.compile(
    r"\bруководитель\b.*(?:\bengineering\b.*\bтрансформац\w*\b|"
    r"\bтрансформац\w*\b.*\bразработк\w*\b)",
    re.IGNORECASE,
)


def guard_ambiguous_no_excerpt_rejection(
    candidate: QualificationCandidate,
    decision: SemanticDecision,
) -> SemanticDecision:
    """Prevent title-only terminal rejection for narrowly conditional role families.

    The guard does not declare a vacancy suitable. It only routes an otherwise terminal
    ``SKIP_SCOPE`` to the existing exact-description verification path when duties are absent.
    """
    if decision.decision is not SemanticDecisionKind.SKIP_SCOPE:
        return decision
    if candidate.card_excerpt is not None and candidate.card_excerpt.strip():
        return decision
    if _conditional_title_rule(candidate.title) is None:
        return decision
    return SemanticDecision(
        vacancy_id=decision.vacancy_id,
        decision=SemanticDecisionKind.HOLD_VERIFY,
        reason_code="CARD_AMBIGUOUS",
        reason="Conditional role cannot be rejected safely from title without a duty excerpt.",
        evidence_fields=("title", "policy_context"),
    )


def _conditional_title_rule(title: str) -> str | None:
    normalized = " ".join(title.strip().split())
    if _PRODUCT_OWNER.search(normalized) is not None:
        return "PRODUCT_OWNER"
    if _PROJECT_OFFICE.search(normalized) is not None:
        return "PROJECT_OFFICE"
    if _CLIENT_ROLE.search(normalized) is not None:
        if _EXPLICIT_COMMERCIAL.search(normalized) is None:
            return "CLIENT_IMPLEMENTATION_CONDITIONAL"
        return None
    if _TECHNICAL_PARTNER.search(normalized) is not None:
        return "TECHNICAL_PARTNER"
    if _ENGINEERING_TRANSFORMATION.search(normalized) is not None:
        return "ENGINEERING_TRANSFORMATION"
    return None
