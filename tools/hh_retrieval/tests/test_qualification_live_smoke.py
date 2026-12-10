from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace


def test_live_smoke_refuses_empty_batch_before_qualification(monkeypatch, tmp_path, capsys):
    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location(
        "live_smoke", root / "tools/hh_retrieval/scripts/mvpb-live-smoke.py"
    )
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    repo = tmp_path / "repo"
    evidence = repo / "research/evals/hh-mvpb"
    evidence.mkdir(parents=True)
    (evidence / "eval_status.json").write_text(json.dumps({"live_model_status": "PASS"}))
    monkeypatch.setattr(smoke, "ROOT", repo)
    monkeypatch.setattr(smoke, "validate_status", lambda _: None)
    monkeypatch.setattr(
        smoke, "load_latest_candidate_batch", lambda _: SimpleNamespace(candidates=())
    )

    def never_qualify(**kwargs):
        raise AssertionError("Empty runtime must never invoke semantic qualification")

    monkeypatch.setattr(smoke, "qualify", never_qualify)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "smoke",
            "--operator-root",
            str(tmp_path / "operator"),
            "--qualification-root",
            str(tmp_path / "qualification"),
            "--config",
            str(tmp_path / "config.json"),
        ],
    )
    assert smoke.main() == 3
    assert "BLOCKED_NO_NONEMPTY_CANDIDATE_BATCH" in capsys.readouterr().out
