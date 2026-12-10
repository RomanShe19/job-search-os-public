from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .models import Fact, MasterSnapshot

NBSP = "\u00a0"
BASE_ROLE_TITLE = "Delivery Manager"
CANONICAL_BASE_TECHNICAL_TITLE = "Delivery Manager — master"
LEGACY_SENT_RESUME_FINGERPRINT = (
    "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62"
)
LEGACY_SENT_RESUME_CLASS = "LEGACY_SENT_NONCANONICAL_DO_NOT_USE_FOR_NEW_APPLICATIONS"
FULL_VISIBLE_SCHEMA_VERSION = 2
MASTER_DOCUMENT_ID = "EXAMPLE_MASTER_DOCUMENT_ID"
MASTER_SEMANTIC_REVISION = "ANLCKQn8ODahgixKLsSn8HlBGNr_AWBhkGXeWU9CgmjRLH4NQecNTZ8wpA8-bClRvhGvMMMpChrQ25kL0XfT_hntiu-iMSFl5JyLunx48Zk"
MASTER_V2_HASH = "642547badc468d724b436c17828ee59f5f0802809c4cb9c77796ae8fa434b05d"

_REQUIRED_SECTIONS = (
    "profile",
    "skills",
    "experience",
    "education",
    "courses",
    "languages",
)
_FINGERPRINT = re.compile(r"^sha256:[0-9a-f]{64}$")
_HH_LANGUAGE_LEVEL_LABELS = {
    # Current HH /dictionaries language_level ids.
    "a1": "A1 — Начальный",
    "a2": "A2 — Элементарный",
    "b1": "B1 — Средний",
    "b2": "B2 — Средне-продвинутый",
    "c1": "C1 — Продвинутый",
    "c2": "C2 — В совершенстве",
    "l1": "Родной",
}
_ALLOWED_ADAPTATION_OPERATIONS = frozenset(
    {
        "SET_EXACT_TARGET_TITLE",
        "REORDER_PROFILE_SENTENCES",
        "REORDER_SKILLS",
        "REORDER_EXPERIENCE_BLOCKS",
    }
)


class HHStrictResumeError(ValueError):
    """Strict HH master/fork verification failed closed."""


@dataclass(frozen=True, slots=True)
class VisibleExperience:
    company: str
    start_date: str
    end_date: str | None
    historical_title: str
    blocks: tuple[str, ...]
    location_url: str | None = None


@dataclass(frozen=True, slots=True)
class VisibleEducation:
    blocks: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VisibleCourse:
    blocks: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VisibleLanguage:
    blocks: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FullVisibleResume:
    target_title: str
    profile: tuple[str, ...]
    portfolio: tuple[str, ...]
    skills: tuple[str, ...]
    experience: tuple[VisibleExperience, ...]
    education: tuple[VisibleEducation, ...]
    courses: tuple[VisibleCourse, ...]
    languages: tuple[VisibleLanguage, ...]
    identity: tuple[str, ...] = ()
    contacts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FullVisibleVerification:
    state: str
    full_visible_resume_hash: str
    section_hashes: Mapping[str, str]
    diffs: tuple[str, ...]
    missing_fields: tuple[str, ...]
    extra_fields: tuple[str, ...]
    protected_field_diffs: tuple[str, ...]
    platform_representation_gaps: tuple[str, ...]
    platform_derived_fields: Mapping[str, str] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.state == "PASS"


@dataclass(frozen=True, slots=True)
class ForkTraceability:
    opportunity_id: str
    vacancy_id: str
    current_vacancy_title: str
    master_revision: str
    master_hash: str
    canonical_base_fingerprint: str
    canonical_base_full_visible_hash: str
    adaptation_spec_id: str
    adaptation_spec_hash: str
    fork_fingerprint: str
    full_visible_fork_hash: str
    created_at: str
    read_back_at: str
    status: str


def normalize_target_title(value: str) -> str:
    """Only NBSP replacement plus outer trim is permitted for the exact-title gate."""
    if not isinstance(value, str):
        raise HHStrictResumeError("BLOCKED_TITLE_NOT_EXACT")
    return value.replace(NBSP, " ").strip()


def normalize_visible_text(value: str) -> str:
    """Normalize only presentation mechanics allowed by issue #130."""
    if not isinstance(value, str):
        raise HHStrictResumeError("FULL_VISIBLE_TEXT_INVALID")
    text = value.replace("\r\n", "\n").replace("\r", "\n").replace(NBSP, " ")
    normalized: list[str] = []
    for raw_line in text.split("\n"):
        line = re.sub(r"[ \t]+", " ", raw_line).strip()
        line = re.sub(r"^[•◦▪‣]\s*", "- ", line)
        normalized.append(line)
    while normalized and not normalized[0]:
        normalized.pop(0)
    while normalized and not normalized[-1]:
        normalized.pop()
    collapsed: list[str] = []
    blank = False
    for line in normalized:
        if not line:
            if blank:
                continue
            blank = True
        else:
            blank = False
        collapsed.append(line)
    return "\n".join(collapsed)


def require_exact_vacancy_title(*, fork_target_title: str, current_vacancy_title: str) -> None:
    if normalize_target_title(fork_target_title) != normalize_target_title(current_vacancy_title):
        raise HHStrictResumeError("BLOCKED_TITLE_NOT_EXACT")


def full_visible_payload(resume: FullVisibleResume) -> dict[str, object]:
    return {
        "schema_version": FULL_VISIBLE_SCHEMA_VERSION,
        "identity": [_normalized(item) for item in resume.identity],
        "contacts": [_normalized(item) for item in resume.contacts],
        "target_title": normalize_target_title(resume.target_title),
        "profile": [_normalized(item) for item in resume.profile],
        "portfolio": [_normalized(item) for item in resume.portfolio],
        "skills": sorted(_normalized(item) for item in resume.skills),
        "experience": [
            {
                "company": _normalized(item.company),
                "location_url": (
                    None
                    if item.location_url is None
                    else _normalized(item.location_url).rstrip("/")
                ),
                "start_date": _normalized(item.start_date),
                "end_date": (None if item.end_date is None else _normalized(item.end_date)),
                "historical_title": _normalized(item.historical_title),
                "blocks": list(_normalized_block_lines(item.blocks)),
            }
            for item in resume.experience
        ],
        "education": [
            {"blocks": [_normalized(block) for block in item.blocks]} for item in resume.education
        ],
        "courses": [
            {"blocks": [_normalized(block) for block in item.blocks]} for item in resume.courses
        ],
        "languages": [
            {"blocks": [_normalized(block) for block in item.blocks]} for item in resume.languages
        ],
    }


def full_visible_resume_hash(resume: FullVisibleResume) -> str:
    return _hash(full_visible_payload(resume))


def full_visible_section_hashes(resume: FullVisibleResume) -> dict[str, str]:
    payload = full_visible_payload(resume)
    return {
        name: _hash(payload[name])
        for name in (
            "identity",
            "contacts",
            "target_title",
            "profile",
            "portfolio",
            "skills",
            "experience",
            "education",
            "courses",
            "languages",
        )
    }


