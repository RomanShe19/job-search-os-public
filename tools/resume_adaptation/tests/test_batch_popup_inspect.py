"""#137 ordinary vacancy popup read-only observer: local contract regressions."""
from __future__ import annotations
import json
from pathlib import Path

import pytest
from resume_adaptation.batch_popup_inspect import inspect_popups_from_freshness
from resume_adaptation.hh_application_surface import (
    ApplicationCoordinator, HHApplicationSurfaceError, VacancyPopupInspectResult,
)

VACANCY = "136978941"
OPP = "OPP-0060"


def _freshness(tmp_path: Path, **changes: object) -> Path:
    row = {
        "opportunity_id": OPP,
        "vacancy_id": VACANCY,
        "url": f"https://hh.ru/vacancy/{VACANCY}",
        "evidence_status": "LIVE",
    }
    row.update(changes)
    path = tmp_path / "fresh.json"
    path.write_text(json.dumps({
        "mode": "READ_ONLY", "checks": 1, "rows": [row], "stop_reason": None,
    }), encoding="utf-8")
    return path


class ReadOnlySurface:
    calls: list[str] = []
    def __init__(self, **kw: object) -> None:
        assert kw["timeout_seconds"] == 45
    def __enter__(self) -> "ReadOnlySurface":
        return self
    def __exit__(self, *args: object) -> None:
        return None
    def inspect_vacancy_popup(self, *, vacancy_id: str) -> VacancyPopupInspectResult:
        self.calls.append(vacancy_id)
        return VacancyPopupInspectResult(1, vacancy_id, 11, 1, tuple(f"Family {i}" for i in range(11)))


def test_popup_reads_normal_page_without_promotion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from resume_adaptation import batch_popup_inspect
    ReadOnlySurface.calls = []
    monkeypatch.setattr(batch_popup_inspect, "BrowserNativeApplicationSurface", ReadOnlySurface)
    report = inspect_popups_from_freshness(_freshness(tmp_path))
    assert report["stop_reason"] is None
    assert report["rows"][0]["status"] == "UI_CHOOSER_OBSERVED_NOT_BOUND"
    assert report["rows"][0]["form"]["resume_option_count"] == 11
    assert report["ready"] == report["application_submits"] == report["pipeline_writes"] == 0
    assert report["rows"][0]["exact_resume_id_verified"] is False
    assert ReadOnlySurface.calls == [VACANCY]


@pytest.mark.parametrize("broken", [
    {"url": "https://hh.ru/vacancy/123456789"},
    {"evidence_status": "BLOCKED"},
    {"vacancy_id": "0"},
])
def test_popup_identity_and_skips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: dict) -> None:
    from resume_adaptation import batch_popup_inspect
    ReadOnlySurface.calls = []
    monkeypatch.setattr(batch_popup_inspect, "BrowserNativeApplicationSurface", ReadOnlySurface)
    path = _freshness(tmp_path, **broken)
    if broken == {"evidence_status": "BLOCKED"}:
        report = inspect_popups_from_freshness(path)
        assert report["rows"][0]["status"] == "SKIPPED_NOT_LIVE"
        assert ReadOnlySurface.calls == []
    else:
        with pytest.raises(ValueError, match="IDENTITY_INVALID"):
            inspect_popups_from_freshness(path)


def test_popup_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from resume_adaptation import batch_popup_inspect
    class FailingSurface(ReadOnlySurface):
        def inspect_vacancy_popup(self, *, vacancy_id: str) -> VacancyPopupInspectResult:
            raise HHApplicationSurfaceError("APP_POPUP_RADIOS_NOT_OBSERVED")
    monkeypatch.setattr(batch_popup_inspect, "BrowserNativeApplicationSurface", FailingSurface)
    report = inspect_popups_from_freshness(_freshness(tmp_path))
    assert report["stop_reason"] == "SYSTEMIC_HH_POPUP_SURFACE:APP_POPUP_RADIOS_NOT_OBSERVED"
    assert report["application_submits"] == report["pipeline_writes"] == 0


