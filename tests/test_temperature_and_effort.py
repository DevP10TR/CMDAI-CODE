"""Temperature is sent only when the user chose one; OpenCode models get their real `max`."""
import json

import pytest

from cmdai.core import providers
from cmdai.core.settings import SettingsManager


def _load(tmp_path, generation):
    (tmp_path / "config.json").write_text(json.dumps({"generation": generation}), encoding="utf-8")
    return SettingsManager(str(tmp_path))


def test_old_default_is_dropped_and_a_choice_is_kept(tmp_path):
    settings = _load(tmp_path, {"temperature": 0.3, "top_p": 0.5})
    assert "temperature" not in settings.config["generation"] and settings.config["generation"]["top_p"] == 0.5
    assert _load(tmp_path, {"temperature": 0.7}).config["generation"]["temperature"] == 0.7
    settings.set_temperature(0.3)
    assert _load(tmp_path, settings.config["generation"]).config["generation"]["temperature"] == 0.3
    settings.set_temperature(None)
    assert "temperature" not in settings.config["generation"]


@pytest.fixture
def sent(monkeypatch):
    bodies = []

    class Stop(Exception):
        pass

    def request(self, method, url, **kwargs):
        bodies.append(kwargs.get("json") or json.loads(kwargs["data"]))
        raise Stop

    monkeypatch.setattr(providers.requests.Session, "request", request)

    def send(provider, model, **params):
        bodies.clear()
        try:
            providers.stream_chat_completion(provider_id=provider, model_id=model, api_key="k",
                                             messages=[{"role": "user", "content": "x"}], generation_params=params)
        except Stop:
            pass
        return bodies[0]

    return send


@pytest.mark.parametrize("provider, model", [("opencode_go", "deepseek-v4.1-flash"), ("openai", "gpt-4o"),
                                             ("anthropic", "claude-3-5-haiku-latest")])
def test_temperature_on_the_wire(sent, provider, model):
    assert "temperature" not in sent(provider, model, reasoning_level="off")
    assert sent(provider, model, reasoning_level="off", temperature=0.0)["temperature"] == 0.0


def test_effort_on_the_wire(sent, monkeypatch):
    cap = providers.get_model_capability("deepseek-v4.1-flash", provider_id="opencode_go")
    cap.thinking, cap.param_style, cap.levels = True, "reasoning_effort", ["low", "high", "max"]
    monkeypatch.setattr(providers, "get_model_capability", lambda *a, **k: cap)
    assert [sent("opencode_go", "m", reasoning_level=e)["reasoning_effort"] for e in ("low", "high", "max")] == ["low", "high", "max"]
    assert sent("openai", "m", reasoning_level="max")["reasoning_effort"] == "high"


def _cap(monkeypatch, style, levels, context=131072):
    cap = providers.get_model_capability("deepseek-v4.1-flash", provider_id="opencode_go")
    cap.thinking, cap.param_style, cap.levels, cap.context_limit = True, style, levels, context
    monkeypatch.setattr(providers, "get_model_capability", lambda *a, **k: cap)
    return cap


ALL = ["low", "medium", "high", "xhigh", "max"]


@pytest.mark.parametrize("style", ["reasoning_effort", "budget_tokens", "chat_template_kwargs"])
@pytest.mark.parametrize("provider", ["openrouter", "openai", "opencode_zen", "opencode_go"])
def test_an_api_gets_the_name_and_no_number(sent, monkeypatch, provider, style):
    cap = _cap(monkeypatch, style, ALL)
    body = sent(provider, "m", reasoning_level="medium")
    assert "budget" not in json.dumps(body) and "max_tokens" not in json.dumps(body)
    if style == "chat_template_kwargs":
        assert body["chat_template_kwargs"] == {"enable_thinking": True}
    else:
        assert body["reasoning_effort"] == "medium" and "thinking" not in body
        assert body.get("reasoning") == ({"effort": "medium"} if provider == "openrouter" else None)
        assert providers.level_note(provider, "medium", cap) == "effort: medium"
    assert "tokens" not in providers.level_note(provider, "medium", cap)


def test_a_local_model_still_gets_its_tokens(sent, monkeypatch):
    cap = _cap(monkeypatch, "reasoning_effort", ALL)
    body = sent("lmstudio", "m", reasoning_level="medium")
    assert body["reasoning_effort"] == "medium" and body["reasoning_budget_tokens"] == 8192
    assert providers.level_note("lmstudio", "medium", cap) == "8,192 tokens"


def test_claude_gets_the_name_and_room_to_think(sent, monkeypatch):
    _cap(monkeypatch, "reasoning_effort", ALL)
    names = []
    for level in ALL:
        body = sent("anthropic", "claude-opus-5-6", reasoning_level=level)
        assert body["thinking"] == {"type": "adaptive", "display": "summarized"} and body["max_tokens"] == 64000
        names.append(body["output_config"]["effort"])
    assert names == ALL
    assert sent("anthropic", "claude-opus-5-6", reasoning_level="low", max_tokens=5000)["max_tokens"] == 5000


def test_an_old_claude_that_knows_no_names_keeps_its_budget(sent, monkeypatch):
    cap = _cap(monkeypatch, "budget_tokens", ["low", "medium", "high"])
    body = sent("anthropic", "claude-haiku-4-5", reasoning_level="low")
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 2048} and "output_config" not in body
    assert providers.level_note("anthropic", "low", cap) == "2,048 tokens"


def test_level_names_are_the_usual_ones_and_the_old_name_still_works():
    from cmdai.core.capabilities import BUDGET_MAP, THINKING_LEVELS, normalize_level, normalize_levels

    assert THINKING_LEVELS == ("max", "xhigh", "high", "medium", "low", "minimal")
    assert set(BUDGET_MAP) == {"off", *THINKING_LEVELS}
    assert normalize_level("extra") == normalize_level("xHigh") == "xhigh"
    assert normalize_levels(["max", "extra", "low"]) == ["low", "xhigh", "max"]