def full_visible_resume_from_mapping(payload: Mapping[str, object]) -> FullVisibleResume:
    """Decode a complete candidate-facing projection; compact application state is invalid."""
    if not isinstance(payload, Mapping):
        raise HHStrictResumeError("FULL_VISIBLE_PAYLOAD_INVALID")
    if "shortExperience" in payload:
        raise HHStrictResumeError("FULL_VISIBLE_SHORTEXPERIENCE_INSUFFICIENT")
    required = {
        "target_title",
        "profile",
        "portfolio",
        "skills",
        "experience",
        "education",
        "courses",
        "languages",
    }
    missing = sorted(required - set(payload))
    if missing:
        raise HHStrictResumeError("FULL_VISIBLE_FIELD_MISSING:" + ",".join(missing))

    experience_raw = _list_of_mappings(payload.get("experience"), "experience")
    if len(experience_raw) != 5:
        raise HHStrictResumeError("FULL_VISIBLE_EXPERIENCE_COUNT_INVALID")
    experience: list[VisibleExperience] = []
    for index, item in enumerate(experience_raw):
        blocks = _string_tuple(item.get("blocks"), f"experience[{index}].blocks")
        if not blocks or not all(normalize_visible_text(value) for value in blocks):
            raise HHStrictResumeError(f"FULL_VISIBLE_EXPERIENCE_DESCRIPTION_MISSING:{index}")
        experience.append(
            VisibleExperience(
                company=_required_text(item.get("company"), f"experience[{index}].company"),
                location_url=_optional_text(item.get("location_url")),
                start_date=_required_text(
                    item.get("start_date"), f"experience[{index}].start_date"
                ),
                end_date=_optional_text(item.get("end_date")),
                historical_title=_required_text(
                    item.get("historical_title"),
                    f"experience[{index}].historical_title",
                ),
                blocks=blocks,
            )
        )

    education = tuple(
        VisibleEducation(_nonempty_blocks(item, f"education[{index}]"))
        for index, item in enumerate(_list_of_mappings(payload.get("education"), "education"))
    )
    courses = tuple(
        VisibleCourse(_nonempty_blocks(item, f"courses[{index}]"))
        for index, item in enumerate(_list_of_mappings(payload.get("courses"), "courses"))
    )
    languages = tuple(
        VisibleLanguage(_nonempty_blocks(item, f"languages[{index}]"))
        for index, item in enumerate(_list_of_mappings(payload.get("languages"), "languages"))
    )

    return FullVisibleResume(
        target_title=_required_text(payload.get("target_title"), "target_title"),
        profile=_nonempty_string_tuple(payload.get("profile"), "profile"),
        portfolio=_string_tuple(payload.get("portfolio"), "portfolio"),
        skills=_nonempty_string_tuple(payload.get("skills"), "skills"),
        experience=tuple(experience),
        education=education,
        courses=courses,
        languages=languages,
        identity=_string_tuple(payload.get("identity", []), "identity"),
        contacts=_string_tuple(payload.get("contacts", []), "contacts"),
    )


def verify_canonical_base_mirror(
    master: FullVisibleResume,
    observed: FullVisibleResume,
    *,
    platform_representation_gaps: Sequence[str] = (),
    platform_derived_fields: Mapping[str, str] | None = None,
) -> FullVisibleVerification:
    """Verify canonical HH content while treating its target title as technical metadata.

    The canonical base is never submitted. Its title is technical metadata and is
    excluded from master parity. Exact-title equality is enforced only on dedicated
    vacancy forks. All other candidate-facing master material remains strict and
    protected.
    """
    gaps = _normalized_gaps(
        tuple(
            field
            for field in platform_representation_gaps
            if field not in {"target_title", "PLATFORM_REPRESENTATION_GAP:target_title"}
        )
    )
    diffs = [item for item in _strict_diffs(master, observed) if item != "target_title"]
    if not normalize_target_title(observed.target_title):
        diffs.append("canonical_technical_title:empty")
    missing, extra = _missing_extra(master, observed)
    protected = tuple(
        item
        for item in diffs
        if item.startswith("experience[")
        or item.startswith("education")
        or item.startswith("courses")
        or item.startswith("languages")
    )
    if gaps:
        state = "BLOCKED_PLATFORM_REPRESENTATION_GAP"
    elif diffs:
        state = "BLOCKED_MASTER_MIRROR_MISMATCH"
    else:
        state = "PASS"
    return FullVisibleVerification(
        state=state,
        full_visible_resume_hash=full_visible_resume_hash(observed),
        section_hashes=full_visible_section_hashes(observed),
        diffs=tuple(dict.fromkeys(diffs)),
        missing_fields=missing,
        extra_fields=extra,
        protected_field_diffs=protected,
        platform_representation_gaps=gaps,
        platform_derived_fields=_normalized_derived(platform_derived_fields),
    )


def verify_canonical_master_mirror(
    master: FullVisibleResume,
    observed: FullVisibleResume,
    *,
    platform_representation_gaps: Sequence[str] = (),
    platform_derived_fields: Mapping[str, str] | None = None,
) -> FullVisibleVerification:
    gaps = _normalized_gaps(platform_representation_gaps)
    diffs = _strict_diffs(master, observed)
    missing, extra = _missing_extra(master, observed)
    protected = tuple(
        item
        for item in diffs
        if item.startswith("experience[")
        or item.startswith("education")
        or item.startswith("courses")
        or item.startswith("languages")
    )
    if gaps:
        state = "BLOCKED_PLATFORM_REPRESENTATION_GAP"
    elif diffs:
        state = "BLOCKED_MASTER_MIRROR_MISMATCH"
    else:
        state = "PASS"
    return FullVisibleVerification(
        state=state,
        full_visible_resume_hash=full_visible_resume_hash(observed),
        section_hashes=full_visible_section_hashes(observed),
        diffs=tuple(diffs),
        missing_fields=missing,
        extra_fields=extra,
        protected_field_diffs=protected,
        platform_representation_gaps=gaps,
        platform_derived_fields=_normalized_derived(platform_derived_fields),
    )


def verify_vacancy_fork(
    *,
    master: FullVisibleResume,
    fork: FullVisibleResume,
    current_vacancy_title: str,
    platform_representation_gaps: Sequence[str] = (),
    platform_derived_fields: Mapping[str, str] | None = None,
) -> FullVisibleVerification:
    gaps = _normalized_gaps(platform_representation_gaps)
    diffs: list[str] = []
    protected: list[str] = []

    try:
        require_exact_vacancy_title(
            fork_target_title=fork.target_title,
            current_vacancy_title=current_vacancy_title,
        )
    except HHStrictResumeError as exc:
        diffs.append(str(exc))

    if len(master.experience) != 5 or len(fork.experience) != 5:
        diffs.append(f"experience.count:{len(fork.experience)}!={len(master.experience)}")

    _compare_multiset("profile", master.profile, fork.profile, diffs)
    _compare_multiset("portfolio", master.portfolio, fork.portfolio, diffs)
    _compare_multiset("skills", master.skills, fork.skills, diffs)
    _compare_sequence("identity", master.identity, fork.identity, diffs)
    _compare_sequence("contacts", master.contacts, fork.contacts, diffs)

    if len(master.experience) == len(fork.experience):
        for index, (source, candidate) in enumerate(
            zip(master.experience, fork.experience, strict=True)
        ):
            prefix = f"experience[{index}]"
            for name in (
                "company",
                "location_url",
                "start_date",
                "end_date",
                "historical_title",
            ):
                candidate_value = _normalize_nullable(getattr(candidate, name))
                source_value = _normalize_nullable(getattr(source, name))
                if name == "location_url":
                    candidate_value = (
                        candidate_value.rstrip("/") if candidate_value is not None else None
                    )
                    source_value = source_value.rstrip("/") if source_value is not None else None
                if candidate_value != source_value:
                    path = f"{prefix}.{name}"
                    diffs.append(path)
                    protected.append(path)
            before = len(diffs)
            _compare_multiset(
                f"{prefix}.blocks",
                source.blocks,
                candidate.blocks,
                diffs,
            )
            if len(diffs) != before:
                protected.extend(diffs[before:])

    before = len(diffs)
    _compare_sequence("education", master.education, fork.education, diffs)
    _compare_sequence("courses", master.courses, fork.courses, diffs)
    _compare_sequence(
        "languages",
        tuple(_language_comparison_blocks(item) for item in master.languages),
        tuple(_language_comparison_blocks(item) for item in fork.languages),
        diffs,
    )
    protected.extend(diffs[before:])

    missing, extra = _missing_extra(master, fork, fork_mode=True)
    if gaps:
        state = "BLOCKED_PLATFORM_REPRESENTATION_GAP"
    elif "BLOCKED_TITLE_NOT_EXACT" in diffs:
        state = "BLOCKED_TITLE_NOT_EXACT"
    elif diffs:
        state = "BLOCKED_FORK_NOT_MASTER_TRACEABLE"
    else:
        state = "PASS"

    return FullVisibleVerification(
        state=state,
        full_visible_resume_hash=full_visible_resume_hash(fork),
        section_hashes=full_visible_section_hashes(fork),
        diffs=tuple(diffs),
        missing_fields=missing,
        extra_fields=extra,
        protected_field_diffs=tuple(dict.fromkeys(protected)),
        platform_representation_gaps=gaps,
        platform_derived_fields=_normalized_derived(platform_derived_fields),
    )


