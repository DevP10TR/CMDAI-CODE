"""Regression tests for orchestrator labels, context windows and summaries."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import cmdai.core.resource_limits as resource_limits
from cmdai.agent.render import render_tool_header
from cmdai.browser.agent import _resolve_browser_model
from cmdai.core.model_labels import (
    display_model_label,
    find_orchestrator_preset,
    resolve_runtime_model,
)
from cmdai.core.resource_limits import (
    format_compacted_handoff,
    is_summarization_error_text,
)
from cmdai.tui.app_parts.commands_mixin import CommandsMixin
from cmdai.tui.app_parts.worker_mixin import WorkerMixin
from cmdai.tui.widgets.cards import AssistantTurnCard


class FakeSettings:
    def __init__(self, presets: List[Dict[str, Any]]):
        self._presets = presets
        self.config = {
            "orchestrator": {"presets": presets},
            "default_provider": presets[0].get("planner_provider", "") if presets else "",
            "default_model": presets[0].get("id", "") if presets else "",
            "subagent_provider": "",
            "subagent_model": "",
            "generation": {},
        }

    def get_orchestrator_presets(self) -> List[Dict[str, Any]]:
        return [dict(p) for p in self._presets]

    def get_orchestrator_preset(self, preset_id: str) -> Optional[Dict[str, Any]]:
        for p in self._presets:
            if str(p.get("id") or "") == str(preset_id) or str(p.get("name") or "") == str(preset_id):
                return dict(p)
        return None

    def get_api_key(self, provider_id: str) -> str:
        return f"key-{provider_id}"


PRESET = {
    "id": "orch_1",
    "name": "Orchestrator 1",
    "planner_provider": "opencode_go",
    "planner_model": "iceman-contributor-free",
    "coder_provider": "opencode_go",
    "coder_model": "deepseek-v4.1-flash",
}


def _settings() -> FakeSettings:
    return FakeSettings([PRESET])


def test_resolve_runtime_model_prefers_the_requested_side():
    s = _settings()
    planner = resolve_runtime_model("orchestrator", "orch_1", s, prefer="planner")
    coder = resolve_runtime_model("orchestrator", "orch_1", s, prefer="coder")

    assert planner == ("opencode_go", "iceman-contributor-free", "Orchestrator 1")
    assert coder == ("opencode_go", "deepseek-v4.1-flash", "Orchestrator 1")


def test_resolve_runtime_model_accepts_preset_name_and_unknown_ids():
    s = _settings()
    by_name = resolve_runtime_model("orchestrator", "Orchestrator 1", s, prefer="coder")
    assert by_name[0:2] == ("opencode_go", "deepseek-v4.1-flash")

    # A stale/missing id still resolves to the first preset instead of dying.
    stale = resolve_runtime_model("orchestrator", "orch_999", s, prefer="planner")
    assert stale[0:2] == ("opencode_go", "iceman-contributor-free")


def test_resolve_runtime_model_leaves_regular_models_alone():
    s = _settings()
    assert resolve_runtime_model("openrouter", "google/gemini", s) == (
        "openrouter",
        "google/gemini",
        "",
    )


def test_empty_orchestrator_name_gets_a_number():
    preset = dict(PRESET)
    preset["name"] = ""
    s = FakeSettings([preset])
    found = find_orchestrator_preset("orch_1", s)
    assert found is not None and found["name"] == "Orchestrator 1"
    assert display_model_label("orch_1", "orchestrator", s) == "Orchestrator 1"


def test_browser_model_resolves_orchestrator_to_the_coder():
    s = _settings()
    s.config["default_provider"] = "orchestrator"
    s.config["default_model"] = "orch_1"

    provider, model, api_key, label = _resolve_browser_model(s)
    assert (provider, model) == ("opencode_go", "deepseek-v4.1-flash")
    assert api_key == "key-opencode_go"
    assert label == "Orchestrator 1"


def test_browser_model_honours_subagent_provider():
    s = _settings()
    s.config["default_provider"] = "orchestrator"
    s.config["default_model"] = "orch_1"
    s.config["subagent_provider"] = "openrouter"
    s.config["subagent_model"] = "google/gemini"

    provider, model, _key, label = _resolve_browser_model(s)
    assert (provider, model) == ("openrouter", "google/gemini")
    assert label == ""


def test_summary_target_follows_the_active_phase():
    obj = object.__new__(WorkerMixin)
    obj.current_provider = "orchestrator"
    obj.current_model_id = "orch_1"
    obj.settings = _settings()

    obj._orch_phase = "plan"
    assert obj._summarization_target() == ("opencode_go", "iceman-contributor-free")

    obj._orch_phase = "exec"
    assert obj._summarization_target() == ("opencode_go", "deepseek-v4.1-flash")


def test_context_limit_uses_the_orchestrator_coder(monkeypatch):
    captured = {}

    def fake_resolve(model_id, provider_id, **kwargs):
        captured["model_id"] = model_id
        captured["provider_id"] = provider_id
        return 1_000_000, True, "provider_api"

    monkeypatch.setattr(resource_limits, "resolve_context_limit", fake_resolve)

    obj = object.__new__(CommandsMixin)
    obj.current_provider = "orchestrator"
    obj.current_model_id = "orch_1"
    obj.settings = _settings()
    obj._orch_phase = "exec"
    obj.agent_runner = type("R", (), {"provider_id": "", "model_id": ""})()
    obj.gguf_loader = type("G", (), {"models_dir": "models"})()
    obj.workdir = "."
    obj._find_model_file = lambda _mid: ""

    assert obj._dynamic_limit() == 1_000_000
    assert captured["provider_id"] == "opencode_go"
    assert captured["model_id"] == "deepseek-v4.1-flash"


def test_handoff_preserves_plan_and_checklist():
    text = format_compacted_handoff(
        "Zrobiono X i Y.",
        last_modified_files=["src/app.py"],
        lang="pl",
        todo_list=[
            {"text": "krok 1", "done": True},
            {"text": "krok 2", "done": False},
        ],
        phase="exec",
        plan_text="1. Zrób A\n2. Zrób B",
        next_step="krok 2",
    )
    assert "Plan wykonania" in text
    assert "1. Zrób A" in text
    assert "- [x] krok 1" in text
    assert "- [ ] krok 2" in text
    assert "Następny krok:** krok 2" in text
    assert "Poprzedni stan sesji" not in text


def test_handoff_fallback_keeps_the_plan_instead_of_a_canned_sentence():
    text = format_compacted_handoff(
        "Unknown provider: orchestrator",
        lang="pl",
        todo_list=[{"text": "krok 1", "done": False}],
        phase="exec",
        plan_text="1. Zrób A",
    )
    assert "Podsumowanie modelu niedostępne" in text
    assert "1. Zrób A" in text
    assert "- [ ] krok 1" in text
    assert "Poprzedni stan sesji" not in text
    assert is_summarization_error_text("Unknown provider: orchestrator")


def test_handoff_without_plan_is_summary_first():
    text = format_compacted_handoff(
        "Krótkie podsumowanie.",
        lang="pl",
        last_modified_files=["a.py"],
    )
    assert text.startswith("### Podsumowanie dotychczasowego kontekstu")
    assert "### Plan wykonania" not in text
    assert "**Pliki:** a.py" in text


def test_warning_header_says_skipped_not_failed():
    text = render_tool_header("vision", "shot.png", is_warning=True, elapsed_str="0.1s")
    assert "[skipped]" in text.plain
    assert "[failed]" not in text.plain


def test_context_length_supports_large_windows():
    from cmdai.core.resource_limits import (
        _known_family_context_limit,
        extract_model_context_length,
    )

    # Provider metadata with a 10M window must pass through untouched.
    assert extract_model_context_length({"limit": {"context": 10_000_000}}) == 10_000_000
    assert extract_model_context_length({"context_length": 10_485_760}) == 10_485_760

    # Offline fallbacks know the 10M Llama 4 Scout window and do not cap it.
    assert _known_family_context_limit("meta-llama/Llama-4-Scout-17B-16E-Instruct") == 10_485_760
    assert _known_family_context_limit("deepseek-v4.1-flash") == 1_000_000


def test_final_body_keeps_the_full_answer():
    card = AssistantTurnCard("model", has_thinking=False)
    # A previous finalized block must not be treated as a prefix to strip from
    # the next answer; that left only the last paragraph after Done.
    card._last_finalized_text = "Poprzedni plan"
    full = "Poprzedni plan\n\nPełna odpowiedź końcowa z całym planem i opisem."
    card.update_last_body(full)

    body = card.current_body_widget
    assert body is not None
    assert getattr(body, "_raw_markdown", "") == full


def test_empty_final_body_does_not_wipe_visible_text():
    card = AssistantTurnCard("model", has_thinking=False)
    card.update_content("Widoczny tekst, który nie może zniknąć.")
    before = getattr(card.current_body_widget, "_raw_markdown", "")
    card.update_last_body("")
    after = getattr(card.current_body_widget, "_raw_markdown", "")
    assert before and after == before


def test_next_turn_does_not_carry_the_finalized_prefix():
    card = AssistantTurnCard("model", has_thinking=False)
    card.update_content("Stary plan")
    card._last_finalized_text = "Stary plan"
    card.prepare_for_next_turn()
    assert card._last_finalized_text == ""


def test_write_card_keeps_generation_start_after_clear():
    import time

    card = AssistantTurnCard("model", has_thinking=False)
    started = time.time() - 10.0
    card._tool_generation_start = started
    card.clear_generating_tool()
    assert card._tool_generation_start == started

    block = card.add_tool("write", "SceneManager.js", started_at=time.time() - 20.0)
    # The live generation start wins over the broader step start.
    assert abs(block.start_time - started) < 0.5


def test_write_card_falls_back_to_step_start():
    import time

    card = AssistantTurnCard("model", has_thinking=False)
    step_started = time.time() - 6.0
    block = card.add_tool("write", "AssetLoader.js", started_at=step_started)
    assert abs(block.start_time - step_started) < 0.5


class _FakeThinking:
    def __init__(self, text: str, elapsed: float) -> None:
        self.thinking_text = text
        self.start_time = time.time() - elapsed
        self.elapsed = elapsed
        self.removed = False
        self.finished = False

    def remove(self) -> None:
        self.removed = True

    def finish(self, elapsed=None) -> None:
        self.finished = True


class _FakeCard:
    def __init__(self, block: _FakeThinking) -> None:
        self.thinking_block = block


def test_finish_thinking_keeps_a_visible_empty_block():
    block = _FakeThinking("", 5.0)
    card = _FakeCard(block)
    AssistantTurnCard.finish_thinking(card)
    assert card.thinking_block is None
    assert block.removed is False
    assert block.finished is True


def test_finish_thinking_drops_a_spurious_empty_block():
    block = _FakeThinking("", 0.05)
    card = _FakeCard(block)
    AssistantTurnCard.finish_thinking(card)
    assert block.removed is True
    assert block.finished is False


def test_finished_empty_thinking_header_keeps_elapsed():
    from cmdai.tui.widgets.cards import ThinkingBlock

    class _Header:
        def __init__(self) -> None:
            self.text = None

        def update(self, value) -> None:
            self.text = value

    block = object.__new__(ThinkingBlock)
    block.SPINNERS = ThinkingBlock.SPINNERS
    block.thinking_text = ""
    block.elapsed = 5.0
    block.is_expanded = False
    block.is_finished = True
    block.header_widget = _Header()

    ThinkingBlock.update_header(block, live=False)
    plain = block.header_widget.text.plain
    assert "Thinking" in plain
    assert "5.0s" in plain


def test_thinking_collapses_when_finished():
    from cmdai.tui.widgets.cards import ThinkingBlock

    block = ThinkingBlock()
    block.set_expanded(True)
    block.thinking_text = "reasoning"
    block.elapsed = 5.0
    block.start_time = time.time() - 5.0
    block.finish()
    assert block.is_expanded is False


def test_thinking_user_expansion_survives_finish():
    from cmdai.tui.widgets.cards import ThinkingBlock

    block = ThinkingBlock()
    block.set_expanded(True)
    block._user_toggled = True
    block.thinking_text = "reasoning"
    block.elapsed = 5.0
    block.start_time = time.time() - 5.0
    block.finish()
    assert block.is_expanded is True


def test_start_thinking_auto_expands():
    card = AssistantTurnCard("model", has_thinking=True)
    block = card.start_thinking()
    assert block is not None
    assert block.is_expanded is True


def test_write_tool_collapses_after_success(tmp_path):
    from cmdai.tui.widgets.cards import ToolBlock

    path = tmp_path / "a.py"
    path.write_text("print(1)\nprint(2)\n", encoding="utf-8")
    block = ToolBlock("write", str(path))
    block.set_expanded(True)
    block.auto_expanded = True
    block.finish({"success": True, "path": str(path), "content": path.read_text(encoding="utf-8")})
    assert block.is_expanded is False


def test_write_tool_user_expansion_survives_finish(tmp_path):
    from cmdai.tui.widgets.cards import ToolBlock

    path = tmp_path / "a.py"
    path.write_text("print(1)\n", encoding="utf-8")
    block = ToolBlock("write", str(path))
    block.set_expanded(True)
    block.auto_expanded = True
    block._user_toggled = True
    block.finish({"success": True, "path": str(path), "content": "print(1)\n"})
    assert block.is_expanded is True


def test_summarizing_collapses_after_finish():
    from cmdai.tui.widgets.cards import ToolBlock

    block = ToolBlock("summarizing", "")
    block.set_expanded(True)
    block.auto_expanded = True
    block.finish({"success": True, "summary": "Podsumowanie."})
    assert block.is_expanded is False


def test_other_tools_are_not_auto_live():
    from cmdai.tui.widgets.cards import ToolBlock

    assert "command" not in ToolBlock.AUTO_EXPAND_TOOLS
    assert "read" not in ToolBlock.AUTO_EXPAND_TOOLS
    assert "write" in ToolBlock.AUTO_EXPAND_TOOLS
    assert "summarizing" in ToolBlock.AUTO_EXPAND_TOOLS


def test_write_card_uses_live_code_after_clear():
    card = AssistantTurnCard("model", has_thinking=False)
    card.set_generating_tool("write", "a.py", "print(1)\nprint(2)")
    assert card.live_tool_widget.is_expanded is True

    card.clear_generating_tool()
    block = card.add_tool("write", "a.py")
    assert block.is_expanded is True
    assert block.auto_expanded is True
    assert "print(1)" in getattr(block, "details_text", "")


def test_live_code_is_kept_per_target():
    card = AssistantTurnCard("model", has_thinking=False)
    card.set_generating_tool("write", "a.py", "A_CODE")
    card.set_generating_tool("write", "b.py", "B_CODE")
    card.clear_generating_tool()

    a = card.add_tool("write", "a.py")
    b = card.add_tool("write", "b.py")
    assert "A_CODE" in getattr(a, "details_text", "")
    assert "B_CODE" in getattr(b, "details_text", "")


def test_preloaded_tool_code_reaches_the_card():
    card = AssistantTurnCard("model", has_thinking=False)
    # Native tool calls often arrive only at the end; the worker preloads the
    # parsed arguments right before execute_tool().
    card.preload_tool_code("write", "README.md", "# Tytuł\n\ntreść")
    block = card.add_tool("write", "README.md")
    assert block.is_expanded is True
    assert "Tytuł" in getattr(block, "details_text", "")


def test_write_card_shows_a_placeholder_when_code_is_not_ready():
    card = AssistantTurnCard("model", has_thinking=False)
    block = card.add_tool("write", "late.py")
    assert block.is_expanded is True
    assert "(writing" in getattr(block, "details_text", "")


def test_preload_updates_an_existing_running_write_card():
    card = AssistantTurnCard("model", has_thinking=False)
    block = card.add_tool("write", "late.py")
    card.preload_tool_code("write", "late.py", "FINAL_CODE\nprint(1)")
    assert block.is_expanded is True
    assert "FINAL_CODE" in getattr(block, "details_text", "")


def test_write_stays_expanded_while_running():
    from cmdai.tui.widgets.cards import ToolBlock

    block = ToolBlock("write", "a.py")
    block.auto_expanded = True
    block.set_expanded(True)
    block.set_expanded(False)  # a refresh/dedup tries to collapse it
    assert block.is_expanded is True


def test_edit_does_not_auto_expand():
    card = AssistantTurnCard("model", has_thinking=False)
    block = card.add_tool("edit", "a.py")
    assert block.is_expanded is False


def test_edit_live_indicator_stays_collapsed():
    card = AssistantTurnCard("model", has_thinking=False)
    card.set_generating_tool("edit", "a.py", "NEW_CODE\nline2")
    assert card.live_tool_widget.is_expanded is False


def test_preloading_edit_code_does_not_expand_it():
    card = AssistantTurnCard("model", has_thinking=False)
    block = card.add_tool("edit", "a.py")
    card.preload_tool_code("edit", "a.py", "NEW_CODE\nline2")
    assert block.is_expanded is False
    assert "NEW_CODE" in getattr(block, "details_text", "")


def test_write_collapses_after_it_finishes():
    from cmdai.tui.widgets.cards import ToolBlock

    block = ToolBlock("write", "a.py")
    block.auto_expanded = True
    block.is_expanded = True
    block.finish({"success": True, "path": "a.py"})
    assert block.tool_running is False
    assert block.is_expanded is False


def test_write_live_indicator_decodes_streamed_json():
    import json

    from cmdai.tui.widgets.cards import LiveToolIndicator

    live = LiveToolIndicator()
    args = json.dumps({"path": "a.py", "content": "print(1)\nprint(2)"})
    live.update_state("write", "a.py", args, 0)
    assert live.is_expanded is True
    assert "print(1)" in live._target_code
    assert "\\n" not in live._target_code









