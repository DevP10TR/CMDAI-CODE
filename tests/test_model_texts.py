"""Everything the app tells the model is in English and is not taken for the user's words."""
import re
from types import SimpleNamespace

import pytest

from cmdai.agent.runner import get_agent_system_prompt, has_open_steps
from cmdai.agent.tool_specs import TOOL_DEFINITIONS
from cmdai.core import nudges
from cmdai.core.environment import environment_block
from cmdai.core.resource_limits import build_summarization_payload
from cmdai.core.sessions import is_user_prompt_message
from cmdai.tui.widgets.helpers import INTERNAL_NUDGE_PREFIXES

POLISH = re.compile(r"[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]")
NUDGES = {k: v for k, v in vars(nudges).items() if k.isupper()}


@pytest.mark.parametrize("mode", ["auto", "code", "plan", "side"])
@pytest.mark.parametrize("native", [True, False])
def test_instructions_are_english(tmp_path, mode, native):
    assert not POLISH.search(get_agent_system_prompt(str(tmp_path), mode, native_tools=native))


def test_other_texts_are_english():
    assert not POLISH.search(repr([NUDGES, TOOL_DEFINITIONS]))


@pytest.mark.parametrize("text", [v for v in NUDGES.values() if v.startswith("[")])
def test_app_messages_are_not_shown_as_the_users(text):
    assert not is_user_prompt_message({"role": "user", "content": text})
    assert text.startswith(INTERNAL_NUDGE_PREFIXES)
    assert re.fullmatch(r"\[System:[^\]]*\]", text)


def test_the_summary_keeps_open_questions_and_names_no_language():
    payload = build_summarization_payload([{"role": "user", "content": "popraw ten plik i zobacz jak to jest"}])
    text = payload[0]["content"]
    assert "still unanswered" in text and "committed or pushed" in text
    assert "Polish" not in repr(payload) and not POLISH.search(text)


@pytest.mark.parametrize("mode", ["auto", "code", "plan", "side"])
@pytest.mark.parametrize("native", [True, False])
def test_instructions_leave_out_what_the_model_does_not_need(tmp_path, mode, native):
    text = get_agent_system_prompt(str(tmp_path), mode, native_tools=native)
    for gone in ("user's language", "short and clear", "existing tests", "checks every file", "Do not ask"):
        assert gone not in text
    assert "Git repository: no" in text and str(tmp_path) in text
    assert ("ask" in re.findall(r"`(\w+)`", text)) == (mode != "side")


@pytest.mark.parametrize("mode", ["auto", "code", "plan", "side"])
def test_the_one_introduction_is_always_first_and_the_users_rules_follow(tmp_path, mode):
    (tmp_path / "AGENTS.md").write_text("Always use tabs here.", encoding="utf-8")
    text = get_agent_system_prompt(str(tmp_path), mode, native_tools=True)
    assert text.startswith("You are CMDAI CODE, a coding agent working in the user's project.\n\n")
    assert text.count("You are CMDAI CODE") == 1
    assert "Always use tabs here." in text


def test_mcp_and_checklist_lines_appear_only_when_needed(tmp_path):
    plain = get_agent_system_prompt(str(tmp_path), "auto", native_tools=True)
    assert "MCP servers" not in plain and "Work through the checklist" not in plain
    full = get_agent_system_prompt(
        str(tmp_path), "auto", native_tools=True, mcp_servers=["github"], checklist=True, can_ask=False)
    assert 'MCP servers (github): `<tool:mcp open server="NAME" />`' in full
    assert 'todo(action="done", index="N")' in full and "`ask`" not in full
    ctx = SimpleNamespace(todo_list=[{"text": "a", "done": True}])
    assert not has_open_steps(ctx)
    ctx.todo_list.append({"text": "b", "done": False})
    assert has_open_steps(ctx)


def test_environment_is_stable_within_a_session(tmp_path):
    first = environment_block(str(tmp_path), "env-test")
    (tmp_path / ".git").mkdir()
    assert environment_block(str(tmp_path), "env-test") == first
    assert "Git repository: yes." in environment_block(str(tmp_path))
    assert f"no, but the parent folder `{tmp_path}` is one" in environment_block(str(tmp_path / "sub"))
    assert "python 3." in first
