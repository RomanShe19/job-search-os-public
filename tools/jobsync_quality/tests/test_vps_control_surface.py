from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_phase6_agent_read_interface import _projection

from jobsync_quality import vps_control_surface as surface


@pytest.mark.parametrize("command", ["status", "portals", "sweep-plan"])
def test_parser(command):
    assert surface.build_arg_parser().parse_args([command, "--json"]).command == command


def test_status_json_degrades_without_evidence(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(surface, "hh_status", lambda: {"state": "DEGRADED"})
    assert surface.main(["status", "--json", "--repo-root", str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "DEGRADED"
    assert result["corporate"]["state"] == "DEGRADED"
    assert result["auto_apply"] is False
    assert list(tmp_path.iterdir()) == []


def test_portals_json(tmp_path, capsys):
    assert surface.main(["portals", "--json", "--repo-root", str(tmp_path)]) == 0
    rows = json.loads(capsys.readouterr().out)["portals"]
    assert [r["portal_id"] for r in rows] == [
        "avito",
        "sber",
        "yandex",
        "kontur",
        "vk",
        "yadro",
        "habr",
        "tbank",
    ]
    for row in rows:
        assert row["execution_ready"] is False
        assert row["status"] == "UNKNOWN"
        module = row["existing_pilot_module"]
        if module != "PLANNED_ADAPTER":
            assert importlib.util.find_spec(module) is not None
    assert rows[-1]["readiness"] == "READ_ONLY_ADAPTER_READY"
    assert rows[-1]["corporate_source_id"] is None


def test_corporate_validated_views(monkeypatch, tmp_path):
    monkeypatch.setattr(surface.health, "build_read_model", lambda *args: _projection())
    result = surface.corporate_status(tmp_path, tmp_path, tmp_path)
    assert result["state"] == "VALIDATED_LOCAL_PROJECTION"
    assert result["lines"]
    assert surface.portal_rows(result)[0]["status"] == "TRUSTED_FOR_COVERAGE"


def test_invalid_projection_does_not_confer_trust(monkeypatch, tmp_path):
    projection = _projection()
    projection["read_only"] = False
    monkeypatch.setattr(surface.health, "build_read_model", lambda *args: projection)
    result = surface.corporate_status(tmp_path, tmp_path, tmp_path)
    assert result["state"] == "DEGRADED"
    assert all(r["status"] == "UNKNOWN" for r in surface.portal_rows(result))


def test_bounded_deterministic_plan(capsys):
    assert surface.sweep_plan(["vk", "avito", "vk"]) == surface.sweep_plan(["avito", "vk"])
    assert len(surface.sweep_plan()["steps"]) == 6
    assert surface.main(["sweep-plan", "--portals", "avito", "vk", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["network_calls"] == result["external_writes"] == 0
    assert result["auto_apply"] is False
    assert all(s["max_catalog_pages"] == 1 for s in result["steps"])
    assert result["steps"][1]["decision"] == "READ_ONLY_ADAPTER_READY"


@pytest.mark.parametrize("selection", [[], ["unknown"], ["avito", "unknown"]])
def test_unknown_selection_fails_closed(selection):
    with pytest.raises(ValueError):
        surface.sweep_plan(selection)


def test_cli_rejects_unknown(capsys):
    assert surface.main(["sweep-plan", "--portals", "unknown", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["state"] == "FAILED_SAFE"


def test_mode_drift_fails_closed(monkeypatch):
    monkeypatch.setitem(
        surface.TIER1_VPS_PORTALS,
        "vk",
        {**surface.TIER1_VPS_PORTALS["vk"], "automation_mode": "WRITE"},
    )
    with pytest.raises(ValueError, match="READ_ONLY_MONITOR_REQUIRED"):
        surface.sweep_plan()


def test_hh_local_status_reuse(monkeypatch):
    pytest.importorskip("hh_retrieval")
    from hh_retrieval import vps_operator_cli

    monkeypatch.setattr(
        vps_operator_cli,
        "status_report",
        lambda: {"state_root": "/synthetic", "invalidation_store_status": "MISSING"},
    )
    result = surface.hh_status()
    assert result["runtime"]["invalidation_store_status"] == "MISSING"
    assert result["live_readiness"] == "NOT_PROBED"


def test_module_without_windows_environment(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "LOCALAPPDATA"}
    env["PYTHONPATH"] = str(Path(surface.__file__).resolve().parents[1])
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "jobsync_quality.vps_control_surface",
            "status",
            "--json",
            "--repo-root",
            str(tmp_path),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["read_only"] is True
    assert list(tmp_path.iterdir()) == []


def test_hh_unavailable_degrades(monkeypatch):
    monkeypatch.setitem(sys.modules, "hh_retrieval.vps_operator_cli", None)
    assert surface.hh_status()["state"] == "DEGRADED"


def test_plan_and_status_never_connect_or_create_state(monkeypatch, tmp_path):
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("network access is forbidden")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setitem(sys.modules, "hh_retrieval.vps_operator_cli", None)
    assert surface.main(["status", "--json", "--repo-root", str(tmp_path)]) == 0
    assert surface.main(["sweep-plan", "--json"]) == 0
    assert list(tmp_path.iterdir()) == []
