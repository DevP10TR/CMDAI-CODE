"""Token use of tool calls: capped results, cleared history, prompt without duplicates."""

import asyncio
import copy
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import pytest

from cmdai.agent import runner as runner_mod
from cmdai.agent.runner import AgentRunner, get_agent_system_prompt
from cmdai.agent.tool_specs import get_native_tool_schemas
from cmdai.agent.tools import AgentContext
from cmdai.core import history_trim, providers, settings as settings_mod, tool_output
from cmdai.core.history_trim import trim_for_request, trim_history
from cmdai.core.resource_limits import build_summarization_payload
from cmdai.core.session_runtime import SessionRuntime


@pytest.fixture
def config(tmp_path, monkeypatch):
    """A private SettingsManager: tests must never write the user's config."""
    monkeypatch.setattr(settings_mod.SettingsManager, "_write_shared_providers", lambda *a, **k: None)
    mgr = settings_mod.SettingsManager(str(tmp_path / "cfg"))
    os.makedirs(mgr.base_dir, exist_ok=True)
    monkeypatch.setattr(settings_mod, "_instance", mgr)
    return mgr


@pytest.fixture
def project(tmp_path):
    wd = tmp_path / "proj"
    wd.mkdir()
    (wd / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    return wd


def _runner(wd):
    return AgentRunner(AgentContext(workdir=str(wd)))


# ---------------------------------------------------------------- tool results

def test_small_result_is_unchanged(config, project):
    r = _runner(project)
    out = r.format_tool_result_for_llm("read", r.execute_tool("read", {"path": "a.py"}))
    assert "return 1" in out and "PARTIAL" not in out


def test_large_output_goes_to_a_file_the_agent_can_read(config, project):
    r = _runner(project)
    full = "\n".join(f"row {i}" for i in range(20000))
    out = r.format_tool_result_for_llm("command", {"success": True, "returncode": 0, "stdout": full})
    assert len(out) < 3000
    assert "row 0\n" in out and "row 19999" in out
    path = history_trim._SAVED_RE.search(out).group(1)
    found = r.execute_tool("search", {"query": "row 12345", "path": path})
    assert found["results"][0]["content"].strip() == "row 12345"
    with open(os.path.join(os.path.dirname(path), ".gitignore"), encoding="utf-8") as f:
        assert f.read().strip() == "*"


def test_old_saved_outputs_are_removed_but_nothing_else(project):
    path = tool_output.save_tool_output("x", "command", str(project))
    folder = os.path.dirname(path)
    other = os.path.join(folder, "notes.txt")
    open(other, "w").close()
    old = time.time() - 8 * 24 * 3600
    os.utime(path, (old, old))
    os.utime(other, (old, old))
    tool_output._CLEANED_DIRS.clear()
    fresh = tool_output.save_tool_output("y", "command", str(project))
    assert not os.path.exists(path)
    assert os.path.exists(other) and os.path.exists(fresh)


def test_large_file_is_read_page_by_page_without_gaps(config, project):
    lines = [f"line {i} " + "x" * 60 for i in range(1, 2001)]
    (project / "big.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    r = _runner(project)
    seen, args = [], {"path": "big.txt"}
    for _ in range(20):
        out = r.format_tool_result_for_llm("read", r.execute_tool("read", args))
        assert len(out) < tool_output.MAX_RESULT_CHARS + 1000
        seen += [ln for ln in out.split("```")[1].split("\n") if ln.startswith("line ")]
        if "PARTIAL" not in out:
            if len(seen) == 2000:
                break
            args = {"path": "big.txt", "lines": f"{len(seen) + 1}-2000"}
            continue
        args = {"path": "big.txt", "lines": out.split('lines="')[1].split('"')[0].split("-")[0] + "-2000"}
    assert seen == lines


def test_failed_command_reports_its_output(config, project):
    r = _runner(project)
    res = r.execute_tool("command", {"cmd": "echo the real reason && exit 3"}, ask=False)
    out = r.format_tool_result_for_llm("command", res)
    assert "code 3" in out and "the real reason" in out
    long = r.format_tool_result_for_llm(
        "command", {"success": False, "returncode": 1, "stdout": "HEAD" + "x" * 90000 + "TAIL"}
    )
    assert len(long) < 11000 and "HEAD" in long and "TAIL" in long


# --------------------------------------------------------------------- history

def _history(steps, size=9000, native=True, tool="read"):
    msgs = [{"role": "user", "content": "task"}]
    for i in range(steps):
        body = f"File: f{i}.py\n" + "z" * size
        if native:
            msgs.append({"role": "assistant", "content": "", "tool_calls": [{
                "id": f"c{i}", "type": "function",
                "function": {"name": tool, "arguments": json.dumps({"path": f"f{i}.py"})}}]})
            msgs.append({"role": "tool", "tool_call_id": f"c{i}", "name": tool, "content": body})
        else:
            msgs.append({"role": "assistant", "content": f'<tool:{tool} path="f{i}.py" />'})
            msgs.append({"role": "user", "content": f'<tool_response name="{tool}">\n{body}\n</tool_response>\nhint'})
    return msgs


@pytest.mark.parametrize("native", [True, False])
def test_old_results_are_cleared_and_recent_ones_kept(native):
    msgs = _history(30, native=native)
    before = copy.deepcopy(msgs)
    out, upto = trim_history(msgs)
    assert msgs == before, "the saved history must not change"
    assert upto > 0 and len(out) == len(msgs)
    assert "f0.py" in out[2]["content"] and len(out[2]["content"]) < 300
    assert out[-6:] == msgs[-6:]
    assert sum(len(m["content"]) for m in out) < 0.6 * sum(len(m["content"]) for m in msgs)


def test_prefix_changes_rarely_so_the_provider_cache_works():
    msgs = _history(60)
    previous, changes = None, 0
    for n in range(1, len(msgs) + 1, 2):
        out, _ = trim_history(msgs[:n])
        if previous is not None and out[: len(previous)] != previous:
            changes += 1
        previous = out
    assert 1 <= changes <= 9


def test_results_the_model_has_not_seen_are_never_cleared():
    calls = [{"id": f"c{i}", "type": "function", "function": {"name": "read", "arguments": "{}"}} for i in range(12)]
    msgs = [{"role": "user", "content": "t"}, {"role": "assistant", "content": "", "tool_calls": calls}]
    msgs += [{"role": "tool", "tool_call_id": f"c{i}", "name": "read", "content": "q" * 30000} for i in range(12)]
    assert trim_history(msgs) == (msgs, 0)


def test_old_write_arguments_stay_valid_json_and_kept_tools_survive():
    msgs = _history(25, size=100)
    big = {"path": "x.py", "content": "c" * 90000}
    msgs[1]["tool_calls"][0]["function"] = {"name": "write", "arguments": json.dumps(big)}
    msgs[4].update(name="mcp", content="schema " * 2000)
    msgs += _history(30)[1:]
    out, upto = trim_history(msgs)
    args = json.loads(out[1]["tool_calls"][0]["function"]["arguments"])
    assert upto > 4 and args["path"] == "x.py" and history_trim.is_cleared_text(args["content"])
    assert out[4] == msgs[4]


def test_clearing_note_is_never_written_to_a_file(config, project):
    r = _runner(project)
    note = history_trim._note(9000)
    for name, args in (
        ("write", {"path": "a.py", "content": note}),
        ("edit", {"path": "a.py", "old": "return 1", "new": note}),
        ("multi_edit", {"path": "a.py", "edits": json.dumps([{"old": "return 1", "new": note}])}),
    ):
        assert r.execute_tool(name, args, ask=False)["success"] is False
    assert "return 1" in (project / "a.py").read_text(encoding="utf-8")
    assert r.execute_tool("write", {"path": "b.py", "content": f"# about {note}\n"}, ask=False)["success"]


def test_clearing_can_be_switched_off_and_is_left_to_the_anthropic_api():
    msgs = _history(30)
    assert trim_for_request(msgs, "openai", {"session": {"trim_history": False}}) == (msgs, 0)
    assert trim_for_request(msgs, "anthropic", {}) == (msgs, 0)
    assert trim_for_request(msgs, "openai", {})[1] > 0


# ---------------------------------------------------------------------- prompt

def test_native_prompt_does_not_repeat_the_tool_list(config, project):
    native = get_agent_system_prompt(str(project), "auto", native_tools=True)
    text = get_agent_system_prompt(str(project), "auto")
    assert "<tool:write" not in native and "<tool:mcp" in native
    assert text.count("<tool:write") == 1
    assert "BATCH INDEPENDENT CALLS" in native and "BATCH INDEPENDENT CALLS" in text


def test_prompt_is_stable_within_a_session(config, project):
    first = get_agent_system_prompt(str(project), "auto", session_key="s1")
    (project / "new_module.py").write_text("def brand_new():\n    pass\n", encoding="utf-8")
    assert get_agent_system_prompt(str(project), "auto", session_key="s1") == first
    runner_mod.refresh_session_repo_map("s1")
    assert "brand_new" in get_agent_system_prompt(str(project), "auto", session_key="s1")


def test_disabled_tools_are_not_offered(config, project):
    config.config["disabled_tools"] = ["fetch", "edit"]
    names = {s["function"]["name"] for s in get_native_tool_schemas()}
    assert not names & {"web", "edit", "multi_edit"} and "read" in names
    text = get_agent_system_prompt(str(project), "auto")
    assert "<tool:web" not in text and "<tool:edit" not in text and "<tool:read" in text


# ------------------------------------------------------------------- providers

def _native_reply(name, args, cid="call_1"):
    return {"role": "assistant", "tool_calls": [{"index": 0, "id": cid, "type": "function", "function": {
        "name": name, "arguments": json.dumps(args)}}]}


class _FakeAPI:
    """OpenAI/Anthropic-shaped server that records the requests it gets."""

    def __init__(self, replies, reject=None):
        self.requests, self.headers = [], []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                api.requests.append(body)
                api.headers.append(dict(self.headers))
                if reject and reject in body:
                    data = json.dumps({"error": {"message": f"{reject}: tool field not supported"}}).encode()
                    self.send_response(400)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if self.path.endswith("/messages"):
                    events = [
                        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "done"}},
                        {"type": "message_stop"},
                    ]
                else:
                    delta = replies.pop(0) if replies else {"content": "done"}
                    events = [{"choices": [{"delta": delta, "finish_reason": "stop"}]}]
                for ev in events:
                    self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"