def test_coordinator_accepts_only_bound_request_identity() -> None:
    coordinator = ApplicationCoordinator()
    coordinator.begin_popup_inspect(vacancy_id=VACANCY)
    active = coordinator._active
    assert active is not None
    assert active.url == f"https://hh.ru/vacancy/{VACANCY}"
    good = {"action": "vacancy_popup_observed", "state": "VACANCY_POPUP_CHOOSER_OBSERVED",
            "vacancy_id": VACANCY, "resume_option_count": 3, "selected_radio_count": 1,
            "resume_labels": ["A", "B", "C"], "observation_scope": "POPUP_DIALOG",
            "exact_resume_id_verified": False,
            "application_submits": 0}
    observed = coordinator._parse_popup_inspect(good, active)
    assert observed.safe_summary()["exact_resume_id_verified"] is False
    magritte = coordinator._parse_popup_inspect(
        {**good, "observation_scope": "HH_MAGRITTE_RESUME_CARDS"}, active
    )
    assert magritte.observation_scope == "HH_MAGRITTE_RESUME_CARDS"
    assert magritte.safe_summary()["exact_resume_id_verified"] is False
    probe = {"inner_hash_count": 0, "outer_hash_count": 0,
             "inner_numeric_count": 3, "outer_numeric_count": 0,
             "initial_state_verified": 0, "initial_complete_count": 0}
    probed = coordinator._parse_popup_inspect(
        {**good, "observation_scope": "HH_MAGRITTE_RESUME_CARDS", "identity_probe": probe}, active)
    assert probed.safe_summary()["identity_probe"] == probe
    assert probed.safe_summary()["exact_resume_id_verified"] is False
    bridge = {**probe, "state_bridge_observed": 1, "state_bridge_target_control_count": 0,
              "state_bridge_selected_count": 1, "state_bridge_failure": 0}
    cards = {**bridge, "bridge_card_count": 3, "bridge_props_single_count": 0,
             "bridge_fiber_direct_single_count": 0, "bridge_fiber_ancestor_single_count": 3,
             "bridge_fiber_unique_depth_max": 2, "bridge_actionable_single_count": 0}
    for diagnostic in (bridge, cards):
        checked = coordinator._parse_popup_inspect(
            {**good, "observation_scope": "HH_MAGRITTE_RESUME_CARDS",
             "identity_probe": diagnostic}, active)
        assert checked.safe_summary()["exact_resume_id_verified"] is False
    for diagnostic in ({**bridge, "state_bridge_observed": 2},
                       {**bridge, "state_bridge_failure": 1},
                       {**bridge, "state_bridge_observed": 0},
                       {**cards, "bridge_card_count": 4}):
        with pytest.raises(HHApplicationSurfaceError):
            coordinator._parse_popup_inspect(
                {**good, "observation_scope": "HH_MAGRITTE_RESUME_CARDS",
                 "identity_probe": diagnostic}, active)
    for malformed in ({**probe, "raw_id": "private"}, {**probe, "inner_hash_count": 4},
                      {**probe, "inner_hash_count": True},
                      {**probe, "initial_state_verified": 2},
                      {**probe, "initial_complete_count": 1}):
        with pytest.raises(HHApplicationSurfaceError):
            coordinator._parse_popup_inspect(
                {**good, "observation_scope": "HH_MAGRITTE_RESUME_CARDS", "identity_probe": malformed}, active)
    for mutation in [
        {"observation_scope": "UNKNOWN_UI"},
        {"vacancy_id": "136177180"},
        {"selected_radio_count": 2},
        {"application_submits": 1},
        {"exact_resume_id_verified": True},
        {"resume_option_count": 0},
    ]:
        with pytest.raises(HHApplicationSurfaceError):
            coordinator._parse_popup_inspect({**good, **mutation}, active)