def validate_fact_refs(
    *,
    operations: Sequence[Mapping[str, object]],
    known_fact_refs: set[str],
) -> tuple[str, ...]:
    used: list[str] = []
    for index, operation in enumerate(operations):
        refs = operation.get("fact_refs")
        if not isinstance(refs, list) or not refs:
            raise HHStrictResumeError(f"ADAPTATION_FACTREFS_REQUIRED:{index}")
        for ref in refs:
            if not isinstance(ref, str) or ref not in known_fact_refs:
                raise HHStrictResumeError(f"ADAPTATION_FACTREF_UNKNOWN:{index}")
            used.append(ref)
    return tuple(used)


def validate_adaptation_operations(
    *,
    operations: Sequence[Mapping[str, object]],
    known_fact_refs: set[str],
    current_vacancy_title: str,
) -> tuple[str, ...]:
    used: list[str] = []
    for index, operation in enumerate(operations):
        operation_type = operation.get("operation")
        if operation_type not in _ALLOWED_ADAPTATION_OPERATIONS:
            raise HHStrictResumeError(f"ADAPTATION_OPERATION_NOT_ALLOWED:{index}")
        if operation_type == "SET_EXACT_TARGET_TITLE":
            value = operation.get("value")
            vacancy_ref = operation.get("vacancy_ref")
            if not isinstance(value, str):
                raise HHStrictResumeError(f"ADAPTATION_TARGET_TITLE_INVALID:{index}")
            if not isinstance(vacancy_ref, str) or not vacancy_ref.strip():
                raise HHStrictResumeError(f"ADAPTATION_VACANCY_REF_REQUIRED:{index}")
            require_exact_vacancy_title(
                fork_target_title=value,
                current_vacancy_title=current_vacancy_title,
            )
            continue
        refs = operation.get("fact_refs")
        if not isinstance(refs, list) or not refs:
            raise HHStrictResumeError(f"ADAPTATION_FACTREFS_REQUIRED:{index}")
        for ref in refs:
            if not isinstance(ref, str) or ref not in known_fact_refs:
                raise HHStrictResumeError(f"ADAPTATION_FACTREF_UNKNOWN:{index}")
            used.append(ref)
        if "value" in operation or "proposed_text" in operation:
            raise HHStrictResumeError(f"ADAPTATION_FREE_TEXT_NOT_ALLOWED:{index}")
    return tuple(used)


def validate_fork_traceability(
    trace: ForkTraceability,
    *,
    expected_opportunity_id: str,
    expected_vacancy_id: str,
    expected_current_title: str,
    expected_master_revision: str,
    expected_master_hash: str,
    expected_canonical_base_fingerprint: str,
    expected_canonical_base_full_visible_hash: str,
    expected_adaptation_spec_id: str,
    expected_adaptation_spec_hash: str,
    expected_fork_full_visible_hash: str,
) -> None:
    _require_fingerprint(trace.canonical_base_fingerprint, "CANONICAL_BASE_FINGERPRINT")
    _require_fingerprint(trace.fork_fingerprint, "FORK_FINGERPRINT")
    _require_fingerprint(trace.master_hash, "MASTER_HASH")
    _require_fingerprint(
        trace.canonical_base_full_visible_hash,
        "CANONICAL_BASE_FULL_VISIBLE_HASH",
    )
    _require_fingerprint(trace.adaptation_spec_hash, "ADAPTATION_SPEC_HASH")
    _require_fingerprint(trace.full_visible_fork_hash, "FULL_VISIBLE_FORK_HASH")

    expected = {
        "opportunity_id": expected_opportunity_id,
        "vacancy_id": expected_vacancy_id,
        "master_revision": expected_master_revision,
        "master_hash": expected_master_hash,
        "canonical_base_fingerprint": expected_canonical_base_fingerprint,
        "canonical_base_full_visible_hash": expected_canonical_base_full_visible_hash,
        "adaptation_spec_id": expected_adaptation_spec_id,
        "adaptation_spec_hash": expected_adaptation_spec_hash,
        "full_visible_fork_hash": expected_fork_full_visible_hash,
    }
    for name, value in expected.items():
        if getattr(trace, name) != value:
            raise HHStrictResumeError("BLOCKED_FORK_BINDING_MISMATCH:" + name)
    require_exact_vacancy_title(
        fork_target_title=trace.current_vacancy_title,
        current_vacancy_title=expected_current_title,
    )
    if trace.fork_fingerprint == trace.canonical_base_fingerprint:
        raise HHStrictResumeError("BLOCKED_CANONICAL_BASE_DIRECT_SUBMISSION")
    if trace.fork_fingerprint == LEGACY_SENT_RESUME_FINGERPRINT:
        raise HHStrictResumeError("BLOCKED_LEGACY_SENT_RESUME")
    if not trace.created_at or not trace.read_back_at or not trace.status:
        raise HHStrictResumeError("BLOCKED_FORK_PROVENANCE_INCOMPLETE")


def require_submission_fork(
    *,
    target_fingerprint: str,
    trace: ForkTraceability | None,
    expected_opportunity_id: str,
    expected_vacancy_id: str,
    expected_current_title: str,
    canonical_base_fingerprint: str,
    expected_full_visible_hash: str,
) -> None:
    _require_fingerprint(target_fingerprint, "TARGET_FINGERPRINT")
    _require_fingerprint(canonical_base_fingerprint, "CANONICAL_BASE_FINGERPRINT")
    if target_fingerprint == LEGACY_SENT_RESUME_FINGERPRINT:
        raise HHStrictResumeError("BLOCKED_LEGACY_SENT_RESUME")
    if target_fingerprint == canonical_base_fingerprint:
        raise HHStrictResumeError("BLOCKED_CANONICAL_BASE_DIRECT_SUBMISSION")
    if trace is None:
        raise HHStrictResumeError("BLOCKED_FORK_REQUIRED")
    if target_fingerprint != trace.fork_fingerprint:
        raise HHStrictResumeError("BLOCKED_FORK_BINDING_MISMATCH:fork_fingerprint")
    if trace.opportunity_id != expected_opportunity_id:
        raise HHStrictResumeError("BLOCKED_FORK_BINDING_MISMATCH:opportunity_id")
    if trace.vacancy_id != expected_vacancy_id:
        raise HHStrictResumeError("BLOCKED_FORK_BINDING_MISMATCH:vacancy_id")
    if trace.full_visible_fork_hash != expected_full_visible_hash:
        raise HHStrictResumeError("BLOCKED_FORK_BINDING_MISMATCH:full_visible_fork_hash")
    require_exact_vacancy_title(
        fork_target_title=trace.current_vacancy_title,
        current_vacancy_title=expected_current_title,
    )


def require_cover_binding(
    *,
    accepted_cover_required: bool,
    accepted_cover_payload: str | None,
    hh_cover_control_available: bool,
) -> str:
    payload = (accepted_cover_payload or "").strip()
    required = accepted_cover_required or bool(payload)
    if required and (not hh_cover_control_available or not payload):
        raise HHStrictResumeError("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE")
    return payload if required else "N/A"


