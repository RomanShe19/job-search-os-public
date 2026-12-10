from __future__ import annotations

import hashlib
import inspect
from pathlib import Path
from contextlib import nullcontext

import pytest

from resume_adaptation import vps_application_runtime as runtime
from resume_adaptation.hh_application_surface import ApplicationCoordinator, HHApplicationSurfaceError
from hh_retrieval.browser_exact_transport import BrowserNativeExactFetcher
from test_issue144_prepare_only import OPP, VAC, packet, targets, acceptances
from resume_adaptation.issue144_prepare_only import run_prepare_only
from resume_adaptation.semantic_native_host import RuntimeDependencies
from test_semantic_sheets_host import FakeHost

SYNTHETIC_COVER = ("Здравствуйте!\n\nВнедрял IT-решения и координировал работу команды разработки."
                   "\n\nСобирал требования и контролировал запуск проектов."
                   "\n\nБуду рад обсудить мой опыт и ваши задачи на интервью.")


def test_prepare_only_coordinator_rejects_before_enqueue():
    coordinator = ApplicationCoordinator(allowed_actions=frozenset({"prepare_vacancy_popup"}))
    for action in ("submit_popup_once", "bind_popup_target", "inspect_form", "write_issue130_canonical_title"):
        with pytest.raises(HHApplicationSurfaceError, match="APP_ACTION_NOT_ALLOWLISTED"):
            coordinator._begin(action=action, url="https://hh.ru/applicant/profile/me", vacancy_id="123456789")
    assert coordinator._active is None
    assert coordinator._next_request_id == 1


def test_vacancy_fetcher_is_canonical_exact_fetcher_without_m23_wakeup():
    assert "chrome_launcher" in inspect.signature(BrowserNativeExactFetcher).parameters
    assert hasattr(BrowserNativeExactFetcher, "fetch")
    assert not hasattr(runtime.BrowserNativeExtensionGetOnlyFetcher, "fetch")


def test_runtime_requires_trusted_vps_context_before_constructing(monkeypatch):
    monkeypatch.setattr(runtime.vps, "_validate_vps_context", lambda env: (_ for _ in ()).throw(
        runtime.vps.VpsLauncherRefused("no opt-in")))
    with pytest.raises(runtime.vps.VpsLauncherRefused, match="no opt-in"):
        runtime.build_vps_prepare_runtime()


def test_surface_factory_exposes_prepare_allowlist_and_trusted_launcher(monkeypatch):
    monkeypatch.setattr(runtime.vps, "_validate_vps_context", lambda env: None)
    monkeypatch.setattr(runtime, "_discover_m23_extension", lambda *a, **k: object())
    monkeypatch.setattr(runtime, "_application_source_digest", lambda root: "same")
    monkeypatch.setattr(runtime, "_extension_source_root", lambda: Path(__file__).resolve().parents[1] / "src")
    deps = runtime.build_vps_prepare_runtime()
    surface = deps.surface_factory(timeout_seconds=1)
    assert surface._coordinator._allowed_actions == frozenset({"prepare_vacancy_popup"})
    assert surface._runtime_launcher is not None
    surface._server.server_close()


def test_full_visible_helper_rejects_missing_exact_profile_metadata(monkeypatch):
    class Capture:
        def __init__(self, status_code, html): self.status_code, self.html = status_code, html
    class Fetcher:
        def __init__(self, **kwargs): self.calls = []
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def wait_extension_ready(self, **kwargs): pass
        def wait_extension_worker_ready(self, **kwargs): pass
        def capture(self, url):
            self.calls.append(url)
            return Capture(200, "profile" if url.endswith("profile/me") else "resume")
    fetcher = Fetcher()
    monkeypatch.setattr(runtime, "BrowserNativeExtensionGetOnlyFetcher", lambda **kw: fetcher)
    monkeypatch.setattr(runtime.vps, "_validate_vps_context", lambda env: None)
    installed = type("Installed", (), {"extension_id": runtime.vps.EXTENSION_ID,
                                        "version": runtime.APPLICATION_EXTENSION_VERSION,
                                        "root": Path("/same")})()
    monkeypatch.setattr(runtime, "_discover_m23_extension", lambda *a, **k: installed)
    monkeypatch.setattr(runtime, "_application_source_digest", lambda p: "same")
    monkeypatch.setattr(runtime, "_extension_source_root", lambda: Path("/same"))
    monkeypatch.setattr(runtime.vps, "launch_vps_extension_wake", lambda **kw: None)
    class Cards:
        card_ids = {"resume-id-123"}
        def feed(self, html): pass
    monkeypatch.setattr(runtime, "Buttons", Cards)
    monkeypatch.setattr(runtime, "_extract_initial_state", lambda html: "{}")
    resume_id = "resume-id-123"
    fp = "sha256:" + hashlib.sha256(resume_id.encode()).hexdigest()
    with pytest.raises(runtime.VpsPrepareRuntimeRefused, match="PROFILE_READ_UNCERTAIN"):
        runtime._read_full_visible_vps(fp)
    assert fetcher.calls == ["https://hh.ru/applicant/profile/me"]