def test_popup_dom_diagnostic_stops_and_cannot_promote_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from resume_adaptation import batch_popup_inspect
    diagnostics = {
        "schema_version": 1,
        "dialog_node_count": 1,
        "dialog_visible_node_count": 1,
        "tag_counts": {"DIV": 1},
        "role_counts": {},
        "qa_counts": {"resume-card-selector": 1},
        "structural_samples": [{
            "tag": "DIV", "qa": "resume-card-selector", "role": None,
            "tabindex": "NONE", "aria_checked": "NONE",
            "class_tokens": ["magritte-card"], "children": 0,
        }],
    }

    coordinator = ApplicationCoordinator()
    coordinator.begin_popup_inspect(vacancy_id=VACANCY)
    active = coordinator._active
    assert active is not None
    payload = {
        "action": "vacancy_popup_observed",
        "state": "VACANCY_POPUP_DOM_UNVERIFIED",
        "vacancy_id": VACANCY,
        "resume_option_count": 0,
        "selected_radio_count": 0,
        "observation_scope": "DOM_UNVERIFIED",
        "resume_labels": [],
        "dom_diagnostic": diagnostics,
        "exact_resume_id_verified": False,
        "application_submits": 0,
    }
    result = coordinator._parse_popup_inspect(payload, active)
    assert result.safe_summary()["dom_diagnostic"] == diagnostics
    assert result.state == "VACANCY_POPUP_DOM_UNVERIFIED"
    topology = {**diagnostics, "structural_samples": [{
        **diagnostics["structural_samples"][0],
        "parent_tag": "LABEL", "direct_child_tags": ["INPUT", "DIV"],
    }]}
    enriched = coordinator._parse_popup_inspect({**payload, "dom_diagnostic": topology}, active)
    assert enriched.dom_diagnostic == topology
    probe = {**topology, "card_probe": [{
        "visible": 1, "container_count": 1, "input_count": 1,
        "outer_input_count": 1, "title_count": 1, "icon_count": 1, "label_length": 18,
    }]}
    assert coordinator._parse_popup_inspect({**payload, "dom_diagnostic": probe}, active).dom_diagnostic == probe
    ancestors = {**topology, "structural_samples": [{
        **topology["structural_samples"][0], "parent_qa": None,
        "ancestor_tags": ["DIV", "LABEL"],
    }]}
    assert coordinator._parse_popup_inspect({**payload, "dom_diagnostic": ancestors}, active).dom_diagnostic == ancestors
    page = {**diagnostics, "page_probe": {
        "main_qa_count": 0, "visible_main_qa_count": 0,
        "archived_text_present": 1, "not_found_text_present": 0,
    }}
    parsed_page = coordinator._parse_popup_inspect({**payload, "dom_diagnostic": page}, active)
    assert parsed_page.state == "VACANCY_POPUP_DOM_UNVERIFIED"
    assert parsed_page.dom_diagnostic == page
    for malformed in (
        {**page, "page_probe": {**page["page_probe"], "raw_text": "private"}},
        {**page, "page_probe": {**page["page_probe"], "archived_text_present": 2}},
        {**page, "page_probe": {**page["page_probe"], "main_qa_count": True}},
        {**probe, "card_probe": probe["card_probe"] * 21},
        {**probe, "card_probe": [{"raw_html": "private"}]},
        {**ancestors, "structural_samples": [{**ancestors["structural_samples"][0], "ancestor_tags": ["DIV"] * 7}]},
    ):
        with pytest.raises(HHApplicationSurfaceError):
            coordinator._parse_popup_inspect({**payload, "dom_diagnostic": malformed}, active)
    for bad in (
        {"parent_tag": "<private>"},
        {"direct_child_tags": ["INPUT"] * 9},
        {"direct_child_tags": ["<private>"]},
        {"direct_child_tags": None},
    ):
        invalid = {**topology, "structural_samples": [{**topology["structural_samples"][0], **bad}]}
        with pytest.raises(HHApplicationSurfaceError):
            coordinator._parse_popup_inspect({**payload, "dom_diagnostic": invalid}, active)

    class DiagnosticSurface(ReadOnlySurface):
        def inspect_vacancy_popup(self, *, vacancy_id: str) -> VacancyPopupInspectResult:
            assert vacancy_id == VACANCY
            return result

    monkeypatch.setattr(batch_popup_inspect, "BrowserNativeApplicationSurface", DiagnosticSurface)
    report = inspect_popups_from_freshness(_freshness(tmp_path))
    assert report["stop_reason"] == "SYSTEMIC_HH_POPUP_SURFACE:APP_POPUP_DOM_SCHEMA_UNVERIFIED"
    assert report["rows"][0]["status"] == "STOPPED_SYSTEMIC"
    assert report["rows"][0]["form"]["dom_diagnostic"] == diagnostics
    assert report["ready"] == report["application_submits"] == report["pipeline_writes"] == 0

    for edit in (
        {"vacancy_id": "136177180"},
        {"application_submits": 1},
        {"exact_resume_id_verified": True},
        {"resume_option_count": 1},
        {"dom_diagnostic": {**diagnostics, "raw_html": "<private>"}},
        {"dom_diagnostic": {**diagnostics, "structural_samples": [{
            **diagnostics["structural_samples"][0], "text": "private"
        }]}},
    ):
        with pytest.raises(HHApplicationSurfaceError):
            coordinator._parse_popup_inspect({**payload, **edit}, active)


def test_popup_target_strict() -> None:
    from resume_adaptation.hh_application_surface import _validate_popup_target
    _validate_popup_target(f"https://hh.ru/vacancy/{VACANCY}", vacancy_id=VACANCY)
    for wrong in [
        f"https://hh.ru/vacancy/{VACANCY}?from=search",
        "http://hh.ru/vacancy/" + VACANCY,
        "https://evil.example/vacancy/" + VACANCY,
        "https://hh.ru/applicant/vacancy_response?vacancyId=" + VACANCY,
    ]:
        with pytest.raises(HHApplicationSurfaceError):
            _validate_popup_target(wrong, vacancy_id=VACANCY)


def test_archived_ui_overrides_get_live_and_continues_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from resume_adaptation import batch_popup_inspect
    path = _freshness(tmp_path)
    packet = json.loads(path.read_text())
    packet["rows"].append({**packet["rows"][0], "opportunity_id": "OPP-0064",
                          "vacancy_id": "134674373", "url": "https://hh.ru/vacancy/134674373"})
    packet["checks"] = 2
    path.write_text(json.dumps(packet))
    class ArchiveThenLive(ReadOnlySurface):
        def inspect_vacancy_popup(self, *, vacancy_id: str) -> VacancyPopupInspectResult:
            if vacancy_id == VACANCY:
                raise HHApplicationSurfaceError("APP_POPUP_VACANCY_ARCHIVED")
            return super().inspect_vacancy_popup(vacancy_id=vacancy_id)
    monkeypatch.setattr(batch_popup_inspect, "BrowserNativeApplicationSurface", ArchiveThenLive)
    report = inspect_popups_from_freshness(path)
    assert report["stop_reason"] is None
    assert report["checks"] == 2
    assert [r["status"] for r in report["rows"]] == ["SKIPPED_ARCHIVED", "UI_CHOOSER_OBSERVED_NOT_BOUND"]
    assert report["ready"] == report["pipeline_writes"] == report["application_submits"] == 0