@dataclass(frozen=True, slots=True)
class MasterVisibleProjection:
    resume: FullVisibleResume
    fact_refs: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class HHVisibleProjection:
    resume: FullVisibleResume
    platform_representation_gaps: tuple[str, ...]
    platform_derived_fields: Mapping[str, str]


_MONTHS = {
    "январь": 1,
    "февраль": 2,
    "март": 3,
    "апрель": 4,
    "май": 5,
    "июнь": 6,
    "июль": 7,
    "август": 8,
    "сентябрь": 9,
    "октябрь": 10,
    "ноябрь": 11,
    "декабрь": 12,
}
_DATE_RANGE_RE = re.compile(
    r"^(?P<start_month>[А-Яа-яЁё]+)\s+(?P<start_year>\d{4})\s+[—–-]\s+"
    r"(?:(?P<present>настоящее время)|(?P<end_month>[А-Яа-яЁё]+)\s+(?P<end_year>\d{4}))$",
    re.IGNORECASE,
)
_DURATION_RE = re.compile(
    r"^\d+\s+(?:год|года|лет|месяц|месяца|месяцев)"
    r"(?:\s+\d+\s+(?:месяц|месяца|месяцев))?$",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"^\d{4}$")
_FACT_START_RE = re.compile(r"^MASTER-(\d+)-")


def build_master_visible_projection(snapshot: MasterSnapshot) -> MasterVisibleProjection:
    """Build strict candidate-facing expectations from the accepted V2 MasterSnapshot."""
    _require_master_authority(snapshot)
    ordered = sorted(snapshot.facts.values(), key=_fact_start)
    header = [fact for fact in ordered if fact.section_id == "HEADER"]
    title_fact = _unique_fact(header, lambda fact: fact.text == BASE_ROLE_TITLE, "MASTER_TITLE")

    profile_facts = [fact for fact in ordered if fact.section_id == "PROFILE"]
    portfolio_facts = [fact for fact in profile_facts if "github.com/" in fact.text]
    prose_facts = [fact for fact in profile_facts if fact not in portfolio_facts]
    if len(prose_facts) != 2 or len(portfolio_facts) != 1:
        raise HHStrictResumeError("MASTER_PROFILE_STRUCTURE_INVALID")
    portfolio_url = _extract_master_portfolio(portfolio_facts[0].text)

    skill_facts = [fact for fact in ordered if fact.section_id == "SKILLS"]
    skills: list[str] = []
    skill_refs: dict[str, tuple[str, ...]] = {}
    for fact in skill_facts:
        for skill in _skills_from_master_fact(fact):
            if skill in skills:
                raise HHStrictResumeError("MASTER_SKILL_DUPLICATE:" + skill)
            skills.append(skill)
            skill_refs["skill:" + skill] = (fact.fact_id,)
    if len(skills) != 28:
        raise HHStrictResumeError("MASTER_SKILL_COUNT_INVALID")

    experience_facts = [fact for fact in ordered if fact.section_id == "EXPERIENCE"]
    experiences, experience_refs = _master_experience(experience_facts)
    education, education_refs = _master_education(
        [fact for fact in ordered if fact.section_id == "EDUCATION"]
    )
    courses, course_refs = _master_courses(
        [fact for fact in ordered if fact.section_id == "COURSES"]
    )
    languages, language_refs = _master_languages(
        [fact for fact in ordered if fact.section_id == "LANGUAGES"]
    )

    refs: dict[str, tuple[str, ...]] = {
        "target_title": (title_fact.fact_id,),
        "profile[0]": (prose_facts[0].fact_id,),
        "profile[1]": (prose_facts[1].fact_id,),
        "portfolio[0]": (portfolio_facts[0].fact_id,),
    }
    refs.update(skill_refs)
    refs.update(experience_refs)
    refs.update(education_refs)
    refs.update(course_refs)
    refs.update(language_refs)

    return MasterVisibleProjection(
        resume=FullVisibleResume(
            target_title=title_fact.text,
            profile=tuple(fact.text for fact in prose_facts),
            portfolio=(portfolio_url,),
            skills=tuple(skills),
            experience=experiences,
            education=education,
            courses=courses,
            languages=languages,
            # HH name/contact ownership is profile/shared; Issue #130 projection includes them.
            identity=(),
            contacts=(),
        ),
        fact_refs=refs,
    )


def full_visible_resume_from_hh_applicant_resume(
    applicant_resume: Mapping[str, object],
    *,
    hh_state: Mapping[str, object] | None = None,
) -> HHVisibleProjection:
    """Decode authenticated recruiter-visible HH resume state without shortExperience."""
    if not isinstance(applicant_resume, Mapping):
        raise HHStrictResumeError("HH_APPLICANT_RESUME_INVALID")
    if "shortExperience" in applicant_resume:
        raise HHStrictResumeError("FULL_VISIBLE_SHORTEXPERIENCE_INSUFFICIENT")

    title = _scalar_text(applicant_resume.get("title"))
    if title is None:
        raise HHStrictResumeError("HH_VISIBLE_TITLE_MISSING")

    gaps: list[str] = []
    summary = _unique_recursive_scalar(
        applicant_resume,
        aliases=("resume_about", "about"),
    )
    if summary is None:
        summary = _scalar_text(applicant_resume.get("skills"))
    portfolio_line = None
    if summary is not None:
        about_portfolio_re = re.compile(
            r"\(?\s*Портфолио и код\s*:?\s*(https?://[^\s)]+|github\.com/[^\s)]+)\s*\)?\.?",
            re.IGNORECASE,
        )
        matches = list(about_portfolio_re.finditer(summary))
        if len(matches) == 1:
            portfolio_line = matches[0].group(1).rstrip(".")
            cleaned = (summary[: matches[0].start()] + summary[matches[0].end() :]).splitlines()
            summary = "\n".join(line.rstrip() for line in cleaned if line.strip())
    profile = _split_visible_blocks(summary) if summary is not None else ()
    if summary is None:
        gaps.append("profile")

    portfolio = _hh_portfolio(applicant_resume)
    if portfolio_line is not None:
        portfolio = tuple(dict.fromkeys(portfolio + (_canonical_public_link(portfolio_line),)))

    skills_rows = applicant_resume.get("advancedKeySkills")
    if not isinstance(skills_rows, list):
        raise HHStrictResumeError("HH_VISIBLE_SKILLS_MISSING")
    skills: list[str] = []
    for row in skills_rows:
        if not isinstance(row, Mapping):
            raise HHStrictResumeError("HH_VISIBLE_SKILL_INVALID")
        name = _scalar_text(row.get("name"))
        if name is None:
            raise HHStrictResumeError("HH_VISIBLE_SKILL_INVALID")
        skills.append(name)

    raw_experience = applicant_resume.get("experience")
    if not isinstance(raw_experience, list) or len(raw_experience) != 5:
        raise HHStrictResumeError("FULL_VISIBLE_EXPERIENCE_COUNT_INVALID")
    experiences = tuple(_hh_experience(item, index) for index, item in enumerate(raw_experience))

    raw_education = applicant_resume.get("primaryEducation")
    if not isinstance(raw_education, list) or not raw_education:
        raise HHStrictResumeError("HH_VISIBLE_EDUCATION_MISSING")
    education = tuple(_hh_education(item, index) for index, item in enumerate(raw_education))

    raw_courses = applicant_resume.get("additionalEducation")
    if not isinstance(raw_courses, list):
        raise HHStrictResumeError("HH_VISIBLE_COURSES_MISSING")
    courses = tuple(_hh_course(item, index) for index, item in enumerate(raw_courses))

    raw_languages = applicant_resume.get("language")
    if not isinstance(raw_languages, list):
        raise HHStrictResumeError("HH_VISIBLE_LANGUAGES_MISSING")
    language_name_overrides = _language_name_overrides(
        raw_languages,
        hh_state.get("resumeLanguages") if isinstance(hh_state, Mapping) else None,
    )
    languages = tuple(
        _hh_language(
            item,
            index,
            hh_state=hh_state,
            catalog_name=language_name_overrides.get(index),
        )
        for index, item in enumerate(raw_languages)
    )

    derived: dict[str, str] = {}
    total_experience = _scalar_text(applicant_resume.get("totalExperience"))
    if total_experience is not None:
        derived["total_experience"] = total_experience

    identity = ()
    contacts = ()
    first = _scalar_text(applicant_resume.get("firstName"))
    last = _scalar_text(applicant_resume.get("lastName"))
    if first and last:
        identity = (last + " " + first,)
    phones = applicant_resume.get("phone", [])
    preferred = _scalar_text(applicant_resume.get("preferredContact"))
    email = _scalar_text(applicant_resume.get("email"))
    if isinstance(phones, list) and len(phones) == 1 and email and preferred == "cell_phone":
        phone = phones[0]
        if isinstance(phone, Mapping):
            country, city, number = (phone.get(key) for key in ("country", "city", "number"))
            comment = phone.get("comment", "")
            if (
                all(isinstance(item, str) and item.isdigit() for item in (country, city, number))
                and isinstance(comment, str)
                and re.fullmatch(
                    r"\s*(?:Telegram(?: @[A-Za-z0-9_]{5,32})?\s+WhatsApp|WhatsApp[,•\s]+Telegram(?: @[A-Za-z0-9_]{5,32})?)\s*",
                    comment,
                )
                is not None
            ):
                contacts = (
                    f"+{country} ({city}) {number} — предпочитаемый способ связи • WhatsApp, Telegram",
                    email,
                )
                derived["shared_contact_routing_hash"] = _hash(comment)
    return HHVisibleProjection(
        resume=FullVisibleResume(
            target_title=title,
            profile=profile,
            portfolio=portfolio,
            skills=tuple(skills),
            experience=experiences,
            education=education,
            courses=courses,
            languages=languages,
            identity=identity,
            contacts=contacts,
        ),
        platform_representation_gaps=tuple(gaps),
        platform_derived_fields=derived,
    )


