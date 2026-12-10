from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from resume_adaptation import issue130_opp0119_live as live
from resume_adaptation.hh_strict_resume import (
    HHVisibleProjection,
    VisibleLanguage,
    full_visible_resume_hash,
)
from resume_adaptation.issue130_master_projection import load_issue130_master_projection


def test_existing_fork_is_reused_without_copy(tmp_path, monkeypatch):
    fp = "sha256:" + "a" * 64
    state = {"fork_fingerprint": fp, "created_at": "2026-10-07T00:00:00Z"}
    monkeypatch.setattr(live, "issue130_state_dir", lambda: tmp_path)
    monkeypatch.setattr(live, "resolve_resume_id_by_fingerprint", lambda value: "synthetic-fork")
    (tmp_path / live.FORK_STATE_FILE).write_text(json.dumps(state))
    surface = SimpleNamespace(
        commit_issue130_opp0119_fork_copy=lambda: pytest.fail("duplicate copy")
    )
    observed, mode = live._create_or_reuse_fork(surface)
    assert observed == state
    assert mode == "REUSED_EXISTING_FORK"


@pytest.mark.parametrize("delta", [[], ["sha256:" + "a" * 64, "sha256:" + "b" * 64]])
def test_pending_copy_with_zero_or_multiple_new_resumes_blocks_retry(tmp_path, monkeypatch, delta):
    baseline = {live.CANONICAL_FINGERPRINT}
    monkeypatch.setattr(live, "issue130_state_dir", lambda: tmp_path)
    monkeypatch.setattr(live, "profile_resume_fingerprints", lambda: baseline | set(delta))
    pending = tmp_path / live.FORK_PENDING_FILE
    pending.write_text(
        json.dumps(
            {"baseline_fingerprints": sorted(baseline), "created_at": "2026-10-07T00:00:00Z"}
        )
    )
    surface = SimpleNamespace(commit_issue130_opp0119_fork_copy=lambda: pytest.fail("blind retry"))
    with pytest.raises(live.Issue130Opp0119LiveError, match="AMBIGUOUS_NO_RETRY"):
        live._create_or_reuse_fork(surface)
    assert pending.exists()


def test_one_pending_copy_is_recovered_and_then_reused(tmp_path, monkeypatch):
    baseline = {live.CANONICAL_FINGERPRINT}
    fp = "sha256:" + "a" * 64
    monkeypatch.setattr(live, "issue130_state_dir", lambda: tmp_path)
    monkeypatch.setattr(live, "profile_resume_fingerprints", lambda: baseline | {fp})
    monkeypatch.setattr(live, "resolve_resume_id_by_fingerprint", lambda value: "synthetic-fork")
    pending = tmp_path / live.FORK_PENDING_FILE
    pending.write_text(
        json.dumps(
            {"baseline_fingerprints": sorted(baseline), "created_at": "2026-10-07T00:00:00Z"}
        )
    )
    surface = SimpleNamespace(commit_issue130_opp0119_fork_copy=lambda: pytest.fail("blind retry"))
    state, mode = live._create_or_reuse_fork(surface)
    assert state["fork_fingerprint"] == fp
    assert mode == "RECOVERED_EXISTING_FORK"
    assert not pending.exists()
    assert live._create_or_reuse_fork(surface)[1] == "REUSED_EXISTING_FORK"


@pytest.mark.parametrize("late_applied", [False, True])
def test_live_reuse_separates_native_get_from_active_application_runtime(
    tmp_path, monkeypatch, late_applied
):
    master = load_issue130_master_projection().resume
    raw_id = "synthetic-fork-123"
    fp = "sha256:" + hashlib.sha256(raw_id.encode()).hexdigest()
    fork = replace(
        master,
        target_title=live.EXACT_VACANCY_TITLE,
        languages=(master.languages[0], VisibleLanguage(("Английский", "B1 — Средний"))),
    )
    surfaces = []
    inspect_count = 0

    class Surface:
        def __init__(self, **kwargs):
            self.runtime_active = False
            surfaces.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.runtime_active = False

        def inspect_form(self, **kwargs):
            nonlocal inspect_count
            inspect_count += 1
            self.runtime_active = True
            return SimpleNamespace(
                vacancy_title=live.EXACT_VACANCY_TITLE,
                response_letter_required=True,
                already_applied=late_applied if inspect_count > 1 else False,
                response_allowed=True,
                response_impossible=False,
                cover_control_count=1,
                server_resume_ids=(raw_id,),
            )

        def write_issue130_opp0119_title(self, **kwargs):
            pytest.fail("already exact title rewritten")

    def no_active_runtime():
        assert not any(item.runtime_active for item in surfaces)

    def resolve(value):
        no_active_runtime()
        return raw_id

    def read(value):
        no_active_runtime()
        return HHVisibleProjection(fork, (), {}), {"synthetic": True}

    def reuse(surface):
        no_active_runtime()
        return {
            "fork_fingerprint": fp,
            "created_at": "2026-10-07T00:00:00Z",
        }, "REUSED_EXISTING_FORK"

    monkeypatch.setattr(live, "BrowserNativeApplicationSurface", Surface)
    monkeypatch.setattr(live, "issue130_state_dir", lambda: tmp_path)
    monkeypatch.setattr(
        live,
        "_verified_canonical",
        lambda: (
            full_visible_resume_hash(master),
            {"counts": {"experience": 5, "skills": 28, "courses": 4, "languages": 2}},
        ),
    )
    monkeypatch.setattr(live, "resolve_resume_id_by_fingerprint", resolve)
    monkeypatch.setattr(live, "_read_full_visible", read)
    monkeypatch.setattr(live, "_create_or_reuse_fork", reuse)
    if late_applied:
        with pytest.raises(live.Issue130Opp0119LiveError, match="FINAL_APPLICATION_STATE_DRIFT"):
            live.run_issue130_opp0119_live()
        return
    report = live.run_issue130_opp0119_live()
    assert report["state"] == "PASS_ISSUE130_CANONICAL_AND_OPP0119_FORK_VERIFIED"
    assert report["pre_send"]["blocker"] == "ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE"
    assert (
        report["application_submissions"]
        == report["pipeline_writes"]
        == report["applicationlog_writes"]
        == 0
    )
    assert report["fork"]["title_write"]["state"] == "ALREADY_EXACT_NO_WRITE"


def test_draft_get_query_boundary_is_exact():
    from resume_adaptation.editor_get_only_transport import (
        classify_editor_get_only_target,
    )

    from hh_retrieval.phase15_browser_spike import BrowserSpikeInputError

    good = "https://hh.ru/profile/resume?resume=synthetic-resume-123"
    assert classify_editor_get_only_target(good) == ("RESUME_DRAFT", "synthetic-resume-123")
    for bad in (
        good + "&resume=other-resume",
        good + "&action=save",
        good + "#write",
        good.replace("hh.ru", "evil.invalid"),
        good.replace("https:", "http:"),
    ):
        with pytest.raises(BrowserSpikeInputError):
            classify_editor_get_only_target(bad)
