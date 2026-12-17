"""Tests for multi-subagent single-tool spawning and distinct subagent UI blocks."""

import pytest

from cmdai.agent.runner import expand_subagent_calls
from cmdai.agent.tool_specs import TOOL_DEFINITIONS


def test_subagent_tool_spec_supports_multi_subagents_array():
    spec = next((t for t in TOOL_DEFINITIONS if t.get("name") == "subagent"), None)
    assert spec is not None
    props = spec["parameters"]["properties"]
    assert "subagents" in props
    assert props["subagents"]["type"] == "array"
    item_props = props["subagents"]["items"]["properties"]
    assert "name" in item_props
    assert "task" in item_props


def test_expand_subagent_calls_single_and_batch():
    single = expand_subagent_calls([{"name": "Core", "task": "Build models"}])
    assert len(single) == 1
    assert single[0]["role"] == "Core"
    assert single[0]["goal"] == "Build models"
    assert single[0]["background"] == "false"

    batch = expand_subagent_calls([
        {
            "background": True,
            "subagents": [
                {"name": "Core", "task": "Build core models"},
                {"name": "Adapters", "task": "Build adapters"},
                {"name": "Visibility", "task": "Build visibility", "background": False},
            ],
        }
    ])
    assert len(batch) == 3
    assert [b["role"] for b in batch] == ["Core", "Adapters", "Visibility"]
    assert [b["goal"] for b in batch] == ["Build core models", "Build adapters", "Build visibility"]
    assert [b["background"] for b in batch] == ["true", "true", "false"]


@pytest.mark.asyncio
async def test_add_tool_does_not_overwrite_running_subagent_block():
    """Creating a second subagent while the first is running/backgrounded must create a new block."""
    from textual.app import App, ComposeResult

    from cmdai.tui.widgets.cards import AssistantTurnCard

    class _TestApp(App):
        def compose(self) -> ComposeResult:
            yield AssistantTurnCard("test-model", id="card")

    app = _TestApp()
    async with app.run_test() as pilot:
        card = app.query_one("#card", AssistantTurnCard)
        core_blk = card.add_tool("subagent", "starting", allow_concurrent=True)
        core_blk.subagent_id = "subagent_1_0_1"
        core_blk.subagent_role = "Core"
        core_blk.is_backgrounded = True

        engine_blk = card.add_tool("subagent", "starting", allow_concurrent=True)
        engine_blk.subagent_id = "subagent_1_1_1"
        engine_blk.subagent_role = "Engine"

        await pilot.pause()

        assert core_blk is not engine_blk
        assert core_blk.subagent_role == "Core"
        assert core_blk.subagent_id == "subagent_1_0_1"
        assert engine_blk.subagent_role == "Engine"
        assert engine_blk.subagent_id == "subagent_1_1_1"
        assert len(card.tool_blocks) == 2


def test_format_subagent_activity_short_labels():
    from cmdai.tui.widgets.cards import _format_subagent_activity

    assert _format_subagent_activity("thinking") == "Thinking"
    assert _format_subagent_activity("Thinking …") == "Thinking"
    assert _format_subagent_activity("starting") == "Thinking"
    assert _format_subagent_activity("read src/app.py") == "Reading"
    assert _format_subagent_activity("write showlimits/models.py") == "Writing"
    assert _format_subagent_activity("edit main.py") == "Editing"
    assert _format_subagent_activity("command pytest -q") == "Running"
    assert _format_subagent_activity("grep pattern") == "Searching"
    assert _format_subagent_activity("ls .") == "Listing"
    assert _format_subagent_activity("web https://example.com") == "Fetching"


def test_format_tool_call_as_xml_expands_multi_subagents():
    from cmdai.agent.runner import AgentRunner
    from cmdai.agent.tool_specs import format_tool_call_as_xml
    from cmdai.agent.tools import AgentContext

    xml = format_tool_call_as_xml(
        "subagent",
        {
            "background": True,
            "worktree": False,
            "subagents": [
                {"name": "Core", "system": "Build core", "task": "Create models.py"},
                {"name": "Adapters", "task": "Create adapters"},
                {"name": "UI", "task": "Create UI", "background": False},
            ],
        },
    )

    runner = AgentRunner(AgentContext(workdir="."))
    calls = runner.parse_xml_tool_calls(xml)
    assert len(calls) == 3
    assert [c[0] for c in calls] == ["subagent", "subagent", "subagent"]
    assert [c[1]["name"] for c in calls] == ["Core", "Adapters", "UI"]
    assert [c[1]["goal"] for c in calls] == ["Create models.py", "Create adapters", "Create UI"]
    assert [c[1].get("background") for c in calls] == ["true", "true", None]
    assert [c[1].get("worktree") for c in calls] == ["false", "false", "false"]


@pytest.mark.asyncio
async def test_waiting_subagents_footer_shows_live_active_count():
    from textual.app import App, ComposeResult

    from cmdai.tui.widgets.cards import AssistantTurnCard

    class _TestApp(App):
        def compose(self) -> ComposeResult:
            yield AssistantTurnCard("test-model", id="card")

    app = _TestApp()
    async with app.run_test() as pilot:
        card = app.query_one("#card", AssistantTurnCard)
        b1 = card.add_tool("subagent", "starting", allow_concurrent=True)
        b1.subagent_role = "Architect"
        b2 = card.add_tool("subagent", "starting", allow_concurrent=True)
        b2.subagent_role = "Store"

        card.finish(1.0, 100, 10.0)
        await pilot.pause()
        assert str(card.footer_widget.render()) == "⌬  2 subagents · waiting for results"

        b1.tool_running = False
        card.maybe_finish_after_subagent()
        await pilot.pause()
        assert str(card.footer_widget.render()) == "⌬  1 subagent · waiting for results"



