"""Regression tests for non-fatal tool errors, vision filtering and streaming offsets."""

from __future__ import annotations

import time

from cmdai.agent.render import render_tool_header
from cmdai.agent.runner import AgentRunner
from cmdai.agent.tool_specs import get_native_tool_schemas
from cmdai.core.providers import (
    _emit_native_tool_progress,
    _has_image_parts,
    _strip_image_parts,
)
from cmdai.tui.app_parts.sessions_mixin import SessionsMixin


def test_non_fatal_tool_result_is_skipped_not_error():
    runner = object.__new__(AgentRunner)
    out = runner.format_tool_result_for_llm(
        "vision",
        {
            "success": False,
            "non_fatal": True,
            "skipped": True,
            "error": "The active model does not support vision.",
            "note": "Continue without images.",
        },
    )
    assert "SKIPPED" in out
    assert "does not support vision" in out
    assert "Continue without images" in out
    assert "ERROR" not in out


def test_fatal_tool_result_still_reports_error():
    runner = object.__new__(AgentRunner)
    out = runner.format_tool_result_for_llm("read", {"success": False, "error": "file not found"})
    assert "ERROR" in out
    assert "file not found" in out


def test_render_tool_header_marks_non_fatal_as_skipped():
    text = render_tool_header("vision", "shot.png", is_warning=True, elapsed_str="0.1s")
    plain = text.plain
    assert "[skipped]" in plain
    assert "[failed]" not in plain
    # Warn colour, not the red failure colour.
    styles = {str(span.style) for span in text.spans}
    assert any("#d29922" in s for s in styles)
    assert not any("#f85149" in s for s in styles)


def test_vision_tool_is_not_advertised_to_text_only_models():
    names = {
        str(t.get("function", {}).get("name"))
        for t in get_native_tool_schemas(mode="auto", vision=False)
    }
    assert "vision" not in names
    # Unknown capability keeps the previous behaviour (tool offered).
    names_unknown = {
        str(t.get("function", {}).get("name"))
        for t in get_native_tool_schemas(mode="auto")
    }
    assert "vision" in names_unknown


def test_image_parts_are_detected_and_stripped():
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:x"}}]},
        {"role": "assistant", "content": "ok"},
    ]
    assert _has_image_parts(messages)
    stripped = _strip_image_parts(messages)
    assert not _has_image_parts(stripped)
    assert stripped[0]["content"][0]["text"] == "look"
    assert "image(s) omitted" in stripped[0]["content"][1]["text"]


def test_native_tool_progress_is_throttled():
    calls = []
    state = {}
    _emit_native_tool_progress(lambda n, a: calls.append((n, a)), state, 0, "write", '{"path":')
    assert len(calls) == 1
    # Immediately again: no new call.
    _emit_native_tool_progress(lambda n, a: calls.append((n, a)), state, 0, "write", '{"path":"a')
    assert len(calls) == 1
    # After the throttle window it emits again.
    state[0] = (time.time() - 1.0, state[0][1])
    _emit_native_tool_progress(lambda n, a: calls.append((n, a)), state, 0, "write", '{"path":"a.py"')
    assert len(calls) == 2
    assert calls[-1][0] == "write"


def test_streaming_tool_offset_is_reported():
    mixin = object.__new__(SessionsMixin)
    mixin.workdir = "."
    text = "Intro text\n<tool:write path=\"a.py\">print(1)"
    name, target, body, offset = mixin._extract_live_tool_stream(text, want_offset=True)
    assert name == "write"
    assert target.endswith("a.py")
    assert body.startswith("print(1)")
    assert text[offset:].startswith("<tool:write")


def test_subagents_can_use_the_browser_tool():
    from cmdai.agent.subagents.orchestrator import SUBAGENT_AVAILABLE_TOOLS

    # The orchestrator delegates web work to subagents; without this entry the
    # task ended with "tool not available" and the lead agent had no browser.
    assert "browser" in SUBAGENT_AVAILABLE_TOOLS


def test_refresh_model_capability_repairs_stale_vision(monkeypatch):
    import cmdai.core.capabilities as caps
    import cmdai.core.providers as providers

    provider = type(
        "P",
        (),
        {"base_url": "https://relay.example/v1", "supports_remote_fetch": True, "models_endpoint": "/models"},
    )()
    monkeypatch.setitem(providers.PROVIDERS_CATALOG, "testprov", provider)
    monkeypatch.setattr(providers, "resolve_provider_base_url", lambda pid, default: default)

    class FakeResp:
        status_code = 200

        @staticmethod
        def json():
            return {
                "data": [
                    {
                        "id": "vision-model",
                        "modalities": {"input": ["text", "image/png"], "output": ["text"]},
                        "capabilities": {"reasoning": {"supported": True}},
                    }
                ]
            }

    class FakeRequests:
        @staticmethod
        def get(*args, **kwargs):
            return FakeResp()

    monkeypatch.setattr(caps, "requests", FakeRequests)
    monkeypatch.setattr(caps, "_persist", lambda key, cap: caps._MEM_CACHE.__setitem__(key, cap))
    monkeypatch.setattr(caps, "_REFRESH_ATTEMPTED", set())

    key = "testprov:vision-model"
    caps._MEM_CACHE[key] = caps._build_capability(
        "vision-model",
        thinking=True,
        param_style="reasoning_effort",
        levels=["low", "high"],
        default_level="low",
        vision=False,
        source="observed",
    )

    cap = caps.refresh_model_capability("testprov", "vision-model", timeout=0.5)
    assert cap is not None
    assert cap.vision is True
    assert caps._MEM_CACHE[key].vision is True


