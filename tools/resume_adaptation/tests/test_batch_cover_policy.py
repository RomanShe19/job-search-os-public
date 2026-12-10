from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from resume_adaptation.batch_cover_policy import FINAL, load_covers, require_cover
from resume_adaptation.batch_execution import BatchItemBlock, BatchSystemicStop




from resume_adaptation.cover_editorial_gate import (
    CANONICAL_SKILLS, PROJECT_POLICY, REDAKTURA_CHECKS, REDPOLITIKA_CHECKS,
)


def accepted_editorial_review(opp, vacancy, content):
    return {
        "schema_version": 1, "status": "PASS",
        "opportunity_id": opp, "vacancy_id": vacancy,
        "cover_sha256": "sha256:" + hashlib.sha256(content.encode("utf8")).hexdigest(),
        "canonical_skills": CANONICAL_SKILLS, "project_policy": PROJECT_POLICY,
        "reviewer": "assistant_editorial_manual",
        "reviewed_at": "2026-10-08T11:00:00+00:00",
        "checks": {
            "redaktura": {x: "PASS" for x in REDAKTURA_CHECKS},
            "redpolitika": {x: "PASS" for x in REDPOLITIKA_CHECKS},
        },
        "evidence_note": (
            "Test-only review fixture: verified concrete reader need, chosen facts, "
            "visible paragraph rhythm and accepted cover genre against the exact "
            "opportunity. This is not a real editorial approval for an application."
        ),
    }


def fixture(tmp_path, salary=False):
    fact="MASTER-1710-60e9f6ed03"
    fact2="MASTER-1991-a7dd68cadb"
    text=("Здравствуйте!\n\n"
          "В OSMI Cards запустил 20+ B2B-проектов внедрения и управлял сроками.\n\n"
          "В Tapper согласовывал задачи команды и партнёров для запуска продукта.\n\n"
          +FINAL)
    entry={"vacancy_id":"134681533","text":text,
           "sha256":"sha256:"+hashlib.sha256(text.encode("utf8")).hexdigest(),
           "core":["задачи и сроки","работа с клиентом"],
           "fact_refs":[fact,fact2],"salary_required":salary,
           "salary_accepted":None,
           "editorial_review":accepted_editorial_review("OPP-0050","134681533",text)}
    path=tmp_path/"covers.json"
    path.write_text(json.dumps({"schema_version":1,"scope":["OPP-0050"],"covers":{"OPP-0050":entry}}))
    jd="Укажите желаемый уровень заработной платы" if salary else "Работа с командой и клиентом"
    freshness={"rows":[{"opportunity_id":"OPP-0050","vacancy_id":"134681533","description":jd}]}
    master=SimpleNamespace(snapshot=SimpleNamespace(facts={fact:"a",fact2:"b"}))
    return path,freshness,master

def test_always_required_even_hh_optional_with_toggle(tmp_path):
    path,fresh,master=fixture(tmp_path)
    covers=load_covers(path,freshness=fresh,master=master)
    form={"form":{"response_letter_required":False,"cover_control_count":0,
                  "qa_tokens":["vacancy-response-letter-toggle"]}}
    text, required=require_cover("OPP-0050",{"cover":""},form,covers)
    assert required is True and text.endswith(FINAL)
    with pytest.raises(BatchItemBlock,match="ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE"):
        require_cover("OPP-0050",{"cover":""},{"form":{"cover_control_count":0}},covers)

def test_user_requested_salary_blocks_before_hh_write(tmp_path):
    path,fresh,master=fixture(tmp_path,salary=True)
    covers=load_covers(path,freshness=fresh,master=master)
    with pytest.raises(BatchItemBlock,match="SALARY_REQUIRED_USER_DECISION_MISSING"):
        require_cover("OPP-0050",{"cover":""},{"form":{"cover_control_count":1}},covers)

def test_unknown_fact_and_cover_drift_fail_closed(tmp_path):
    path,fresh,master=fixture(tmp_path)
    obj=json.loads(path.read_text())
    obj["covers"]["OPP-0050"]["fact_refs"]=["MASTER-999","MASTER-1710-60e9f6ed03"]
    path.write_text(json.dumps(obj))
    with pytest.raises(BatchItemBlock,match="COVER_FACT_TRACE_INCOMPLETE"):
        load_covers(path,freshness=fresh,master=master)
    obj["covers"]["OPP-0050"]["fact_refs"]=["MASTER-1710-60e9f6ed03","MASTER-1991-a7dd68cadb"]
    obj["covers"]["OPP-0050"]["text"]="Изменено без нового digest. "+FINAL
    path.write_text(json.dumps(obj))
    with pytest.raises(BatchSystemicStop,match="COVER_PAYLOAD_HASH_DRIFT"):
        load_covers(path,freshness=fresh,master=master)

def test_existing_cover_cannot_be_silently_rewritten(tmp_path):
    path,fresh,master=fixture(tmp_path)
    covers=load_covers(path,freshness=fresh,master=master)
    with pytest.raises(BatchItemBlock,match="ACCEPTED_COVER_CHANGED"):
        require_cover("OPP-0050",{"cover":"Accepted prior"},
                      {"form":{"cover_control_count":1}},covers)


def test_original_sha256_correct_but_one_line_cover_must_be_blocked(tmp_path):
    path,fresh,master=fixture(tmp_path)
    doc=json.loads(path.read_text(encoding="utf8"))
    original=doc["covers"]["OPP-0050"]["text"]
    bad=original.replace("\n\n", " ")
    doc["covers"]["OPP-0050"]["text"]=bad
    doc["covers"]["OPP-0050"]["sha256"]="sha256:"+hashlib.sha256(bad.encode("utf8")).hexdigest()
    path.write_text(json.dumps(doc,ensure_ascii=False),encoding="utf8")
    with pytest.raises(BatchItemBlock,match="COVER_FORMAT_PARAGRAPHS_MISSING"):
        load_covers(path,freshness=fresh,master=master)


def test_existing_valid_sha256_with_missing_greeting_blocks_before_binding(tmp_path):
    path,fresh,master=fixture(tmp_path)
    doc=json.loads(path.read_text(encoding="utf8"))
    invalid=doc["covers"]["OPP-0050"]["text"].removeprefix("Здравствуйте!\n\n")
    doc["covers"]["OPP-0050"]["text"]=invalid
    doc["covers"]["OPP-0050"]["sha256"]="sha256:"+hashlib.sha256(invalid.encode("utf8")).hexdigest()
    path.write_text(json.dumps(doc,ensure_ascii=False),encoding="utf8")
    with pytest.raises(BatchItemBlock,match="COVER_FORMAT_GREETING_REQUIRED"):
        load_covers(path,freshness=fresh,master=master)
