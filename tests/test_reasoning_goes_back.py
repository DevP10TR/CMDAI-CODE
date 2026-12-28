"""Every provider gets the model's reasoning back the way the model sent it."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from cmdai.core import providers
from cmdai.core.agent_loop import append_tool_turn_messages

TOOLS = [{"type": "function", "function": {"name": "read", "description": "r", "parameters": {"type": "object"}}}]


@pytest.fixture
def server(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.bodies.append(body)
            refused = state.refuse and any(state.refuse in m for m in body["messages"])
            self.send_response(400 if refused else 200)
            self.end_headers()
            if refused:
                self.wfile.write(b'{"error": {"message": "Extra inputs are not permitted"}}')
                return
            call = {"index": 0, "id": "c1", "function": {"name": "read", "arguments": '{"path": "a"}'}}
            for delta in [*state.deltas, {"tool_calls": [call]}]:
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    state = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.bodies, state.deltas, state.refuse = [], [], ""
    state.daemon_threads = True
    threading.Thread(target=state.serve_forever, daemon=True).start()
    for name in ("own", "other"):
        monkeypatch.setitem(providers.PROVIDERS_CATALOG, name, providers.ProviderInfo(
            id=name, name=name, base_url=f"http://127.0.0.1:{state.server_port}/{name}/v1", key_url="",
            provider_type="openai"))
    monkeypatch.setattr(providers, "_REASONING_REJECTED", set())
    yield state
    state.shutdown()


def step(history, provider="own", model="m"):
    usage = {}
    providers.stream_chat_completion(
        provider_id=provider, model_id=model, messages=history, tools=TOOLS, on_usage=usage.update)
    return usage["native_tool_calls"]


def conversation(server, *deltas):
    server.deltas = list(deltas)
    history = [{"role": "user", "content": "x"}]
    calls = step(history)
    history += [{"role": "assistant", "content": "", "tool_calls": calls},
                {"role": "tool", "tool_call_id": "c1", "content": "42"}]
    return json.loads(json.dumps(history))  # as after saving and loading a session


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning", "reasoning_text"])
def test_the_field_is_the_one_the_model_used(server, field):
    history = conversation(server, {field: "be"}, {field: "cause"})
    step(history)
    sent = server.bodies[-1]["messages"][1]
    assert sent[field] == "because"
    assert set(sent) == {"role", "content", "tool_calls", field} and "reasoning" not in sent["tool_calls"][0]


def test_reasoning_written_in_the_text_goes_back_in_the_text(server):
    step(conversation(server, {"content": "<thought>because</thought>"}))
    assert server.bodies[-1]["messages"][1]["content"].startswith("<thought>\nbecause\n</thought>")


def test_signed_parts_go_back_unchanged(server):
    part = {"type": "reasoning.text", "index": 0}
    history = conversation(
        server, {"reasoning": "a", "reasoning_details": [{**part, "text": "a"}]},
        {"reasoning": "b", "reasoning_details": [{**part, "text": "b"}]}, {"reasoning_details": [{**part, "signature": "s"}]})
    step(history)
    assert server.bodies[-1]["messages"][1]["reasoning_details"] == [{**part, "text": "ab", "signature": "s"}]
    step(history, model="another")
    sent = server.bodies[-1]["messages"][1]
    assert sent["reasoning_content"] == "ab" and "reasoning_details" not in sent


def test_nothing_is_added_when_the_model_sent_no_reasoning(server):
    step(conversation(server, {"content": "Reading."}))
    assert set(server.bodies[-1]["messages"][1]) == {"role", "content", "tool_calls"}


def test_a_refusal_is_retried_with_the_tools_and_remembered(server):
    history = conversation(server, {"reasoning_content": "because"})
    server.refuse = "reasoning_content"
    server.bodies.clear()
    assert step(history) and step(history)
    refused, retried, later = server.bodies
    assert "reasoning_content" in refused["messages"][1]
    for body in (retried, later):
        assert "reasoning_content" not in body["messages"][1] and body["messages"][1]["tool_calls"] and body["tools"]
        assert {k: v for k, v in body.items() if k != "messages"} == {k: v for k, v in refused.items() if k != "messages"}
    step(history, provider="other")  # the other address decides for itself
    assert "reasoning_content" in server.bodies[-2]["messages"][1]


def test_reasoning_survives_the_agent_loop(server):
    calls = conversation(server, {"reasoning_content": "because"})[1]["tool_calls"]
    messages = []
    append_tool_turn_messages(messages, "", calls, [("read", {"path": "a"}, {"success": True})])
    assert messages[0]["tool_calls"][0]["reasoning"]["text"] == "because"
