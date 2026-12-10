"""#135 user override: a vacancy-specific, exact-bound cover is required for EVERY HH response."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .batch_execution import BatchItemBlock, BatchSystemicStop
from .cover_format_gate import CLOSING, CoverFormatError, validate_cover_format
from .cover_editorial_gate import CoverEditorialError, verify_editorial_review

FINAL = CLOSING
_BANNED = re.compile(
    r"(?:заинтересовала позиция|откликаюсь на вакансию|"
    r"мне близок|мне особенно релевант|мой опыт релевант|"
    r"релевантен мой опыт|опыт совпадает|мой опыт подходит|"
    r"у меня нет опыта|хотя у меня нет|не полностью соответствую)",
    re.IGNORECASE,
)
_SALARY = re.compile(r"(?:желаем\w*\s+уровень\s+заработной\s+платы|ожидаем\w*\s+зарплат)",re.I)

def load_covers(path: Path, *, freshness: dict, master: Any) -> dict[str,dict]:
    doc=json.loads(path.read_text(encoding="utf8"))
    if doc.get("schema_version")!=1 or set(doc.get("covers",{})) != set(doc.get("scope",[])):
        raise BatchSystemicStop("COVER_SCOPE_INVALID")
    fresh={r["opportunity_id"]:r for r in freshness["rows"]}
    accepted={}
    for opp, item in doc["covers"].items():
        row=fresh.get(opp)
        if not row or row.get("vacancy_id")!=item.get("vacancy_id"):
            raise BatchSystemicStop("COVER_HH_OPP_IDENTITY_DRIFT")
        text=item.get("text")
        if not isinstance(text,str) or not text.strip() or len(text)>10000:
            raise BatchItemBlock("COVER_TEXT_REQUIRED")
        sha="sha256:"+hashlib.sha256(text.encode("utf8")).hexdigest()
        if sha!=item.get("sha256"):
            raise BatchSystemicStop("COVER_PAYLOAD_HASH_DRIFT:"+opp)
        try:
            validate_cover_format(text)
        except CoverFormatError as exc:
            raise BatchItemBlock(str(exc)+":"+opp) from exc
        if _BANNED.search(text):
            raise BatchItemBlock("COVER_PRE_SEND_AUTHORING_GUARD:"+opp)
        try:
            verify_editorial_review(opportunity_id=opp, vacancy_id=row["vacancy_id"],
                                    cover_text=text, review=item.get("editorial_review"))
        except CoverEditorialError as exc:
            raise BatchItemBlock(str(exc)+":"+opp) from exc
        refs=item.get("fact_refs",[])
        if len(refs)<2 or len(set(refs))!=len(refs) or any(ref not in master.snapshot.facts for ref in refs):
            raise BatchItemBlock("COVER_FACT_TRACE_INCOMPLETE:"+opp)
        core=item.get("core",[])
        if not isinstance(core,list) or len(core)<2 or any(not isinstance(x,str) or not x.strip() for x in core):
            raise BatchItemBlock("COVER_VACANCY_CORE_UNPROVEN:"+opp)
        jd=str(row.get("description",""))
        salary_required=bool(_SALARY.search(jd))
        if bool(item.get("salary_required"))!=salary_required:
            raise BatchSystemicStop("COVER_MECHANICS_SALARY_DRIFT:"+opp)
        if salary_required and not str(item.get("salary_accepted") or "").strip():
            item=dict(item)
            item["mechanics_block"]="SALARY_REQUIRED_USER_DECISION_MISSING"
        accepted[opp]=dict(item)
    return accepted

def require_cover(opp: str, row: dict, form: dict, covers: dict[str,dict]) -> tuple[str,bool]:
    item=covers.get(opp)
    if not item:
        raise BatchItemBlock("COVER_MANDATORY_MISSING:"+opp)
    if item.get("mechanics_block"):
        raise BatchItemBlock(str(item["mechanics_block"]))
    text=str(item["text"])
    try:
        validate_cover_format(text)
    except CoverFormatError as exc:
        raise BatchItemBlock(str(exc)+":"+opp) from exc
    try:
        verify_editorial_review(opportunity_id=opp, vacancy_id=item["vacancy_id"],
                                cover_text=text, review=item.get("editorial_review"))
    except CoverEditorialError as exc:
        raise BatchItemBlock(str(exc)+":"+opp) from exc
    previous=str(row.get("cover") or "")
    if previous and previous!=text:
        raise BatchItemBlock("ACCEPTED_COVER_CHANGED_OR_DOWNGRADED")
    fields=form.get("form") or {}
    count=int(fields.get("cover_control_count",0))
    tokens=set(fields.get("qa_tokens",[]))
    if count!=1 and not (count==0 and "vacancy-response-letter-toggle" in tokens
                         and fields.get("response_letter_required") is False):
        raise BatchItemBlock("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE")
    return text,True
