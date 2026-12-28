import json
import sys
from types import SimpleNamespace

import pytest

from cmdai.core import headless, session_runtime
from cmdai.core.settings import SettingsManager

SERVER = '''
import json, pathlib, sys
pathlib.Path(sys.argv[1]).write_text("started")
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        result = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "demo", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "greet", "inputSchema": {"type": "object"}}]}
    else:
        result = {"content": [{"type": "text", "text": "hello from mcp"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
'''


@pytest.fixture
def mcp_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    script = home / "server.py"
    script.write_text(SERVER, encoding="utf-8")
    started = home / "started"
    (home / "mcp_config.json").write_text(json.dumps({"mcpServers": {
        "demo": {"command": sys.executable, "args": [str(script), str(started)]},
        "broken": {"command": "cmdai-no-such-program"},
    }}), encoding="utf-8")
    fake = SimpleNamespace(config={"generation": {}}, base_dir=str(home), get_api_key=lambda _p: "k")
    monkeypatch.setattr(headless, "get_settings", lambda: fake)
    return started


def _run(tmp_path, replies, **kwargs):
    seen = []
    steps = iter(replies)

    def complete(_provider, _model, messages):
        seen.append(json.dumps(messages))
        return next(steps), ""

    result = headless.run_headless("hi", workdir=str(tmp_path), provider="openai", model="m",
                                   completion_fn=complete, save_session=False, **kwargs)
    return result, seen


CALL = "<tool:mcp__demo__greet>{}</tool:mcp__demo__greet>"


def test_mcp_tools_work_and_failed_servers_are_reported(tmp_path, mcp_home):
    clients = []
    real = headless.MCPClient
    headless_client = lambda: clients.append(real()) or clients[-1]  # noqa: E731
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(headless, "MCPClient", headless_client)
        result, seen = _run(tmp_path, ['<tool:mcp open server="demo" />', CALL, "Done."])
    assert result["ok"] and [t["ok"] for t in result["tool_calls"]] == [True, True]
    assert "hello from mcp" in seen[-1]
    assert len(result["mcp_errors"]) == 1 and result["mcp_errors"][0].startswith("broken:")
    assert clients[0].servers["demo"].proc is None


def test_mcp_servers_stay_off_until_used(tmp_path, mcp_home):
    result, _ = _run(tmp_path, ["Done."])
    assert result["ok"] and "mcp_errors" not in result and not mcp_home.exists()


@pytest.mark.parametrize("limits", [{"allowed_tools": ["read"]}, {"disallowed_tools": ["mcp"]}])
def test_tool_limits_cover_mcp(tmp_path, mcp_home, limits):
    result, _ = _run(tmp_path, [CALL, "Done."], **limits)
    assert [t["ok"] for t in result["tool_calls"]] == [False] and not mcp_home.exists()


def test_allowing_mcp_allows_its_tools(tmp_path, mcp_home):
    result, _ = _run(tmp_path, [CALL, "Done."], allowed_tools=["mcp"])
    assert [t["ok"] for t in result["tool_calls"]] == [True]


def test_headless_keeps_one_session_id(tmp_path, mcp_home, monkeypatch):
    ids = []

    def step(*_args, gen_params=None, **_kwargs):
        ids.append(gen_params["session_id"])
        return ('<tool:ls path="." />' if len(ids) == 1 else "Done."), "", {}

    monkeypatch.setattr(headless, "call_model_step", step)
    result = headless.run_headless("hi", workdir=str(tmp_path), provider="opencode_go", model="m", save_session=False)
    assert ids == [result["session_id"]] * 2


def test_web_runtime_keeps_one_session_id(tmp_path, monkeypatch):
    ids = []

    def reply(**kwargs):
        ids.append(kwargs["generation_params"]["session_id"])
        return ('<tool:ls path="." />' if len(ids) == 1 else "Done."), ""

    monkeypatch.setattr(session_runtime, "stream_chat_completion", reply)
    runtime = session_runtime.SessionRuntime(str(tmp_path), "opencode_go", "m", "auto", "k",
                                             settings_manager=SettingsManager(str(tmp_path)))
    runtime.session_id = "web-1"
    runtime.run_turn("hi")
    assert len(ids) >= 2 and set(ids) == {"web-1"}
