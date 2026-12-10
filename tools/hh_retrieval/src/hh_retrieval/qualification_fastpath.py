from __future__ import annotations

import re
from typing import Sequence

from .qualification_models import QualificationCandidate, SemanticDecision, SemanticDecisionKind

# Intentionally narrow. Search Scope says title alone is generally insufficient, so this
# fast-path may only match titles that unambiguously name a hard-excluded non-target role.
# Everything else must continue to the semantic evaluator.
_TITLE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "HR_RECRUITMENT",
        re.compile(
            r"^(?:рекрутер|it[ -]?рекрутер|hr[ -]?рекрутер|"
            r"специалист по подбору персонала|менеджер по подбору персонала|"
            r"recruiter|it recruiter|technical recruiter|talent acquisition specialist)$",
            re.IGNORECASE,
        ),
    ),
    (
        "ACCOUNTING",
        re.compile(
            r"^(?:бухгалтер|главный бухгалтер|бухгалтер-кассир|accountant|chief accountant)$",
            re.IGNORECASE,
        ),
    ),
    (
        "PHYSICAL_DELIVERY",
        re.compile(
            r"^(?:курьер|водитель-курьер|велокурьер|пеший курьер|courier|delivery courier)$",
            re.IGNORECASE,
        ),
    ),
    (
        "OFFICE_ADMIN",
        re.compile(
            r"^(?:офис-менеджер|офис менеджер|секретарь|администратор офиса|"
            r"office manager|office administrator|secretary)$",
            re.IGNORECASE,
        ),
    ),
    (
        "SALES",
        re.compile(
            r"^(?:менеджер по продажам|специалист по продажам|торговый представитель|"
            r"sales manager|sales representative)$",
            re.IGNORECASE,
        ),
    ),
    (
        "ONE_C_DEV",
        re.compile(
            r"^(?:1[сc][ -]?разработчик|разработчик 1[сc]|программист 1[сc]|1[сc][ -]?программист|"
            r"(?:старший|ведущий) (?:разработчик|программист) 1[сc]|1c developer)$",
            re.IGNORECASE,
        ),
    ),
    (
        "CONSTRUCTION",
        re.compile(
            r"^(?:прораб|производитель работ|мастер строительно-монтажных работ|"
            r"мастер смр|инженер пто|сметчик|инженер-сметчик)$",
            re.IGNORECASE,
        ),
    ),
    (
        "WAREHOUSE_RETAIL",
        re.compile(
            r"^(?:кладовщик|грузчик|комплектовщик|продавец-кассир|продавец кассир|"
            r"продавец-консультант|продавец консультант|кассир|мерчендайзер|товаровед|"
            r"управляющий магазином|директор магазина|администратор магазина)$",
            re.IGNORECASE,
        ),
    ),
    (
        "MEDICAL",
        re.compile(
            r"^(?:врач|врач-терапевт|врач терапевт|медсестра|медицинская сестра|"
            r"фельдшер|фармацевт|провизор|стоматолог|ветеринарный врач)$",
            re.IGNORECASE,
        ),
    ),
    (
        "LOGISTICS_DRIVER",
        re.compile(
            r"^(?:водитель|водитель-экспедитор|водитель экспедитор|логист|"
            r"специалист по логистике|менеджер по логистике|диспетчер)$",
            re.IGNORECASE,
        ),
    ),
    (
        "LEGAL_FINANCE_ADMIN",
        re.compile(
            r"^(?:юрист|юрисконсульт|финансовый аналитик|экономист|делопроизводитель|"
            r"архивариус|администратор ресепшн|администратор на ресепшен)$",
            re.IGNORECASE,
        ),
    ),
    (
        "EDUCATION_TEACHING",
        re.compile(
            r"^(?:преподаватель|учитель|репетитор|методист|воспитатель|тренер-преподаватель)$",
            re.IGNORECASE,
        ),
    ),
)


def deterministic_scope_decisions(
    candidates: Sequence[QualificationCandidate],
) -> tuple[tuple[SemanticDecision, ...], tuple[QualificationCandidate, ...]]:
    """Split only literal hard exclusions from candidates that still require semantics.

    This function deliberately does not infer duties from ambiguous titles and currently
    does not classify from ``card_excerpt``. A non-match always falls through to the model.
    """
    decided: list[SemanticDecision] = []
    remaining: list[QualificationCandidate] = []
    for candidate in candidates:
        rule = _literal_title_rule(candidate.title)
        if rule is None:
            remaining.append(candidate)
            continue
        decided.append(
            SemanticDecision(
                vacancy_id=candidate.vacancy_id,
                decision=SemanticDecisionKind.SKIP_SCOPE,
                reason_code=f"LITERAL_HARD_EXCLUSION_{rule}",
                reason="Title unambiguously names a hard-excluded non-target role.",
                evidence_fields=("title", "policy_context"),
            )
        )
    return tuple(decided), tuple(remaining)


def _literal_title_rule(title: str) -> str | None:
    normalized = " ".join(title.strip().split())
    for rule, pattern in _TITLE_RULES:
        if pattern.fullmatch(normalized) is not None:
            return rule
    return None