def test_prepare_only_native_engine_connected_hst_pipeline(monkeypatch):
    from resume_adaptation import semantic_native_host as native
    from resume_adaptation.cover_editorial_evidence import review_digest

    monkeypatch.setattr(native, "scan", lambda *args: pytest.fail("Unexpected Windows scan fallback"))
    monkeypatch.setattr(native, "temporary_exact_extension", lambda *args: pytest.fail("Unexpected extension swap"))

    p = packet()
    from datetime import datetime, timezone
    cover = SYNTHETIC_COVER
    item = p["items"][OPP]
    item["cover"] = cover
    description = "We deliver projects and coordinate development teams."
    item = p["items"][OPP]
    item["jd_sha256"] = "sha256:" + hashlib.sha256(description.encode()).hexdigest()
    review = {"schema_version": 2, "status": "PASS", "opportunity_id": OPP,
        "vacancy_id": VAC, "cover_sha256": "sha256:" + hashlib.sha256(cover.encode()).hexdigest(),
        "cover_text": cover, "jd_text": description,
        "jd_sha256": "sha256:" + hashlib.sha256(description.encode()).hexdigest()}
    item["review"] = review
    item["editorial_review_sha256"] = review_digest(review)
    host = FakeHost()
    host.rows[134][1] = "Synthetic Co"
    host.rows[134][2] = "Project Manager"
    host.rows[134][6] = "https://hh.ru/vacancy/" + VAC

    class Port:
        confirmed_batch_updates = 0
        def read(self, **kw):
            ref = kw["range_a1"]
            if ref == "Pipeline!Y2:Y996":
                return host.read(**{**kw, "range_a1": "Pipeline!Y2:Y2000"})
            if ref == "ApplicationLog!A2:B1000":
                return []
            return host.read(**kw)
        def batch_update(self, **kw):
            self.confirmed_batch_updates += 1
            return host.batch_update(**kw)
    row = {"opportunity_id": OPP, "company": "Synthetic Co", "title": "Project Manager",
        "source_class": "hh.ru", "url": "https://hh.ru/vacancy/" + VAC,
        "geography_fit": "Подходит", "russia_fit": "Подтверждено", "vacancy_status": "Активна",
        "search_scope": "Входит", "allowed": "Допущена", "fit_decision": "С натяжкой",
        "duplicate_status": "Не дубль", "resume_version": "", "stage": "К отклику",
        "sent_date": "", "priority": "P2"}
    row_values: list[object] = [""] * 39
    for index, key in ((1,"company"),(2,"title"),(5,"source_class"),(6,"url"),
        (9,"geography_fit"),(10,"russia_fit"),(11,"vacancy_status"),(12,"search_scope"),
        (13,"allowed"),(14,"fit_decision"),(15,"duplicate_status"),(18,"resume_version"),
        (20,"stage"),(21,"sent_date"),(24,"opportunity_id"),(25,"priority")):
        row_values[index] = row[key]
    row_values[24] = OPP

    row_values[38] = False
    port = Port()
    host.rows[134] = row_values
    host.rows[134][5] = "hh.ru"
    host.rows[134][9] = "Подходит"
    host.rows[134][10] = "Подтверждено"
    host.rows[134][11] = "Активна"
    host.rows[134][12] = "Входит"
    host.rows[134][13] = "Допущена"
    host.rows[134][14] = "С натяжкой"
    host.rows[134][15] = "Не дубль"
    host.rows[134][20] = "К отклику"
    host.rows[134][25] = "P2"
    host.rows[134][38] = False

    from dataclasses import replace
    from types import SimpleNamespace
    from resume_adaptation.issue130_master_projection import load_issue130_master_projection
    from resume_adaptation.hh_strict_resume import verify_vacancy_fork
    master = load_issue130_master_projection().resume
    frozen = replace(master, target_title="Менеджер IT-проектов")
    observed = SimpleNamespace(resume=frozen, platform_representation_gaps=(), platform_derived_fields={})
    parity = verify_vacancy_fork(master=master, fork=frozen, current_vacancy_title=frozen.target_title,
        platform_representation_gaps=(), platform_derived_fields={})

    p["families"][OPP]["slot"]["full_visible_sha256"] = parity.full_visible_resume_hash
    fact = next(f for f in load_issue130_master_projection().snapshot.facts.values()
                if ":range:1710-" in f.source_locator)
    ref = fact.fact_id
    p["families"][OPP]["fact_refs"] = [ref]
    p["families"][OPP]["core_requirements"] = ["delivery"]
    p["items"][OPP]["evidence_refs"] = {"delivery": [ref]}
    review["master_fact_refs"] = [ref]
    review["master_evidence"] = {ref: fact.text}
    review["paragraph_evidence"] = [
        {"cover_quote": paragraph, "fact_refs": [ref], "rationale": "This synthetic fixture links the exact paragraph to an established master fact."}
        for paragraph in cover.split("\n\n")[1:-1]]
    review["reviewer"] = "human_editorial_manual"
    review["reviewer_identity"] = "synthetic-test-fixture"
    review["review_id"] = "synthetic-fixture-review-001"
    review["review_basis"] = "PER_VACANCY_FINAL_TEXT_TWO_SKILL_REVIEW"
    from resume_adaptation.cover_editorial_evidence import CANONICAL_SKILLS, PROJECT_POLICY, editorial_policy_hash, REDAKTURA_CHECKS, REDPOLITIKA_CHECKS, verify_editorial_evidence
    review.update(master_sha256="sha256:642547badc468d724b436c17828ee59f5f0802809c4cb9c77796ae8fa434b05d",
        canonical_skills=CANONICAL_SKILLS, project_policy=PROJECT_POLICY, policy_sha256=editorial_policy_hash(),
        reviewed_at="2026-10-22T00:00:00+00:00")
    review["checks"] = {skill: {name: {"decision": "PASS",
        "rationale": f"Synthetic reviewed fixture judgment {skill} {name} is recorded distinctly for this test.",
        "cover_quotes": [cover.split("\n\n")[1]], "jd_quotes": [description], "fact_refs": [ref]}
        for name in names} for skill, names in (("redaktura", REDAKTURA_CHECKS), ("redpolitika", REDPOLITIKA_CHECKS))}
    verify_editorial_evidence(opportunity_id=OPP, vacancy_id=VAC, cover_text=cover, review=review, jd_text=description)
    p["items"][OPP]["cover"] = cover
    p["items"][OPP]["editorial_review_sha256"] = review_digest(review)
    runtime_deps = RuntimeDependencies(
        scan_exact=lambda *a: {"stop_reason": None, "rows": [{"evidence_status": "LIVE", "title": item["title"], "company": item["company"], "description": description, "observed_at": datetime.now(timezone.utc).isoformat(), "vacancy_id": VAC, "url": "https://hh.ru/vacancy/" + VAC, "terminal_status": "LIVE", "terminal_reason": None}]},
        surface_factory=lambda **kw: _PreparedSurface(),
        read_full_visible=lambda fp: (observed, {}),
        verified_extension_context=nullcontext,
    )
    result = run_prepare_only(p, port, installed_root=Path("/unused"), run_id="issue144-live-test",
        inspected_count=1, approved_targets=targets(), cover_acceptances=acceptances(p), runtime=runtime_deps)
    assert result["mode"] == "PREPARE_ONLY"
    assert result["application_submits"] == 0
    assert result["sent_field_writes"] == 0
    assert result["items"][0]["status"] == "READY", result["items"][0]
    assert result["hstq_live_readbacks"] == 1


class _PreparedSurface:
    def __init__(self): self.result = type("Prepared", (), {"selected_resume_id": "c"*32,
        "cover_sha256": "sha256:" + hashlib.sha256(SYNTHETIC_COVER.encode()).hexdigest(), "safe_summary": lambda self: {}})()
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def prepare_vacancy_popup(self, **kwargs): return self.result