def _require_master_authority(snapshot: MasterSnapshot) -> None:
    if snapshot.master_doc_id != MASTER_DOCUMENT_ID:
        raise HHStrictResumeError("MASTER_DOCUMENT_ID_MISMATCH")
    if snapshot.master_revision_id != MASTER_SEMANTIC_REVISION:
        raise HHStrictResumeError("MASTER_REVISION_MISMATCH")
    if snapshot.master_content_hash != MASTER_V2_HASH:
        raise HHStrictResumeError("MASTER_V2_HASH_MISMATCH")
    if len(snapshot.facts) != 75:
        raise HHStrictResumeError("MASTER_PARAGRAPH_COUNT_INVALID")


def _fact_start(fact: Fact) -> int:
    match = _FACT_START_RE.match(fact.fact_id)
    if match is None:
        raise HHStrictResumeError("MASTER_FACTREF_INVALID:" + fact.fact_id)
    return int(match.group(1))


def _unique_fact(
    facts: Sequence[Fact],
    predicate: Any,
    label: str,
) -> Fact:
    matches = [fact for fact in facts if predicate(fact)]
    if len(matches) != 1:
        raise HHStrictResumeError(label + "_INVALID")
    return matches[0]


def _extract_master_portfolio(value: str) -> str:
    match = re.search(r"github\.com/[A-Za-z0-9_.-]+", value)
    if match is None:
        raise HHStrictResumeError("MASTER_PORTFOLIO_INVALID")
    return _canonical_public_link(match.group(0))


def _skills_from_master_fact(fact: Fact) -> tuple[str, ...]:
    if ":" not in fact.text:
        raise HHStrictResumeError("MASTER_SKILL_GROUP_INVALID:" + fact.fact_id)
    group, raw = fact.text.split(":", 1)
    raw = raw.strip().rstrip(".")
    if group.strip() == "Delivery и управление проектами":
        prefix = "Delivery Management, внедрение IT-решений, "
        if not raw.startswith(prefix):
            raise HHStrictResumeError("MASTER_SKILL_GROUP_INVALID:" + fact.fact_id)
        return (
            "Delivery Management",
            "внедрение IT-решений",
            raw[len(prefix) :].strip(),
        )
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _master_experience(
    facts: Sequence[Fact],
) -> tuple[tuple[VisibleExperience, ...], dict[str, tuple[str, ...]]]:
    rows = [fact for fact in facts if not fact.section_id.endswith("_HEADING")]
    entries: list[tuple[Fact, list[Fact]]] = []
    current_date: Fact | None = None
    current: list[Fact] = []
    for fact in rows:
        if _DATE_RANGE_RE.fullmatch(fact.text.strip()):
            if current_date is not None:
                entries.append((current_date, current))
            current_date = fact
            current = []
        elif current_date is not None:
            current.append(fact)
    if current_date is not None:
        entries.append((current_date, current))
    if len(entries) != 5:
        raise HHStrictResumeError("MASTER_EXPERIENCE_COUNT_INVALID")

    output: list[VisibleExperience] = []
    refs: dict[str, tuple[str, ...]] = {}
    for index, (date_fact, body) in enumerate(entries):
        body = [fact for fact in body if not _DURATION_RE.fullmatch(fact.text.strip())]
        if len(body) < 4:
            raise HHStrictResumeError(f"MASTER_EXPERIENCE_STRUCTURE_INVALID:{index}")
        company_fact, location_fact, title_fact, *block_facts = body
        title_parts = tuple(part.strip() for part in title_fact.text.split("\x0b") if part.strip())
        if not title_parts:
            raise HHStrictResumeError(f"MASTER_EXPERIENCE_TITLE_INVALID:{index}")
        historical_title = title_parts[-1]
        start_date, end_date = _parse_master_date_range(date_fact.text)
        blocks = tuple(fact.text for fact in block_facts)
        if not blocks:
            raise HHStrictResumeError(f"MASTER_EXPERIENCE_DESCRIPTION_MISSING:{index}")
        output.append(
            VisibleExperience(
                company=company_fact.text,
                location_url=location_fact.text,
                start_date=start_date,
                end_date=end_date,
                historical_title=historical_title,
                blocks=blocks,
            )
        )
        prefix = f"experience[{index}]"
        refs[prefix + ".company"] = (company_fact.fact_id,)
        refs[prefix + ".location_url"] = (location_fact.fact_id,)
        refs[prefix + ".start_date"] = (date_fact.fact_id,)
        refs[prefix + ".end_date"] = (date_fact.fact_id,)
        refs[prefix + ".historical_title"] = (title_fact.fact_id,)
        for block_index, fact in enumerate(block_facts):
            refs[f"{prefix}.blocks[{block_index}]"] = (fact.fact_id,)
    return tuple(output), refs


def _parse_master_date_range(value: str) -> tuple[str, str | None]:
    match = _DATE_RANGE_RE.fullmatch(value.strip())
    if match is None:
        raise HHStrictResumeError("MASTER_EXPERIENCE_DATE_INVALID")
    start_month = _MONTHS.get(match.group("start_month").casefold())
    if start_month is None:
        raise HHStrictResumeError("MASTER_EXPERIENCE_DATE_INVALID")
    start = f"{int(match.group('start_year')):04d}-{start_month:02d}-01"
    if match.group("present"):
        return start, None
    end_month_name = match.group("end_month")
    end_year = match.group("end_year")
    if end_month_name is None or end_year is None:
        raise HHStrictResumeError("MASTER_EXPERIENCE_DATE_INVALID")
    end_month = _MONTHS.get(end_month_name.casefold())
    if end_month is None:
        raise HHStrictResumeError("MASTER_EXPERIENCE_DATE_INVALID")
    return start, f"{int(end_year):04d}-{end_month:02d}-01"


