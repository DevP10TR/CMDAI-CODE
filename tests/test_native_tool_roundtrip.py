"""What the model sent in a native tool call must reach the tool unchanged."""
import json

import pytest

from cmdai.agent.runner import AgentRunner
from cmdai.agent.tool_specs import format_tool_call_as_xml
from cmdai.agent.tools import AgentContext


@pytest.fixture
def runner(tmp_path):
    ctx = AgentContext(workdir=str(tmp_path))
    ctx.mode = "auto"
    return AgentRunner(ctx=ctx)


TEXTS = ["x = 1", "    x = 1\n    y = 2", "    x\n", "\n    x\n", "\n\nx\n\n", "a\r\nb\r\n", "\r\nx", "\n", ""]


@pytest.mark.parametrize("text", TEXTS)
def test_text_arrives_exactly(runner, text):
    for name, args in (("edit", {"path": "a.py", "old": "    q\n", "new": text}),
                       ("write", {"path": "a.py", "content": text})):
        (_, got), = runner.parse_xml_tool_calls(format_tool_call_as_xml(name, args))
        assert {k: got.get(k, "") for k in args} == args


def test_edits_keep_indentation_on_disk(runner, tmp_path):
    target = tmp_path / "a.py"
    target.write_text("def f():\n    a = 1\n    b = 2\n    return a + b\n", encoding="utf-8")
    calls = [
        ("edit", {"path": "a.py", "old": "    a = 1\n", "new": "    a = 10\n"}),
        ("multi_edit", {"path": "a.py", "edits": [
            {"old": "    b = 2\n", "new": "    b = 20\n    c = 3\n"},
            {"old": "a + b", "new": "a + b + c"},
        ]}),
    ]
    for name, args in calls:
        (got_name, got), = runner.parse_xml_tool_calls(format_tool_call_as_xml(name, args))
        assert runner.execute_tool(got_name, got)["success"]
    assert target.read_text(encoding="utf-8") == "def f():\n    a = 10\n    b = 20\n    c = 3\n    return a + b + c\n"


def test_multi_edit_accepts_edits_sent_as_text(runner):
    edits = [{"old": "a", "new": "b"}]
    xml = format_tool_call_as_xml("multi_edit", {"path": "a.py", "edits": json.dumps(edits)})
    (_, got), = runner.parse_xml_tool_calls(xml)
    assert json.loads(got["edits"]) == edits


def test_text_models_may_put_tags_on_their_own_lines(runner):
    (_, got), = runner.parse_xml_tool_calls('<tool:edit path="a.py" old="    x">\n    y\n</tool:edit>')
    assert got["new"] == "    y"


def test_different_calls_in_one_reply_all_run(runner):
    calls = [("edit", {"path": "a.py", "old": "1", "new": "2"}), ("edit", {"path": "a.py", "old": "3", "new": "4"}),
             ("read", {"path": "a.py", "lines": "1-5"}), ("read", {"path": "a.py", "lines": "9-12"}),
             ("read", {"path": "a.py", "lines": "9-12"})]
    text = "\n".join(format_tool_call_as_xml(n, a) for n, a in calls)
    assert [n for n, _ in runner.parse_xml_tool_calls(text)] == ["edit", "edit", "read", "read"]
