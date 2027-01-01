"""CMDAI CODE SDK: conversations in the background, the server around them and its limits."""

import json
import os
import socket
import threading
import time

import pytest

from cmdai.core import sandbox, shell
from cmdai.sdk import CMDAIClient, TextDelta, TurnComplete
from cmdai.service import server as service
from cmdai.service.api import create_app
from cmdai.service.conversations import APPROVAL, ConversationManager, ServiceError

WAIT = 15


def until(check, timeout=WAIT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("It did not happen in time")


class Model:
    """Plays the model: each reply is a text, or an event to wait for first."""

    def __init__(self):
        self.hold = {}
        self.replies = {}
        self.seen = []

    def __call__(self, _provider, _model, messages):
        prompt = next(m["content"] for m in reversed(messages) if m["role"] == "user" and not str(m["content"]).startswith("[tool"))
        self.seen.append([m["content"] for m in messages if m["role"] != "system"])
        for word, gate in self.hold.items():
            if word in str(prompt):
                gate.wait(WAIT)
        for word, replies in self.replies.items():
            if word in str(self.seen[-1]) and replies:
                return replies.pop(0), ""
        return f"answer to {prompt}", ""


@pytest.fixture
def model():
    made = Model()
    yield made
    for gate in made.hold.values():
        gate.set()


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("CMDAI_SDK_DIR", str(tmp_path / "sdk"))
    made = [tmp_path / name for name in ("shop", "blog", "notes", "secret")]
    for folder in made:
        folder.mkdir()
    return made


@pytest.fixture
def settings(folders, tmp_path):
    made = service.ServiceSettings(str(tmp_path / "sdk"), network=False, mcp_names=lambda: ["github"])
    for folder in folders[:3]:
        made.change({"add_folder": str(folder)})
    return made


@pytest.fixture
def manager(settings, model, tmp_path):
    made = ConversationManager(str(tmp_path / "sdk"), settings, completion_fn=model)
    yield made
    for gate in model.hold.values():
        gate.set()
    made.close()


@pytest.fixture
def online(manager, settings):
    """The real server on a real port."""
    import uvicorn

    sock = service._listen("127.0.0.1", 0)
    server = uvicorn.Server(uvicorn.Config(create_app(manager, settings, "guest", "owner"), log_level="error", timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    until(lambda: server.started)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    server.should_exit = True
    thread.join(WAIT)


def status(manager, conv):
    return manager.get(conv.id).info()["status"]


def finished(manager, conv, run=1):
    return until(lambda: next((e for e in manager.events(conv.id) if e["type"] == "result" and e["run"] >= run), None))


# ── conversations ──────────────────────────────────────────────────────────


def test_a_chat_remembers_and_survives_a_restart(manager, settings, model, folders, tmp_path):
    conv = manager.create(str(folders[0]))
    manager.send(conv.id, "first question")
    assert finished(manager, conv)["response"] == "answer to first question"
    manager.send(conv.id, "second question")
    finished(manager, conv, 2)
    assert "first question" in str(model.seen[-1])

    again = ConversationManager(str(tmp_path / "sdk"), settings, completion_fn=model)
    assert again.get(conv.id).info()["title"] and again.events(conv.id) == manager.events(conv.id)
    again.send(conv.id, "third question")
    finished(again, conv, 3)
    assert "second question" in str(model.seen[-1])
    again.close()


def test_one_chat_per_folder_and_two_at_once(manager, model, folders):
    gate = model.hold["slow"] = threading.Event()
    first, same, other, third = (manager.create(str(folders[i])) for i in (0, 0, 1, 2))
    for conv in (first, same, other, third):
        manager.send(conv.id, "slow work")
        time.sleep(0.02)
    assert [status(manager, c) for c in (first, same, other, third)] == ["working", "queued", "working", "queued"]
    gate.set()
    for conv in (first, same, other, third):
        assert finished(manager, conv)["ok"]


def test_stop_ends_the_work_and_what_waits_behind_it(manager, model, folders):
    gate = model.hold["slow"] = threading.Event()
    conv, queued = manager.create(str(folders[0])), manager.create(str(folders[0]))
    manager.send(conv.id, "slow work")
    last = manager.send(conv.id, "and then this")
    manager.send(queued.id, "slow too")
    assert manager.stop(queued.id) and status(manager, queued) == "stopped"
    assert manager.stop(conv.id)
    gate.set()
    assert finished(manager, conv, last)["status"] == "stopped"
    assert "and then this" not in str(model.seen)
    assert not manager.stop(conv.id)
    manager.send(conv.id, "go on")
    assert finished(manager, conv, last + 1)["ok"]


def test_stop_kills_a_running_command(manager, model, folders):
    model.replies["run it"] = ['<tool:command cmd="sleep 30; echo late > late.txt" />']
    conv = manager.create(str(folders[0]))
    manager.send(conv.id, "run it")
    until(lambda: any(e["type"] == "tool_start" for e in manager.events(conv.id)))
    time.sleep(0.5)
    start = time.monotonic()
    manager.stop(conv.id)
    assert finished(manager, conv)["status"] == "stopped" and time.monotonic() - start < 10
    assert not (folders[0] / "late.txt").exists()


def test_a_chat_cut_off_by_a_crash_is_not_working_forever(manager, settings, model, folders, tmp_path):
    model.hold["slow"] = threading.Event()
    conv = manager.create(str(folders[0]))
    manager.send(conv.id, "slow work")
    until(lambda: os.path.exists(manager._path(conv.id)))
    again = ConversationManager(str(tmp_path / "sdk"), settings, completion_fn=model)
    assert again.get(conv.id).info()["status"] == "stopped"


def test_the_agent_asks_and_waits(manager, model, folders):
    model.replies["choose"] = ['<tool:ask question="Which one?" options="red|blue" />', "Taking it."]
    conv = manager.create(str(folders[0]))
    manager.send(conv.id, "choose")
    question = until(lambda: manager.get(conv.id).info()["question"])
    assert question["options"] == ["red", "blue"] and status(manager, conv) == "waiting"
    with pytest.raises(ServiceError):
        manager.answer(conv.id, "old", "red")
    manager.answer(conv.id, question["id"], "blue")
    assert finished(manager, conv)["response"] == "Taking it."
    assert "blue" in str(model.seen[-1])


@pytest.mark.parametrize("answer,written", [(APPROVAL[0], True), (APPROVAL[2], False)])
def test_code_mode_asks_before_a_change(manager, model, folders, answer, written):
    model.replies["make"] = ['<tool:write path="a.txt">hello</tool:write>', "Done."]
    conv = manager.create(str(folders[0]), mode="code")
    manager.send(conv.id, "make a file")
    question = until(lambda: manager.get(conv.id).info()["question"])
    assert question["kind"] == "approval" and not (folders[0] / "a.txt").exists()
    manager.answer(conv.id, question["id"], answer)
    finished(manager, conv)
    assert (folders[0] / "a.txt").exists() is written


# ── limits ─────────────────────────────────────────────────────────────────


def test_only_allowed_folders(manager, folders, tmp_path):
    for bad in (folders[3], tmp_path, folders[0] / ".." / "secret"):
        with pytest.raises(ServiceError) as refused:
            manager.create(str(bad))
        assert refused.value.status == 403
    conv = manager.create(str(folders[0]))
    (folders[3] / "key.txt").write_text("top")
    with pytest.raises(ServiceError):
        manager.send(conv.id, "read", {"files": ["../secret/key.txt"]})


def test_file_tools_stay_in_the_folder(manager, model, folders):
    outside = folders[3] / "x.txt"
    model.replies["escape"] = [f'<tool:write path="{outside.as_posix()}">bad</tool:write>', "Gave up."]
    conv = manager.create(str(folders[0]))
    manager.send(conv.id, "escape")
    finished(manager, conv)
    assert not outside.exists()
    tool = next(e for e in manager.events(conv.id) if e["type"] == "tool")
    assert tool["result"]["success"] is False


def test_subagents_have_the_same_limits(manager, settings, folders):
    from cmdai.agent.tools import AgentContext

    conv = manager.create(str(folders[0]))
    settings.change({"browser": False})
    inside, outside = AgentContext(str(folders[0])), AgentContext(str(folders[3]))
    guard = manager._guard
    assert guard(conv, settings(), "read", {"path": "a.txt"}, inside) == ""
    assert guard(conv, settings(), "command", {"cmd": "ls"}, outside)
    assert guard(conv, settings(), "browser", {}, inside)


def test_a_server_on_the_network_starts_closed(tmp_path):
    names = lambda: ["github"]  # noqa: E731
    local = service.ServiceSettings(str(tmp_path), network=False, mcp_names=names)
    network = service.ServiceSettings(str(tmp_path), network=True, mcp_names=names)
    assert local.view()["mcp"] == {"github": True} and local.view()["browser"]
    assert network.view()["mcp"] == {"github": False} and not network.view()["browser"]
    network.change({"mcp": {"github": True}})
    assert network()["mcp"] == ["github"] and local.view()["mcp"] == {"github": True}


def test_the_network_needs_a_sandbox_or_a_clear_no(folders, monkeypatch):
    monkeypatch.setattr(sandbox, "detect_available_sandbox", lambda: "none")
    said = []
    assert service.serve(str(folders[0]), host="0.0.0.0", port=1, say=said.append) == 1
    assert "--no-sandbox" in "".join(said)


def test_a_taken_port_is_an_error(folders):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        said = []
        assert service.serve(str(folders[0]), port=other.getsockname()[1], say=said.append) == 1
    assert "--port" in "".join(said)


# ── sandbox ────────────────────────────────────────────────────────────────


@pytest.fixture
def isolated(folders):
    def start(backend):
        sandbox.activate(backend, lambda: [str(folders[0])], hidden=[str(folders[3])])
    yield start
    sandbox.activate("", list)


def test_docker_gets_only_the_project(isolated, folders):
    (folders[0] / ".git").mkdir()
    (folders[0] / "src").mkdir()
    isolated("docker")
    argv, name = sandbox.isolated_command(f'cat "{folders[0]}/a.txt"', str(folders[0] / "src"))
    root = os.path.realpath(folders[0])
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert mounts == [f"{root}:/workspace", f"{os.path.join(root, '.git')}:/workspace/.git:ro"]
    assert name in argv and argv[argv.index("-w") + 1] == "/workspace/src"
    assert "/workspace" in argv[-1] and str(folders[0]) not in argv[-1]
    with pytest.raises(PermissionError):
        sandbox.isolated_command("ls", str(folders[3]))


def test_bwrap_hides_the_home_folder(isolated, folders):
    isolated("bwrap")
    argv, _ = sandbox.isolated_command("ls", str(folders[0]))
    hidden = [argv[i + 1] for i, a in enumerate(argv) if a == "--tmpfs"]
    assert os.path.realpath(os.path.expanduser("~")) in hidden and os.path.realpath(folders[3]) in hidden
    assert "--clearenv" in argv and argv[-3:] == ["bash", "-c", "ls"]


def test_a_broken_sandbox_never_runs_the_command_outside(isolated, folders, monkeypatch):
    isolated("docker")
    monkeypatch.setenv("PATH", "")
    with pytest.raises(OSError):
        shell.popen("echo out > escaped.txt", cwd=str(folders[0]))
    assert not (folders[0] / "escaped.txt").exists()


def test_programs_outside_the_sandbox_are_off(isolated, manager, settings, folders):
    from cmdai.agent.tools import AgentContext
    from cmdai.core.custom_extensions import _run_hook_subprocess

    isolated("docker")
    conv, ctx = manager.create(str(folders[0])), AgentContext(str(folders[0]))
    for name, args in (("git_status", {}), ("browser", {}), ("write", {"path": ".git/config"}),
                       ("subagent", {"worktree": "true"})):
        assert manager._guard(conv, settings(), name, args, ctx), name
    assert manager._guard(conv, settings(), "write", {"path": "a.py"}, ctx) == ""
    _run_hook_subprocess("echo out > hook.txt", str(folders[0]), {}, {})
    assert not (folders[0] / "hook.txt").exists()


# ── server and client ──────────────────────────────────────────────────────


def test_two_tokens(online, folders):
    for token in ("", "wrong"):
        with pytest.raises(ServiceError) as refused:
            service.call(online, token, "/api/v1/conversations")
        assert refused.value.status == 401
    assert service.call(online, "guest", "/api/v1/settings")["browser"] is True
    for path, method in (("/api/v1/settings", "PATCH"), ("/api/v1/shutdown", "POST")):
        with pytest.raises(ServiceError) as refused:
            service.call(online, "guest", path, method, {"add_folder": str(folders[3])})
        assert refused.value.status == 403
    assert str(folders[3]) not in str(service.call(online, "owner", "/api/v1/settings")["folders"])


def test_foreign_pages_are_refused(online):
    import urllib.error
    import urllib.request

    request = urllib.request.Request(f"{online}/api/v1/health", headers={"Authorization": "Bearer guest", "Origin": "https://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request)
    assert refused.value.code == 403


def test_client_runs_streams_and_goes_on(online, folders, model):
    client = CMDAIClient(str(folders[0]), base_url=online, token="guest")
    first = client.run("one")
    assert first.ok and first.response == "answer to one"
    events = list(client.stream("two", session_id=first.session_id))
    assert "".join(e.delta for e in events if isinstance(e, TextDelta)) == "answer to two"
    assert isinstance(events[-1], TurnComplete) and events[-1].session_id == first.session_id
    assert client.run("three", continue_session=True).session_id == first.session_id
    assert "one" in str(model.seen[-1])


def test_background_conversation_from_a_program(online, folders, model):
    gate = model.hold["slow"] = threading.Event()
    client = CMDAIClient(str(folders[0]), base_url=online, token="guest")
    chat = client.create("slow work", title="Mine")
    until(lambda: chat.info()["status"] == "working")
    assert client.conversations()[0]["title"] == "Mine"
    gate.set()
    assert chat.wait().response == "answer to slow work"
    assert client.conversation(chat.id).wait().ok
    chat.delete()
    assert client.conversations() == []


def test_a_lost_connection_goes_on_where_it_broke(online, folders, model, monkeypatch):
    gate = model.hold["slow"] = threading.Event()
    client = CMDAIClient(str(folders[0]), base_url=online, token="guest")
    chat = client.create("slow work")
    import urllib.request
    real, opened = urllib.request.urlopen, []

    def breaking(request, *args, **kwargs):
        if "/events" not in request.full_url:
            return real(request, *args, **kwargs)
        opened.append(request.full_url)
        if len(opened) == 2:
            gate.set()
            raise ConnectionResetError
        reply = real(request, *args, **kwargs)
        if len(opened) == 1:
            line = b""
            while not line.startswith(b"data:"):
                line = reply.readline()
            reply.close()

            class Cut:
                __enter__ = lambda self: self
                __exit__ = lambda self, *a: None
                __iter__ = lambda self: iter([line])
            return Cut()
        return reply

    monkeypatch.setattr(urllib.request, "urlopen", breaking)
    seen = [e["seq"] for e in chat.events(until_run=1)]
    assert len(opened) == 3 and "after=1&" in opened[1] and len(seen) == len(set(seen))


def test_the_old_single_request_still_works(online, folders):
    done = service.call(online, "guest", "/api/v1/run", "POST", {"prompt": "hi", "workdir": str(folders[0])})
    assert done["ok"] and done["response"] == "answer to hi" and len(done["session_id"]) == 8


def test_background_server_starts_once_and_stops(folders):
    try:
        client = CMDAIClient.connect(str(folders[0]))
        assert client.health()["ok"]
        assert CMDAIClient.connect(str(folders[1])).base_url == client.base_url
        kept = service.call(client.base_url, client.token, "/api/v1/settings")["folders"]
        assert len(kept) == 2
        log = open(os.path.join(service.service_dir(), "server.log"), encoding="utf-8").read()
        guest = service.call(client.base_url, client.token, "/api/v1/connection")["token"]
        assert client.token not in log and guest not in log
    finally:
        assert service.stop_server()[0]
    assert service.find_server() == {} and not service.stop_server()[0]
    assert "server.json" not in json.dumps(os.listdir(service.service_dir()))


# ── the chat screen ────────────────────────────────────────────────────────


@pytest.fixture
def screen(online, folders):
    import io

    from rich.console import Console

    from cmdai.service.screen import Choice, Screen

    made = Screen(CMDAIClient(str(folders[0]), "openrouter", "x/model", online, "owner"),
                  Console(file=io.StringIO(), width=100, highlight=False), Choice("openrouter", "x/model"))
    yield made
    made.close()


def pump(screen, check):
    def step():
        screen.print(screen.drain())
        return check()
    return until(step)


def text_of(parts):
    return "".join(text for _, text in parts)


def test_screen_shows_a_chat_and_switches(screen):
    screen.send("hello")
    pump(screen, lambda: screen.state == "done")
    shown = screen.console.file.getvalue()
    assert "› hello" in shown and "answer to hello" in shown
    screen.show(None)
    screen.send("other")
    pump(screen, lambda: screen.state == "done")
    screen.refresh()
    assert "✓ other" in text_of(screen.render_tabs(100)) and "✓ hello" in text_of(screen.render_tabs(100))
    second = screen.active.id
    screen.switch(1)
    pump(screen, lambda: screen.state == "done")
    assert screen.active.id != second


def test_screen_streams_the_answer_once(screen, monkeypatch):
    from cmdai.core import headless

    go = threading.Event()

    def step(_provider, _model, _messages, on_token=None, **_kwargs):
        on_token("Half of ")
        go.wait(WAIT)
        on_token("it.")
        return "Half of it.", "", {}

    monkeypatch.setattr(headless, "call_model_step", step)
    screen.send("stream")
    pump(screen, lambda: "Half of" in text_of(screen.render_live()))
    go.set()
    pump(screen, lambda: screen.state == "done")
    assert screen.console.file.getvalue().count("Half of it.") == 1


def test_a_command_is_not_an_answer(screen, model):
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from cmdai.service.screen import build_app

    model.replies["choose"] = ['<tool:ask question="Which one?" options="red|blue" />', "Taking it."]
    screen.send("choose")
    pump(screen, lambda: screen.question)
    with create_pipe_input() as keys:
        keys.send_text("/mcp\r")
        assert build_app(screen, pt_input=keys, pt_output=DummyOutput()).run() == "/mcp"
    assert screen.question is not None
    screen.reply("blue")
    pump(screen, lambda: screen.state == "done")
    assert "blue" in str(model.seen[-1])


# ── editors (ACP) ──────────────────────────────────────────────────────────


def test_an_editor_gets_the_work_of_the_agent(model, folders):
    from cmdai.acp import ACPServer

    model.replies["make"] = ['<tool:write path="a.txt">hello</tool:write>', "Done."]
    editor_out, editor = os.pipe()
    agent_in, to_agent = os.pipe()
    server = ACPServer(str(folders[0]), completion_fn=model)
    stdin, stdout = open(agent_in, encoding="utf-8"), open(editor, "w", encoding="utf-8")
    thread = threading.Thread(target=server.serve_stdio, args=(stdin, stdout), daemon=True)
    thread.start()
    replies, requests = open(editor_out, encoding="utf-8"), open(to_agent, "w", encoding="utf-8")

    def tell(**message):
        requests.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        requests.flush()

    tell(id=1, method="initialize", params={"protocolVersion": 1})
    assert json.loads(replies.readline())["result"]["protocolVersion"] == 1
    tell(id=2, method="session/new", params={"cwd": str(folders[0]), "mcpServers": []})
    sid = json.loads(replies.readline())["result"]["sessionId"]
    tell(id=3, method="session/set_mode", params={"sessionId": sid, "modeId": "code"})
    assert json.loads(replies.readline())["id"] == 3
    tell(id=4, method="session/prompt", params={"sessionId": sid, "prompt": [{"type": "text", "text": "make a file"}]})
    updates = []
    while True:
        message = json.loads(replies.readline())
        if message.get("method") == "session/request_permission":
            assert not (folders[0] / "a.txt").exists()
            tell(id=message["id"], result={"outcome": {"outcome": "selected", "optionId": "0"}})
        elif message.get("id") == 4:
            assert message["result"] == {"stopReason": "end_turn"}
            break
        else:
            updates.append(message["params"]["update"])
    assert (folders[0] / "a.txt").exists()
    assert any(u["sessionUpdate"] == "agent_message_chunk" and "Done." in u["content"]["text"] for u in updates)
    tell(id=5, method="nope")
    assert json.loads(replies.readline())["error"]["code"] == -32601
    requests.close()
    thread.join(WAIT)
    assert not thread.is_alive()