def _master_education(
    facts: Sequence[Fact],
) -> tuple[tuple[VisibleEducation, ...], dict[str, tuple[str, ...]]]:
    rows = [fact for fact in facts if not fact.section_id.endswith("_HEADING")]
    if len(rows) != 3:
        raise HHStrictResumeError("MASTER_EDUCATION_STRUCTURE_INVALID")
    first_parts = tuple(part.strip() for part in rows[0].text.split("\x0b") if part.strip())
    if len(first_parts) != 2:
        raise HHStrictResumeError("MASTER_EDUCATION_STRUCTURE_INVALID")
    blocks = first_parts + (rows[1].text, rows[2].text)
    refs = {
        "education[0].blocks[0]": (rows[0].fact_id,),
        "education[0].blocks[1]": (rows[0].fact_id,),
        "education[0].blocks[2]": (rows[1].fact_id,),
        "education[0].blocks[3]": (rows[2].fact_id,),
    }
    return (VisibleEducation(blocks),), refs


def _master_courses(
    facts: Sequence[Fact],
) -> tuple[tuple[VisibleCourse, ...], dict[str, tuple[str, ...]]]:
    rows = [fact for fact in facts if not fact.section_id.endswith("_HEADING")]
    courses: list[VisibleCourse] = []
    refs: dict[str, tuple[str, ...]] = {}
    index = 0
    cursor = 0
    while cursor < len(rows):
        year_fact = rows[cursor]
        if _YEAR_RE.fullmatch(year_fact.text.strip()) is None or cursor + 2 >= len(rows):
            raise HHStrictResumeError("MASTER_COURSE_STRUCTURE_INVALID")
        name_fact = rows[cursor + 1]
        detail_fact = rows[cursor + 2]
        blocks = (year_fact.text, name_fact.text, detail_fact.text)
        courses.append(VisibleCourse(blocks))
        refs[f"courses[{index}].blocks[0]"] = (year_fact.fact_id,)
        refs[f"courses[{index}].blocks[1]"] = (name_fact.fact_id,)
        refs[f"courses[{index}].blocks[2]"] = (detail_fact.fact_id,)
        index += 1
        cursor += 3
    if len(courses) != 4:
        raise HHStrictResumeError("MASTER_COURSE_COUNT_INVALID")
    return tuple(courses), refs


def _master_languages(
    facts: Sequence[Fact],
) -> tuple[tuple[VisibleLanguage, ...], dict[str, tuple[str, ...]]]:
    rows = [fact for fact in facts if not fact.section_id.endswith("_HEADING")]
    if len(rows) != 2:
        raise HHStrictResumeError("MASTER_LANGUAGE_COUNT_INVALID")
    output: list[VisibleLanguage] = []
    refs: dict[str, tuple[str, ...]] = {}
    for index, fact in enumerate(rows):
        parts = tuple(
            part.strip() for part in re.split(r"\s+[—–-]\s+", fact.text, maxsplit=1) if part.strip()
        )
        if len(parts) != 2:
            raise HHStrictResumeError(f"MASTER_LANGUAGE_STRUCTURE_INVALID:{index}")
        output.append(VisibleLanguage(parts))
        refs[f"languages[{index}].blocks[0]"] = (fact.fact_id,)
        refs[f"languages[{index}].blocks[1]"] = (fact.fact_id,)
    return tuple(output), refs


def _scalar_text(value: object) -> str | None:
    current = value
    if (
        isinstance(current, list)
        and len(current) == 1
        and isinstance(current[0], Mapping)
        and set(current[0]) == {"string"}
    ):
        current = current[0]["string"]
    if isinstance(current, Mapping):
        for key in ("name", "title", "value", "string", "url"):
            candidate = current.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return None
    if isinstance(current, (int, float)) and not isinstance(current, bool):
        return str(current)
    if isinstance(current, str) and current.strip():
        return current.strip()
    return None


def _unique_recursive_scalar(
    root: Mapping[str, object],
    *,
    aliases: Sequence[str],
) -> str | None:
    found: list[str] = []
    stack: list[object] = [root]
    seen: set[int] = set()
    alias_set = set(aliases)
    while stack:
        value = stack.pop()
        if isinstance(value, Mapping):
            marker = id(value)
            if marker in seen:
                continue
            seen.add(marker)
            for key, child in value.items():
                if key in alias_set:
                    scalar = _scalar_text(child)
                    if scalar is not None:
                        found.append(scalar)
                if isinstance(child, (Mapping, list)):
                    stack.append(child)
        elif isinstance(value, list):
            stack.extend(item for item in value if isinstance(item, (Mapping, list)))
    normalized = {normalize_visible_text(item): item for item in found}
    if not normalized:
        return None
    if len(normalized) != 1:
        raise HHStrictResumeError("HH_VISIBLE_ALIAS_AMBIGUOUS:" + ",".join(aliases))
    return next(iter(normalized.values()))


def _canonical_public_link(value: str) -> str:
    text = value.strip().rstrip("/").removeprefix("https://").removeprefix("http://")
    return text


def _hh_portfolio(resume: Mapping[str, object]) -> tuple[str, ...]:
    values: list[str] = []
    for key in ("personalSite", "portfolio", "portfolioUrls"):
        raw = resume.get(key)
        if isinstance(raw, list):
            for item in raw:
                scalar = _scalar_text(item)
                if scalar is not None:
                    values.append(_canonical_public_link(scalar))
        else:
            scalar = _scalar_text(raw)
            if scalar is not None:
                values.append(_canonical_public_link(scalar))
    unique = tuple(dict.fromkeys(item for item in values if item))
    return unique


def _hh_experience(value: object, index: int) -> VisibleExperience:
    if not isinstance(value, Mapping):
        raise HHStrictResumeError(f"HH_VISIBLE_EXPERIENCE_INVALID:{index}")
    company = _first_scalar(value, ("companyName", "company"))
    position = _first_scalar(value, ("position", "title"))
    start = _first_scalar(value, ("startDate", "start"))
    end = _first_scalar(value, ("endDate", "end"), required=False)
    description = _first_scalar(value, ("description",))
    if company is None or position is None or start is None or description is None:
        raise HHStrictResumeError(f"HH_VISIBLE_EXPERIENCE_INCOMPLETE:{index}")
    blocks = tuple(
        line for line in (part.strip() for part in re.split(r"[\r\n]+", description)) if line
    )
    if not blocks:
        raise HHStrictResumeError(f"FULL_VISIBLE_EXPERIENCE_DESCRIPTION_MISSING:{index}")
    area = _first_scalar(value, ("companyAreaTitle", "companyArea", "area"), required=False)
    url = _first_scalar(value, ("companyUrl", "url"), required=False)
    location_url = None
    if area and url:
        location_url = f"{area}, {_canonical_public_link(url)}/"
    elif area:
        location_url = area
    elif url:
        location_url = _canonical_public_link(url) + "/"
    return VisibleExperience(
        company=company,
        location_url=location_url,
        start_date=start,
        end_date=end,
        historical_title=position,
        blocks=blocks,
    )


def _hh_education(value: object, index: int) -> VisibleEducation:
    if not isinstance(value, Mapping):
        raise HHStrictResumeError(f"HH_VISIBLE_EDUCATION_INVALID:{index}")

    year = _first_scalar(value, ("year",))
    level = _first_scalar(value, ("level", "educationLevel"))
    level = {"higher": "Высшее"}.get(level, level)
    name = _first_scalar(value, ("name",), required=False)
    organization = _first_scalar(value, ("organization",), required=False)

    institution = name or organization
    if institution is None:
        raise HHStrictResumeError(f"HH_VISIBLE_EDUCATION_INCOMPLETE:{index}")

    detail_values: list[str] = []
    if organization is not None and normalize_visible_text(organization) != normalize_visible_text(
        institution
    ):
        detail_values.append(organization)
    for alias in ("result", "faculty", "specialty"):
        item = _first_scalar(value, (alias,), required=False)
        if item is not None and normalize_visible_text(item) not in {
            normalize_visible_text(existing) for existing in detail_values
        }:
            detail_values.append(item)

    blocks = (year, level, institution)
    if detail_values:
        blocks += (", ".join(detail_values),)
    if len(blocks) < 3:
        raise HHStrictResumeError(f"HH_VISIBLE_EDUCATION_INCOMPLETE:{index}")
    return VisibleEducation(blocks)