@pytest.fixture
def fake_api(monkeypatch):
    started = []

    def start(replies=(), reject=None):
        api = _FakeAPI(list(replies), reject)
        started.append(api)
        monkeypatch.setattr(providers, "resolve_provider_base_url", lambda *a, **k: api.url)
        return api

    yield start
    for api in started:
        api.server.shutdown()
        api.server.server_close()


def test_tools_are_described_as_text_when_the_provider_rejects_them(config, fake_api):
    api = fake_api(reject="tools")
    providers.stream_chat_completion(
        "openai", "m", [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}],
        api_key="k", tools=get_native_tool_schemas(),
    )
    first, second = api.requests[0], api.requests[-1]
    assert "tools" in first and "<tool:read" not in first["messages"][0]["content"]
    assert "tools" not in second and "<tool:read" in second["messages"][0]["content"]


def test_anthropic_clears_results_in_the_api_and_caches_the_conversation(config, fake_api):
    api = fake_api()
    msgs = [{"role": "system", "content": "SYS"}] + _history(2)
    providers.stream_chat_completion("anthropic", "claude-x", msgs, api_key="k", tools=get_native_tool_schemas())
    req = api.requests[0]
    assert req["context_management"]["edits"][0]["type"] == "clear_tool_uses_20250919"
    assert any(k.lower() == "anthropic-beta" for k in api.headers[0])
    assert req["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}


def test_anthropic_request_is_repeated_without_the_beta(config, fake_api):
    api = fake_api(reject="context_management")
    out = providers.stream_chat_completion(
        "anthropic", "claude-x", [{"role": "user", "content": "hi"}], api_key="k", tools=get_native_tool_schemas()
    )
    assert out[0] == "done" and len(api.requests) == 2
    assert "context_management" not in api.requests[1] and "tools" in api.requests[1]
    assert not any(k.lower() == "anthropic-beta" for k in api.headers[1])


def test_web_runtime_sends_capped_results_and_the_custom_prompt(config, project, fake_api):
    (project / "big.txt").write_text("word " * 60000, encoding="utf-8")
    config.config["system_prompts"] = [{"name": "Mine", "text": "MY OWN INTRO"}]
    config.config["active_system_prompt"] = "Mine"
    api = fake_api([_native_reply("read", {"path": "big.txt"}), {"content": "finished"}])
    rt = SessionRuntime(str(project), "openai", "m", "auto", "k", settings_manager=config)
    assert rt.run_turn("read it").strip() == "finished"
    system = [r["messages"][0]["content"] for r in api.requests]
    assert system[0] == system[1] and system[0].startswith("MY OWN INTRO")
    result = api.requests[1]["messages"][-1]
    assert result["role"] == "tool" and len(result["content"]) < 32000
    assert "Proceed with the next step" not in result["content"]


def test_summary_focus_reaches_the_model():
    payload = build_summarization_payload([{"role": "user", "content": "x"}], focus="the login bug")
    assert "the login bug" in payload[-1]["content"]


def test_checklist_step_is_ticked_by_its_name(config, project):
    r = _runner(project)
    r.execute_tool("todo", {"action": "set", "todos": "one|two"})
    r.execute_tool("todo", {"action": "done", "note": "two"})
    assert [t["done"] for t in r.ctx.todo_list] == [False, True]


# ------------------------------------------------------------------------- TUI

def _tui(project, config):
    from cmdai.tui.app import CMDAICodeTUI

    config.config.update(default_provider="openai", default_model="m")
    app = CMDAICodeTUI()
    app.workdir = str(project)
    app.agent_ctx.workdir = app.agent_ctx.current_cwd = str(project)
    app.agent_runner.workdir = str(project)
    app.current_provider, app.current_model_id = "openai", "m"
    return app


async def _finish_turn(app, pilot, timeout=30):
    end = time.time() + timeout
    await pilot.pause(0.3)
    while app.is_generating and time.time() < end:
        await pilot.pause(0.1)
    assert not app.is_generating


def test_tui_turn_reruns_a_check_after_an_edit_and_uses_the_custom_prompt(config, project, monkeypatch):
    monkeypatch.chdir(project)
    check = {"cmd": 'python -c "print(open(\'a.py\').read())"'}
    steps = [("command", check), ("edit", {"path": "a.py", "old": "return 1", "new": "return 2"}),
             ("command", check), None]
    seen = []

    def fake(provider_id, model_id, messages, on_token=None, on_usage=None, **kw):
        seen.append(copy.deepcopy(messages))
        step = steps[len(seen) - 1] if len(seen) <= len(steps) else None
        if step is None:
            on_token("all good, the work is finished")
            return "all good, the work is finished", ""
        from cmdai.agent.tool_specs import format_tool_call_as_xml
        on_usage({"native_tool_calls": [{"id": f"c{len(seen)}", "type": "function", "function": {
            "name": step[0], "arguments": json.dumps(step[1])}}]})
        text = format_tool_call_as_xml(*step)
        on_token(text)
        return text, ""

    async def run():
        app = _tui(project, config)
        async with app.run_test(size=(140, 45)) as pilot:
            await pilot.pause()
            app.agent_mode = app.agent_ctx.mode = "auto"
            app._dispatch_command("/system Concise Minimalist")
            app._handle_submit("change it", from_hero=True)
            await _finish_turn(app, pilot)
            handlers_known = []
            monkeypatch.setattr(app, "notify", lambda m, **k: handlers_known.append(m))
            app._dispatch_command("/summarizing")
            assert any("Unknown command" in m for m in handlers_known)

    with patch("cmdai.tui.app_parts.worker_mixin.stream_chat_completion", side_effect=fake):
        asyncio.run(run())

    assert len(seen) >= 4
    systems = {m[0]["content"] for m in seen[:4]}
    assert len(systems) == 1, "the system prompt must not change between steps"
    system = systems.pop()
    assert system.startswith("Answer with extreme brevity") and "<tool:write" not in system
    results = [m["content"] for m in seen[3] if m.get("role") == "tool"]
    assert "return 1" in results[0] and "return 2" in results[2]


def test_system_prompt_choice_survives_a_restart_and_reset(config, project):
    from cmdai.core.system_prompts import get_active_system_prompt

    async def run():
        app = _tui(project, config)
        async with app.run_test(size=(140, 45)) as pilot:
            await pilot.pause()
            app._dispatch_command("/system")
            await pilot.pause(0.2)
            assert type(app.screen).__name__ == "SystemPromptModal"
            app.screen.dismiss({"name": "Senior Software Architect"})
            await pilot.pause(0.2)
            again = settings_mod.SettingsManager(config.base_dir)
            assert "Principal" in get_active_system_prompt(again.config)
            app._dispatch_command("/system reset")
            assert get_active_system_prompt(settings_mod.SettingsManager(config.base_dir).config) == ""

    asyncio.run(run())
