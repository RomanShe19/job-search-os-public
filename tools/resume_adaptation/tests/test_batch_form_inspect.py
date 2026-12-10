import json
from types import SimpleNamespace

from resume_adaptation import batch_form_inspect as m


def test_form_local_skip_continues(monkeypatch, tmp_path):
    receipt=tmp_path/"fresh.json"
    receipt.write_text(json.dumps({"checks":3,"stop_reason":None,"rows":[
        {"opportunity_id":"OPP-0042","vacancy_id":"136958019","title":"A","evidence_status":"LIVE"},
        {"opportunity_id":"OPP-0043","vacancy_id":"137027770","title":"B","evidence_status":"LIVE"},
        {"opportunity_id":"OPP-0045","vacancy_id":"137067911","title":"C","evidence_status":"LIVE"},
    ]}),encoding="utf-8")
    forms=[
        SimpleNamespace(vacancy_id="136958019",vacancy_title="A",already_applied=True,
          response_allowed=False,response_impossible=True),
        SimpleNamespace(vacancy_id="137027770",vacancy_title="B",already_applied=False,
          response_allowed=True,response_impossible=True),
        SimpleNamespace(vacancy_id="137067911",vacancy_title="C",already_applied=False,
          response_allowed=True,response_impossible=False,
          candidate_resume_ids=("verified_res_01234567890123456789",)),
    ]
    for x in forms:
        x.chooser_observation_state = "ALREADY_RENDERED"
        x.safe_summary=lambda: {"state":"INSPECTED"}
    class Surface:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def inspect_form(self, **kw): return forms.pop(0)
    monkeypatch.setattr(m,"BrowserNativeApplicationSurface",Surface)
    got=m.inspect_from_freshness(receipt)
    assert [x["status"] for x in got["rows"]]==[
        "SKIPPED_ALREADY_SUBMITTED","BLOCKED_ITEM_LOCAL","ELIGIBLE"
    ]
    assert got["stop_reason"] is None


def test_form_title_drift_stops(monkeypatch,tmp_path):
    receipt=tmp_path/"fresh.json"
    receipt.write_text(json.dumps({"checks":2,"stop_reason":None,"rows":[
        {"opportunity_id":"OPP-0042","vacancy_id":"136958019","title":"Exact","evidence_status":"LIVE"},
        {"opportunity_id":"OPP-0043","vacancy_id":"137027770","title":"Next","evidence_status":"LIVE"}]}))
    x=SimpleNamespace(vacancy_id="136958019",vacancy_title="Not exact",
          already_applied=False,response_allowed=True,response_impossible=False,
          safe_summary=lambda: {})
    class Surface:
        def __init__(self,**kw): pass
        def __enter__(self): return self
        def __exit__(self,*a): pass
        def inspect_form(self,**kw): return x
    monkeypatch.setattr(m,"BrowserNativeApplicationSurface",Surface)
    got=m.inspect_from_freshness(receipt)
    assert got["checks"]==1
    assert got["stop_reason"]=="CROSS_SOURCE_VACANCY_TITLE_OR_ID_DRIFT"


def test_initial_hh_flag_cannot_disprove_selector_shown_in_user_ui(monkeypatch, tmp_path):
    source = tmp_path / "fresh.json"
    source.write_text(json.dumps({"checks": 1, "stop_reason": None, "rows": [{
        "opportunity_id": "OPP-0067", "vacancy_id": "136400333",
        "title": "Аккаунт-менеджер", "evidence_status": "LIVE",
    }]}), encoding="utf-8")
    observed = SimpleNamespace(
        vacancy_id="136400333", vacancy_title="Аккаунт-менеджер",
        already_applied=False, response_allowed=True, response_impossible=True,
        candidate_resume_ids=(), selected_resume_ids=(),
        safe_summary=lambda: {"server_resume_count": 11,
                              "hidden_server_resume_count": 11,
                              "candidate_resume_count": 0,
                              "selected_resume_count": 0},
    )

    class Surface:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def inspect_form(self, **kwargs): return observed

    monkeypatch.setattr(m, "BrowserNativeApplicationSurface", Surface)
    out = m.inspect_from_freshness(source)
    assert out["stop_reason"] is None
    assert out["rows"][0]["status"] == "BLOCKED_ITEM_LOCAL"
    assert out["rows"][0]["reason"] == "HH_INITIAL_STATE_NOT_UI_PROOF"
    assert out["application_submits"] == out["pipeline_writes"] == 0


def test_response_flag_without_expanded_chooser_is_not_eligible(monkeypatch, tmp_path):
    source = tmp_path / "fresh.json"
    source.write_text(json.dumps({"checks": 1, "stop_reason": None, "rows": [{
        "opportunity_id": "OPP-0060", "vacancy_id": "136978941",
        "title": "Руководитель проектов", "evidence_status": "LIVE",
    }]}), encoding="utf-8")
    observed = SimpleNamespace(
        vacancy_id="136978941", vacancy_title="Руководитель проектов",
        already_applied=False, response_allowed=True, response_impossible=False,
        candidate_resume_ids=(), selected_resume_ids=(),
        safe_summary=lambda: {"candidate_resume_count": 0,
                              "selected_resume_count": 0},
    )

    class Surface:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def inspect_form(self, **kwargs): return observed

    monkeypatch.setattr(m, "BrowserNativeApplicationSurface", Surface)
    out = m.inspect_from_freshness(source)
    assert out["rows"][0]["status"] == "BLOCKED_ITEM_LOCAL"
    assert out["rows"][0]["reason"] == "HH_COLLAPSED_RESUME_CHOOSER_UNINSPECTED"
    assert out["application_submits"] == out["pipeline_writes"] == 0


def test_expanded_hh_ui_candidates_override_stale_initial_impossible(monkeypatch, tmp_path):
    receipt = tmp_path / "fresh.json"
    receipt.write_text(json.dumps({"checks": 1, "stop_reason": None, "rows": [{
        "opportunity_id": "OPP-0067", "vacancy_id": "136400333",
        "title": "IT Account", "evidence_status": "LIVE",
    }]}), encoding="utf8")
    x = SimpleNamespace(
        vacancy_id="136400333", vacancy_title="IT Account",
        already_applied=False, response_allowed=True, response_impossible=True,
        candidate_resume_ids=("a" * 32,), selected_resume_ids=(),
        chooser_observation_state="EXPANDED_READ_ONLY",
        safe_summary=lambda: {
            "candidate_resume_count": 1, "selected_resume_count": 0,
            "chooser_observation_state": "EXPANDED_READ_ONLY",
            "response_impossible": True,
        },
    )
    class Surface:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def inspect_form(self, **kwargs): return x
    monkeypatch.setattr(m, "BrowserNativeApplicationSurface", Surface)
    got = m.inspect_from_freshness(receipt)
    assert got["rows"][0]["status"] == "ELIGIBLE"
    assert got["rows"][0]["reason"] == "HH_CHOOSER_CANDIDATES_OBSERVED_NOT_BOUND"
    assert got["application_submits"] == 0