def _hh_course(value: object, index: int) -> VisibleCourse:
    if not isinstance(value, Mapping):
        raise HHStrictResumeError(f"HH_VISIBLE_COURSE_INVALID:{index}")
    blocks = _structured_blocks(
        value,
        (("year",), ("name",), ("organization",), ("result",)),
    )
    if len(blocks) < 3:
        raise HHStrictResumeError(f"HH_VISIBLE_COURSE_INCOMPLETE:{index}")
    if len(blocks) > 3:
        blocks = blocks[:2] + (", ".join(blocks[2:]),)
    return VisibleCourse(blocks)


def _hh_language(
    value: object,
    index: int,
    *,
    hh_state: Mapping[str, object] | None = None,
    catalog_name: str | None = None,
) -> VisibleLanguage:
    if not isinstance(value, Mapping):
        raise HHStrictResumeError(f"HH_VISIBLE_LANGUAGE_INVALID:{index}")

    name = _first_scalar(value, ("name", "language"), required=False)
    if name is None:
        name = _first_scalar(value, ("title", "label"), required=False)
    if catalog_name is not None:
        if name is not None and normalize_visible_text(name) != normalize_visible_text(
            catalog_name
        ):
            raise HHStrictResumeError("HH_VISIBLE_LANGUAGE_CATALOG_AMBIGUOUS")
        name = catalog_name

    level = _first_scalar(value, ("level", "degree"), required=False)
    if level is not None:
        mapped_level = _HH_LANGUAGE_LEVEL_LABELS.get(level.strip().lower())
        if mapped_level is not None:
            level = mapped_level

    catalog = hh_state.get("resumeLanguages") if isinstance(hh_state, Mapping) else None

    language_ref = value.get("language", value)
    language_id = _reference_id(language_ref)
    if language_id is None:
        language_id = _reference_id(value.get("languageId"))
    if language_id is None:
        language_id = _reference_id(value.get("language_id"))
    if language_id is None:
        language_id = _reference_id(value.get("id"))
    catalog_name = _catalog_label_for_id(catalog, language_id)
    if catalog_name is not None and (
        name is None
        or (
            language_id is not None
            and normalize_visible_text(name) == normalize_visible_text(language_id)
        )
    ):
        name = catalog_name

    level_ref = value.get("level", value.get("degree"))
    level_id = _reference_id(level_ref)
    if level_id is None:
        level_id = _reference_id(value.get("levelId"))
    if level_id is None:
        level_id = _reference_id(value.get("level_id"))
    if level_id is None:
        level_id = _reference_id(value.get("degreeId"))
    if level_id is None:
        level_id = _reference_id(value.get("degree_id"))
    catalog_level = _catalog_label_for_id(catalog, level_id)
    if catalog_level is not None and (
        level is None
        or (
            level_id is not None
            and normalize_visible_text(level) == normalize_visible_text(level_id)
        )
    ):
        level = catalog_level

    if name is None:
        raise HHStrictResumeError("HH_VISIBLE_FIELD_MISSING:name,language")
    if level is None:
        raise HHStrictResumeError("HH_VISIBLE_FIELD_MISSING:level,degree")
    return VisibleLanguage((name, level))


def _language_name_overrides(
    rows: Sequence[object],
    catalog: object,
) -> dict[int, str]:
    # HH /languages uses uid for native numeric identity, not array position.
    # Primary evidence: https://api.hh.ru/languages (2026-10-07).
    # Unknown identities stay unresolved; resumeLanguages=["EN", "RU"]
    # is never interpreted as an indexed language dictionary.
    verified_uid_labels = {"34": "Русский", "57": "Английский"}
    resolved: dict[int, str] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            continue
        raw_id = row.get("languageId", row.get("language_id", row.get("id")))
        reference = _reference_id(raw_id)
        if reference in verified_uid_labels:
            resolved[index] = verified_uid_labels[reference]
    return resolved


def _reference_id(value: object) -> str | None:
    if isinstance(value, Mapping):
        for key in ("id", "value", "code"):
            candidate = value.get(key)
            if isinstance(candidate, (str, int, float)) and not isinstance(candidate, bool):
                text = str(candidate).strip()
                if text:
                    return text
        return None
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        text = str(value).strip()
        return text or None
    return None


def _catalog_label_for_id(catalog: object, target_id: str | None) -> str | None:
    if target_id is None or not isinstance(catalog, (Mapping, list)):
        return None

    matches: list[str] = []
    stack: list[object] = [catalog]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            marker = id(current)
            if marker in seen:
                continue
            seen.add(marker)

            direct = current.get(target_id)
            if isinstance(direct, str) and direct.strip():
                matches.append(direct.strip())
            elif isinstance(direct, Mapping):
                direct_label = _first_scalar(
                    direct,
                    ("name", "title", "label", "text", "string"),
                    required=False,
                )
                if direct_label is not None:
                    matches.append(direct_label)

            if (
                _reference_id(current) == target_id
                or _reference_id(current.get("uid")) == target_id
            ):
                label = _first_scalar(
                    current,
                    ("name", "title", "label", "text", "string"),
                    required=False,
                )
                if label is not None:
                    matches.append(label)
            for child in current.values():
                if isinstance(child, (Mapping, list)):
                    stack.append(child)
        elif isinstance(current, list):
            stack.extend(child for child in current if isinstance(child, (Mapping, list)))

    normalized = {normalize_visible_text(item): item for item in matches}
    if len(normalized) > 1:
        raise HHStrictResumeError("HH_VISIBLE_LANGUAGE_CATALOG_AMBIGUOUS")
    return next(iter(normalized.values())) if normalized else None


def _split_visible_blocks(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in re.split(r"(?:\r?\n)+", value) if part.strip())


def _structured_blocks(
    value: Mapping[str, object],
    groups: Sequence[Sequence[str]],
) -> tuple[str, ...]:
    output: list[str] = []
    for aliases in groups:
        item = _first_scalar(value, aliases, required=False)
        if item is not None:
            output.append(item)
    return tuple(output)


def _first_scalar(
    value: Mapping[str, object],
    aliases: Sequence[str],
    *,
    required: bool = True,
) -> str | None:
    found: list[str] = []
    for alias in aliases:
        if alias not in value:
            continue
        scalar = _scalar_text(value.get(alias))
        if scalar is not None:
            found.append(scalar)
    normalized = {normalize_visible_text(item): item for item in found}
    if len(normalized) > 1:
        raise HHStrictResumeError("HH_VISIBLE_FIELD_AMBIGUOUS:" + ",".join(aliases))
    if not normalized:
        if required:
            raise HHStrictResumeError("HH_VISIBLE_FIELD_MISSING:" + ",".join(aliases))
        return None
    return next(iter(normalized.values()))


