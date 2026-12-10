from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from hh_retrieval import qualification_codex as codex
from hh_retrieval.qualification_inputs import load_policy_context
from hh_retrieval.qualification_semantic import SemanticAdapterError, strict_json

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "mvpb_evals", ROOT / "tools/hh_retrieval/scripts/mvpb-semantic-evals.py"
)
evals = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evals)


def test_fixture_preserves_duties_and_never_sends_history() -> None:
    request = evals.fixture_request()
    assert "courier" in request["candidates"][1]["card_excerpt"].lower()
    assert "SAFe" in request["candidates"][5]["card_excerpt"]
    assert request["candidates"][-1]["vacancy_id"] == "202"
    assert "duplicate" not in json.dumps(request)
    assert "pipeline" not in json.dumps(request).lower()
    assert "101" not in json.dumps(request)
    codex.validate_request(request)


def test_policy_is_verbatim_functional_scope_without_biography() -> None:
    scope = load_policy_context(ROOT).text
    original = (ROOT / "PROJECT_CONTEXT.md").read_text(encoding="utf-8")
    assert len(scope.encode()) <= 8192
    assert "### 4.3" in scope and "### 4.4" in scope
    assert "## 5." not in scope and "Профессиональный контекст" not in scope
    assert "**Project:**" not in scope
    assert all(line in original for line in scope.splitlines() if line.strip())


@pytest.mark.parametrize(
    "mutation", ["extra", "duplicate", "empty", "over20", "profile", "policy", "field", "digest"]
)
def test_request_rejects_unsafe_or_unbounded_input(mutation: str) -> None:
    request = evals.fixture_request()
    if mutation == "extra":
        request["history"] = []
    if mutation == "duplicate":
        request["candidates"].append(request["candidates"][0])
    if mutation == "empty":
        request["candidates"] = []
    if mutation == "over20":
        request["candidates"] *= 3
    if mutation in {"profile", "policy"}:
        request[mutation]["text"] = "x" * 9000
    if mutation == "field":
        request["candidates"][0]["full_jd"] = "forbidden"
    if mutation == "digest":
        request["profile"]["digest"] = "sha256:" + "0" * 64
    with pytest.raises(SemanticAdapterError):
        codex.validate_request(request)


@pytest.mark.parametrize("raw", ['{"x":1,"x":2}', '{"x":NaN}', "```json\n{}\n```"])
def test_strict_json_rejects_duplicate_nonfinite_and_markdown(raw: str) -> None:
    with pytest.raises((SemanticAdapterError, ValueError)):
        strict_json(raw)


def runtime_events(request: dict) -> list[dict]:
    decisions = [
        {
            "vacancy_id": c["vacancy_id"],
            "decision": "HOLD_VERIFY",
            "reason_code": "CARD_AMBIGUOUS",
            "reason": "Card requires verification.",
            "evidence_fields": ["title"],
        }
        for c in request["candidates"]
    ]
    return [
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": json.dumps({"decisions": decisions})},
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 1000, "output_tokens": 300, "cached_input_tokens": 0},
        },
    ]


def mock_runtime(monkeypatch, events: list[dict]) -> None:
    monkeypatch.setattr(codex, "child_environment", lambda _: {})
    monkeypatch.setattr(codex.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(
        codex.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess([], 0, codex.VERSION.encode()),
    )
    monkeypatch.setattr(codex, "run_events", lambda *a: events)


def test_runtime_usage_is_reported_without_saving_profile(monkeypatch) -> None:
    request = evals.fixture_request()
    mock_runtime(monkeypatch, runtime_events(request))
    response, metadata = codex.evaluate(request)
    assert metadata["input_tokens"] == 1000 and metadata["output_tokens"] == 300
    assert metadata["cost_usd"] == "UNKNOWN"
    assert request["profile"]["text"] not in json.dumps([response, metadata])


def test_missing_usage_remains_unknown(monkeypatch) -> None:
    request = evals.fixture_request()
    events = runtime_events(request)
    events[-1]["usage"] = {}
    mock_runtime(monkeypatch, events)
    _, metadata = codex.evaluate(request)
    assert metadata["input_tokens"] == metadata["output_tokens"] == "UNKNOWN"


@pytest.mark.parametrize(
    "mutation", ["missing", "duplicate", "extra", "reason", "absent", "tokens", "code"]
)
def test_model_failures_never_become_partial_success(monkeypatch, mutation: str) -> None:
    request = evals.fixture_request()
    events = runtime_events(request)
    message = json.loads(events[0]["item"]["text"])
    rows = message["decisions"]
    if mutation == "missing":
        rows.pop()
    if mutation == "duplicate":
        rows.append(copy.deepcopy(rows[0]))
    if mutation == "extra":
        rows[0]["extra"] = True
    if mutation == "reason":
        rows[0]["reason"] = "x" * 161
    if mutation == "absent":
        rows[0]["evidence_fields"] = ["salary"]
    if mutation == "tokens":
        events[-1]["usage"]["input_tokens"] = codex.MAX_INPUT_TOKENS + 1
    if mutation == "code":
        rows[0]["reason_code"] = "CARD_SCOPE_MATCH"
    events[0]["item"]["text"] = json.dumps(message)
    mock_runtime(monkeypatch, events)
    with pytest.raises(SemanticAdapterError):
        codex.evaluate(request)


def test_runtime_command_has_narrow_config_and_no_request_or_secret(tmp_path: Path) -> None:
    args = codex.command("codex", tmp_path)
    assert "--ignore-user-config" in args and "--ephemeral" in args
    assert 'web_search="disabled"' in args and "project_doc_max_bytes=0" in args
    assert "read-only" in args and "agents.enabled=false" in args
    assert "shell_tool" in args and "apps" in args and "plugins" in args
    assert args[-1] == "-"
    assert "Synthetic candidate" not in str(args)
    assert "skills.include_instructions=false" in args
    assert "skills.bundled.enabled=false" in args


def test_child_auth_link_cleanup_preserves_original(monkeypatch, tmp_path: Path) -> None:
    original = tmp_path / "user-codex"
    original.mkdir()
    auth = original / "auth.json"
    auth.write_text("synthetic fixture, not credentials")
    monkeypatch.setenv("CODEX_HOME", str(original))
    monkeypatch.setenv("CODEX_SESSION_ID", "parent-session")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    env = codex.child_environment(runtime)
    link = Path(env["CODEX_HOME"]) / "auth.json"
    assert link.samefile(auth)
    assert "CODEX_SESSION_ID" not in env
    link.unlink()
    assert auth.read_text() == "synthetic fixture, not credentials"


def test_missing_file_auth_fails_closed(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "absent"))
    with pytest.raises(SemanticAdapterError, match="FILE_AUTH_REQUIRED"):
        codex.child_environment(tmp_path)


@pytest.mark.parametrize(
    "item_type", ["command_execution", "mcp_tool_call", "web_search", "file_change"]
)
def test_runtime_rejects_tool_events_immediately(tmp_path: Path, item_type: str) -> None:
    code = (
        "import json; print(json.dumps({'type':'item.started','item':{'type':"
        + repr(item_type)
        + "}}),flush=True)"
    )
    with pytest.raises(SemanticAdapterError, match="TOOL_OR_EXTRA_ITEM"):
        codex.run_events([sys.executable, "-c", code], b"", tmp_path)


def test_runtime_timeout_is_bounded(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(codex, "TIMEOUT_SECONDS", 0.1)
    with pytest.raises(SemanticAdapterError, match="TIMEOUT"):
        codex.run_events(
            [sys.executable, "-c", "import time; time.sleep(5)"], b"x" * 32768, tmp_path
        )