def test_vision_call_proceeds_after_capability_refresh(tmp_path):
    from cmdai.agent.runner import AgentRunner
    from cmdai.agent.tools import AgentContext

    ctx = AgentContext(workdir=str(tmp_path))
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 256)
    runner = AgentRunner(ctx)
    runner.vision_capable = lambda: False
    runner.refresh_vision_capability = lambda: True

    res = runner.execute_tool(
        "vision",
        {"image_path": str(img), "question": "what is here"},
        notify=False,
    )
    assert res.get("success") is True
    assert ctx.pending_images


def test_image_rejection_retries_without_images(monkeypatch):
    import json

    import cmdai.core.providers as providers
    from cmdai.core.capabilities import ModelCapability

    cap = ModelCapability(
        model_id="test-model",
        thinking=False,
        param_style="none",
        levels=[],
        default_level="off",
    )

    class FakeResp:
        def __init__(self, status_code, text=""):
            self.status_code = status_code
            self.text = text
            self.headers = {}

        def iter_lines(self, chunk_size=1):
            if self.status_code != 200:
                return
            yield b"data: [DONE]\n"

        def close(self):
            pass

    sent_payloads = []
    responses = [
        FakeResp(400, '{"error": {"message": "Invalid image input: unsupported content type"}}'),
        FakeResp(200),
    ]

    class FakeRequests:
        class exceptions:  # noqa: N801 - mirrors the requests module shape
            class ConnectionError(Exception):
                pass

            class Timeout(Exception):
                pass

        @staticmethod
        def post(*args, **kwargs):
            # The provider mutates the same payload when retrying; snapshot it.
            sent_payloads.append(json.loads(json.dumps(kwargs.get("json"))))
            return responses[min(len(sent_payloads) - 1, len(responses) - 1)]

    monkeypatch.setattr(providers, "requests", FakeRequests)
    monkeypatch.setattr(providers, "get_model_capability", lambda *a, **k: cap)

    notices = []
    providers.stream_chat_completion(
        provider_id="openrouter",
        model_id="test-model",
        messages=[{
            "role": "user",
            "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        }],
        api_key="test",
        generation_params={},
        on_notice=lambda msg: notices.append(msg),
    )

    assert len(sent_payloads) >= 2
    assert _has_image_parts(sent_payloads[0].get("messages"))
    assert not _has_image_parts(sent_payloads[1].get("messages"))
    assert notices and "retried without" in notices[0]


def test_native_tool_stream_emits_progress_before_the_stream_ends(monkeypatch):
    import json

    import cmdai.core.providers as providers
    from cmdai.core.capabilities import ModelCapability

    cap = ModelCapability(
        model_id="test-model",
        thinking=False,
        param_style="none",
        levels=[],
        default_level="off",
    )

    def _chunk(delta):
        return ("data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n").encode("utf-8")

    lines = [
        _chunk({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "write", "arguments": '{"path": "a.py", "content": "line1'}}]}),
        _chunk({"tool_calls": [{"index": 0, "function": {"arguments": '\\nline2"}'}}]}),
        b"data: [DONE]\n",
    ]

    class FakeResp:
        status_code = 200
        headers: dict = {}
        text = ""

        def iter_lines(self, chunk_size=1):
            for line in lines:
                yield line

        def close(self):
            pass

    class FakeRequests:
        class exceptions:  # noqa: N801 - mirrors the requests module shape
            class ConnectionError(Exception):
                pass

            class Timeout(Exception):
                pass

        @staticmethod
        def post(*args, **kwargs):
            return FakeResp()

    monkeypatch.setattr(providers, "requests", FakeRequests)
    monkeypatch.setattr(providers, "get_model_capability", lambda *a, **k: cap)

    events = []
    text, _think = providers.stream_chat_completion(
        provider_id="openrouter",
        model_id="test-model",
        messages=[{"role": "user", "content": "make a file"}],
        api_key="test",
        generation_params={},
        on_native_tool=lambda name, args: events.append((name, args)),
    )

    assert events, "native tool progress was not reported during the stream"
    assert events[0][0] == "write"
    assert "a.py" in events[0][1]
    assert "<tool:write" in text