def _normalized_block_lines(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(
        normalize_visible_text(line)
        for value in values
        for line in value.splitlines()
        if line.strip()
    )


def _normalized(value: str) -> str:
    return normalize_visible_text(value)


def _normalize_nullable(value: str | None) -> str | None:
    return None if value is None else _normalized(value)


def _hash(value: object) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _normalized_gaps(values: Sequence[str]) -> tuple[str, ...]:
    gaps: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise HHStrictResumeError("PLATFORM_REPRESENTATION_GAP_INVALID")
        gaps.append("PLATFORM_REPRESENTATION_GAP:" + value.strip())
    return tuple(dict.fromkeys(gaps))


def _normalized_derived(values: Mapping[str, str] | None) -> dict[str, str]:
    if values is None:
        return {}
    output: dict[str, str] = {}
    for key, value in values.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(value, str):
            raise HHStrictResumeError("PLATFORM_DERIVED_FIELD_INVALID")
        output[key.strip()] = normalize_visible_text(value)
    return output


def _language_comparison_blocks(language: VisibleLanguage) -> tuple[str, ...]:
    blocks = tuple(_normalized(block) for block in language.blocks)
    if len(blocks) == 2 and blocks[0] in {"Английский", "English"}:
        # HH /dictionaries b1 label; British Council B1 Intermediate primary evidence.
        if blocks[1] in {"Intermediate", "B1 — Средний"}:
            return (blocks[0], "CEFR:B1")
    return blocks


def _strict_diffs(master: FullVisibleResume, observed: FullVisibleResume) -> list[str]:
    expected = full_visible_payload(master)
    actual = full_visible_payload(observed)
    expected["languages"] = [
        {"blocks": list(_language_comparison_blocks(item))} for item in master.languages
    ]
    actual["languages"] = [
        {"blocks": list(_language_comparison_blocks(item))} for item in observed.languages
    ]
    diffs: list[str] = []
    _walk_diff("", expected, actual, diffs)
    for section in _REQUIRED_SECTIONS:
        if not expected.get(section):
            diffs.append(f"master.{section}:empty")
        if not actual.get(section):
            diffs.append(f"observed.{section}:empty")
    if len(master.experience) != 5:
        diffs.append(f"master.experience.count:{len(master.experience)}!=5")
    if len(observed.experience) != 5:
        diffs.append(f"experience.count:{len(observed.experience)}!=5")
    return list(dict.fromkeys(diffs))


def _walk_diff(prefix: str, expected: object, actual: object, diffs: list[str]) -> None:
    if type(expected) is not type(actual):
        diffs.append(prefix or "root")
        return
    if isinstance(expected, dict):
        keys = sorted(set(expected) | set(actual))
        for key in keys:
            path = f"{prefix}.{key}" if prefix else key
            if key not in expected or key not in actual:
                diffs.append(path)
                continue
            _walk_diff(path, expected[key], actual[key], diffs)
        return
    if isinstance(expected, list):
        if len(expected) != len(actual):
            diffs.append(f"{prefix}.count")
            return
        for index, (left, right) in enumerate(zip(expected, actual, strict=True)):
            _walk_diff(f"{prefix}[{index}]", left, right, diffs)
        return
    if expected != actual:
        diffs.append(prefix or "root")


def _compare_multiset(
    label: str,
    expected: Sequence[str],
    actual: Sequence[str],
    diffs: list[str],
) -> None:
    expected_counter = Counter(
        _normalized_block_lines(expected)
        if label.endswith(".blocks")
        else (_normalized(item) for item in expected)
    )
    actual_counter = Counter(
        _normalized_block_lines(actual)
        if label.endswith(".blocks")
        else (_normalized(item) for item in actual)
    )
    if expected_counter == actual_counter:
        return
    missing = expected_counter - actual_counter
    extra = actual_counter - expected_counter
    if missing:
        diffs.append(f"{label}.missing:{dict(missing)}")
    if extra:
        diffs.append(f"{label}.extra:{dict(extra)}")


def _compare_subset(
    label: str,
    expected: Sequence[str],
    actual: Sequence[str],
    diffs: list[str],
) -> None:
    allowed = Counter(_normalized(item) for item in expected)
    candidate = Counter(_normalized(item) for item in actual)
    extra = candidate - allowed
    if extra:
        diffs.append(f"{label}.extra:{dict(extra)}")


def _compare_sequence(
    label: str,
    expected: Sequence[object],
    actual: Sequence[object],
    diffs: list[str],
) -> None:
    if tuple(expected) != tuple(actual):
        diffs.append(label)


def _missing_extra(
    master: FullVisibleResume,
    observed: FullVisibleResume,
    *,
    fork_mode: bool = False,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    missing: list[str] = []
    extra: list[str] = []
    scalar_sections = (
        ("profile", master.profile, observed.profile),
        ("portfolio", master.portfolio, observed.portfolio),
        ("skills", master.skills, observed.skills),
    )
    for label, expected, actual in scalar_sections:
        expected_counter = Counter(_normalized(item) for item in expected)
        actual_counter = Counter(_normalized(item) for item in actual)
        missing_counter = expected_counter - actual_counter
        extra_counter = actual_counter - expected_counter
        for value, count in sorted(missing_counter.items()):
            missing.append(f"{label}:{count}x:{value}")
        for value, count in sorted(extra_counter.items()):
            extra.append(f"{label}:{count}x:{value}")

    if len(observed.experience) < len(master.experience):
        missing.append(f"experience.count:{len(master.experience) - len(observed.experience)}")
    elif len(observed.experience) > len(master.experience):
        extra.append(f"experience.count:{len(observed.experience) - len(master.experience)}")
    return tuple(missing), tuple(extra)


def _list_of_mappings(value: object, label: str) -> list[Mapping[str, object]]:
    if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
        raise HHStrictResumeError("FULL_VISIBLE_FIELD_INVALID:" + label)
    return list(value)


def _string_tuple(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise HHStrictResumeError("FULL_VISIBLE_FIELD_INVALID:" + label)
    return tuple(value)


def _nonempty_string_tuple(value: object, label: str) -> tuple[str, ...]:
    result = _string_tuple(value, label)
    if not result or not all(normalize_visible_text(item) for item in result):
        raise HHStrictResumeError("FULL_VISIBLE_FIELD_EMPTY:" + label)
    return result


def _nonempty_blocks(item: Mapping[str, object], label: str) -> tuple[str, ...]:
    blocks = _string_tuple(item.get("blocks"), label + ".blocks")
    if not blocks or not all(normalize_visible_text(value) for value in blocks):
        raise HHStrictResumeError("FULL_VISIBLE_FIELD_EMPTY:" + label)
    return blocks


def _required_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not normalize_visible_text(value):
        raise HHStrictResumeError("FULL_VISIBLE_FIELD_EMPTY:" + label)
    return value


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not normalize_visible_text(value):
        raise HHStrictResumeError("FULL_VISIBLE_OPTIONAL_FIELD_INVALID")
    return value


def _require_fingerprint(value: str, label: str) -> None:
    if not isinstance(value, str) or _FINGERPRINT.fullmatch(value) is None:
        raise HHStrictResumeError("BLOCKED_" + label + "_INVALID")


__all__ = [
    "BASE_ROLE_TITLE",
    "CANONICAL_BASE_TECHNICAL_TITLE",
    "FULL_VISIBLE_SCHEMA_VERSION",
    "ForkTraceability",
    "FullVisibleResume",
    "HHVisibleProjection",
    "MasterVisibleProjection",
    "FullVisibleVerification",
    "HHStrictResumeError",
    "LEGACY_SENT_RESUME_CLASS",
    "LEGACY_SENT_RESUME_FINGERPRINT",
    "MASTER_DOCUMENT_ID",
    "MASTER_SEMANTIC_REVISION",
    "MASTER_V2_HASH",
    "VisibleCourse",
    "VisibleEducation",
    "VisibleExperience",
    "VisibleLanguage",
    "build_master_visible_projection",
    "full_visible_payload",
    "full_visible_resume_from_hh_applicant_resume",
    "full_visible_resume_from_mapping",
    "full_visible_resume_hash",
    "full_visible_section_hashes",
    "normalize_target_title",
    "normalize_visible_text",
    "require_cover_binding",
    "require_exact_vacancy_title",
    "require_submission_fork",
    "validate_adaptation_operations",
    "validate_fact_refs",
    "validate_fork_traceability",
    "verify_canonical_base_mirror",
    "verify_canonical_master_mirror",
    "verify_vacancy_fork",
]
