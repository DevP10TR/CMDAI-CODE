import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from cmdai.core import custom_extensions as ce


def test_user_prompt_and_pre_compact_and_permission_hooks(tmp_path):
    hooks_dir = tmp_path / ".cmdaicode"
    hooks_dir.mkdir(parents=True)
    hooks_cfg = {
        "UserPromptSubmit": [
            {"matcher": "*", "command": 'python -c "import sys; print(\'extra context\')"'}
        ],
        "PreCompact": [
            {"matcher": "*", "command": 'python -c "print(\'keep invariants\')"'}
        ],
        "PermissionRequest": [
            {"matcher": "edit", "command": 'python -c "import sys; sys.stderr.write(\'denied by policy\'); sys.exit(2)"'}
        ],
    }
    (hooks_dir / "hooks.json").write_text(json.dumps(hooks_cfg), encoding="utf-8")

    up = ce.run_user_prompt_hooks(str(tmp_path), "hello")
    assert up["blocked"] is False
    assert "extra context" in up["context"]

    pc = ce.run_pre_compact_hooks(str(tmp_path), message_count=10)
    assert "keep invariants" in pc

    perm = ce.run_permission_hooks(str(tmp_path), "edit", {"path": "a.py"})
    assert perm["blocked"] is True
    assert "denied by policy" in perm["reason"]


def test_http_hook_block_and_allow(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"decision": "block", "reason": "blocked via http"}).encode("utf-8"))

        def log_message(self, format, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        hooks_dir = tmp_path / ".cmdaicode"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "hooks.json").write_text(
            json.dumps({
                "UserPromptSubmit": [
                    {"type": "http", "url": f"http://127.0.0.1:{port}/hook"}
                ]
            }),
            encoding="utf-8",
        )
        res = ce.run_user_prompt_hooks(str(tmp_path), "test prompt")
        assert res["blocked"] is True
        assert "blocked via http" in res["reason"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_prompt_hook_judge():
    res = ce._run_prompt_hook(
        {"type": "prompt", "prompt": "Reject secrets"},
        {"prompt": "my api key is 123"},
        prompt_eval_fn=lambda _: '{"ok": false, "reason": "Secret detected"}',
    )
    assert res["returncode"] == 2
    assert "Secret detected" in res["stderr"]
