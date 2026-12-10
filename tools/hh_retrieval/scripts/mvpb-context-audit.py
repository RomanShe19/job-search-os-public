"""Inspect synthetic CLI request shape at a local no-auth sink; never run inference."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from hh_retrieval.qualification_codex import (
    PROMPT,
    child_environment,
    command,
    encode,
    response_schema,
)  # noqa: E402


def audit() -> dict:
    findings = {}

    class Sink(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            if size > 262144:
                self.send_error(413)
                return
            request = json.loads(self.rfile.read(size))
            # Never retain the body, headers, tokens, global instructions or tool definitions.
            context = json.dumps(request.get("input", []), ensure_ascii=False)
            texts = [
                c.get("text", "") for m in request.get("input", []) for c in m.get("content", [])
            ]
            findings.update(
                {
                    "request_bytes": size,
                    "context_bytes": len(context.encode()),
                    "instructions_bytes": len((request.get("instructions") or "").encode()),
                    "compact_prompt_present": any(
                        PROMPT.strip() == text.replace("\r\n", "\n").strip() for text in texts
                    ),
                    "message_shapes": [
                        {"role": m.get("role"), "bytes": len(json.dumps(m).encode())}
                        for m in request.get("input", [])
                    ],
                    "global_router_present": "Global Codex Entry Point" in context,
                    "skill_catalog_present": "Available skills" in context,
                    "tool_names": [t.get("name", t.get("type")) for t in request.get("tools", [])],
                    "inference_calls": 0,
                }
            )
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"LOCAL_CONTEXT_AUDIT_COMPLETE"}}')

    server = HTTPServer(("127.0.0.1", 0), Sink)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix="hh-context-audit-") as temp:
            directory = Path(temp)
            (directory / "instructions.txt").write_text(PROMPT, encoding="utf-8")
            (directory / "schema.json").write_bytes(encode(response_schema()))
            args = command(shutil.which("codex"), directory)
            args[-1:-1] = [
                "-c",
                'model_provider="local_context_audit"',
                "-c",
                'model_providers.local_context_audit={name="Local context audit",base_url="http://127.0.0.1:'
                + str(server.server_port)
                + '/v1",wire_api="responses",requires_openai_auth=false,request_max_retries=0,stream_max_retries=0}',
                "--disable",
                "enable_request_compression",
            ]
            try:
                subprocess.run(
                    args,
                    input=b'{"synthetic_context_probe":true}',
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=15,
                    env=child_environment(directory, authenticate=False),
                )
            except subprocess.TimeoutExpired:
                pass
    finally:
        server.shutdown()
        server.server_close()
    if not findings:
        raise RuntimeError("CONTEXT_AUDIT_UNAVAILABLE")
    if (
        not findings["compact_prompt_present"]
        or findings["global_router_present"]
        or findings["skill_catalog_present"]
        or findings["tool_names"]
    ):
        raise RuntimeError("CONTEXT_AUDIT_FAILED")
    return findings


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
