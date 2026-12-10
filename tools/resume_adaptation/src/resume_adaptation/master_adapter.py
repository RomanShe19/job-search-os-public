from __future__ import annotations

import re
from typing import Any

from .errors import SourceSnapshotError
from .hashing import stable_hash
from .models import Fact, MasterSnapshot

_SECTION_HEADINGS = (
    ("профессиональный профиль", "PROFILE"),
    ("ключевые навыки", "SKILLS"),
    ("опыт работы", "EXPERIENCE"),
    ("образование", "EDUCATION"),
    ("повышение квалификации, курсы", "COURSES"),
    ("повышение квалификации", "COURSES"),
    ("языки", "LANGUAGES"),
)
_EXPERIENCE_HEADING = re.compile(
    r"^опыт работы(?:\s*[—–-]\s*(?:"
    r"\d+\s+(?:год|года|лет)(?:\s+\d+\s+(?:месяц|месяца|месяцев))?"
    r"|\d+\s+(?:месяц|месяца|месяцев)"
    r"))?$"
)
_SHA256_REF = re.compile(r"^sha256:[0-9a-f]{64}$")


def _heading_section(text: str) -> str | None:
    normalized = " ".join(text.casefold().split())
    if _EXPERIENCE_HEADING.fullmatch(normalized):
        return "EXPERIENCE"
    for heading, section_id in _SECTION_HEADINGS:
        if normalized == heading:
            return section_id
    return None


def build_master_snapshot(
    *,
    document_id: str,
    revision_id: str,
    paragraphs: list[dict[str, Any]],
    expected_document_id: str | None = None,
    expected_revision_id: str | None = None,
    expected_content_hash: str | None = None,
) -> MasterSnapshot:
    if not isinstance(document_id, str) or not document_id.strip():
        raise SourceSnapshotError("master document ID is required")
    if not isinstance(revision_id, str) or not revision_id.strip():
        raise SourceSnapshotError("master revision ID is required")
    document_id = document_id.strip()
    revision_id = revision_id.strip()
    if expected_document_id is not None and (
        not isinstance(expected_document_id, str) or not expected_document_id.strip()
    ):
        raise SourceSnapshotError("expected master document ID is invalid")
    if expected_revision_id is not None and (
        not isinstance(expected_revision_id, str) or not expected_revision_id.strip()
    ):
        raise SourceSnapshotError("expected master revision ID is invalid")
    if expected_content_hash is not None and (
        not isinstance(expected_content_hash, str)
        or _SHA256_REF.fullmatch(expected_content_hash.strip()) is None
    ):
        raise SourceSnapshotError("expected master content hash is invalid")
    if expected_document_id and document_id != expected_document_id.strip():
        raise SourceSnapshotError("master document ID does not match accepted source")
    if expected_revision_id and revision_id != expected_revision_id.strip():
        raise SourceSnapshotError("master revision ID does not match accepted pinned revision")
    if not isinstance(paragraphs, list):
        raise SourceSnapshotError("master paragraphs must be a list")

    normalized: list[dict[str, Any]] = []
    facts: dict[str, Fact] = {}
    current_section = "HEADER"
    for paragraph in paragraphs:
        if not isinstance(paragraph, dict):
            raise SourceSnapshotError("master paragraph must be an object")
        text_raw = paragraph.get("text")
        if not isinstance(text_raw, str):
            raise SourceSnapshotError("master paragraph text must be a string")
        text = text_raw.strip()
        if not text:
            continue
        start = paragraph.get("startIndex")
        end = paragraph.get("endIndex")
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
        ):
            raise SourceSnapshotError("master paragraph requires integer startIndex/endIndex")
        if start < 0 or end <= start:
            raise SourceSnapshotError("master paragraph endIndex must be greater than startIndex")

        heading_section = _heading_section(text)
        if heading_section is not None:
            current_section = heading_section
            section_id = f"{heading_section}_HEADING"
        else:
            section_id = current_section

        tab_raw = paragraph.get("tabId")
        if tab_raw is not None and not isinstance(tab_raw, str):
            raise SourceSnapshotError("master paragraph tabId must be a string")
        tab_id = (tab_raw or "default").strip() or "default"
        locator = f"gdoc:{document_id}:tab:{tab_id}:range:{start}-{end}"
        semantic = {
            "tab_id": tab_id,
            "start": start,
            "end": end,
            "text": text,
        }
        paragraph_hash = stable_hash(semantic)
        fact_id = f"MASTER-{start}-{paragraph_hash[:10]}"
        if fact_id in facts:
            raise SourceSnapshotError(f"duplicate master FactRef: {fact_id}")
        facts[fact_id] = Fact(
            fact_id=fact_id,
            text=text,
            source_locator=locator,
            source_revision=revision_id,
            section_id=section_id,
        )
        normalized.append(semantic)

    if not facts:
        raise SourceSnapshotError("master snapshot contains no non-empty paragraphs")

    # Preserve the accepted content-hash semantics. Section IDs are deterministic
    # derived metadata and intentionally do not alter source identity.
    content_hash = stable_hash(
        {
            "document_id": document_id,
            "paragraphs": normalized,
        }
    )
    if expected_content_hash and f"sha256:{content_hash}" != expected_content_hash.strip():
        raise SourceSnapshotError("master content does not match accepted pinned snapshot")
    return MasterSnapshot(
        master_doc_id=document_id,
        master_revision_id=revision_id,
        master_content_hash=content_hash,
        facts=facts,
    )
