import json
from cmdai import CMDAIClient, TextDelta, TurnComplete, run_prompt, stream_prompt
from cmdai import cli
from cmdai.core.ci_review import run_ci_review
from cmdai.core.headless import run_headless


def test_cli_help_tokens_and_bare_words():
    assert "-help" in cli._HELP_TOKENS
    assert "--help" in cli._HELP_TOKENS
    words = cli._bare_words(["--workdir", "E:\\proj", "--format", "json", "code", "run", "hello"])
    assert words == ["code", "run", "hello"]


def test_headless_allowed_and_disallowed_tools(tmp_path):
    calls = {"n": 0}

    def fake_completion(prov, mod, msgs):
        calls["n"] += 1
        if calls["n"] == 1:
            return '<tool:write path="blocked.txt" content="nope" />', ""
        return "Done safely.", ""

    res = run_headless(
        prompt="Try writing",
        workdir=str(tmp_path),
        allowed_tools=["read", "ls"],
        completion_fn=fake_completion,
    )
    assert res["ok"] is True
    assert not (tmp_path / "blocked.txt").exists()
    assert res["tool_calls"][0]["tool"] == "write"
    assert res["tool_calls"][0]["ok"] is False


def test_headless_json_schema_validation(tmp_path):
    calls = {"n": 0}

    def fake_completion(prov, mod, msgs):
        calls["n"] += 1
        if calls["n"] == 1:
            return "not json", ""
        return '```json\n{"status": "ok", "count": 2}\n```', ""

    res = run_headless(
        prompt="Return status",
        workdir=str(tmp_path),
        json_schema={"type": "object", "required": ["status", "count"]},
        max_turns=3,
        completion_fn=fake_completion,
    )
    assert res["ok"] is True
    assert res["structured_output"] == {"status": "ok", "count": 2}


def test_headless_budget_exceeded(tmp_path):
    calls = {"n": 0}

    def fake_completion(prov, mod, msgs):
        calls["n"] += 1
        return '<tool:ls path="." />', ""

    res = run_headless(
        prompt="Loop",
        workdir=str(tmp_path),
        max_turns=5,
        max_budget_usd=0.000001,
        completion_fn=fake_completion,
    )
    assert res["ok"] is False
    assert res["budget_exceeded"] is True


def test_sdk_run_and_stream(tmp_path):
    def fake_completion(prov, mod, msgs):
        return "SDK works!", ""

    res = run_prompt("Hi", workdir=str(tmp_path), completion_fn=fake_completion)
    assert isinstance(res, TurnComplete)
    assert res.ok is True
    assert res.response == "SDK works!"

    events = list(stream_prompt("Hi", workdir=str(tmp_path), completion_fn=fake_completion))
    assert any(isinstance(e, TurnComplete) and e.response == "SDK works!" for e in events)


def test_ci_review_empty_diff(tmp_path, monkeypatch):
    monkeypatch.setattr("cmdai.core.ci_review.collect_pr_diff", lambda workdir=".", base_ref="origin/main": "")
    res = run_ci_review(workdir=str(tmp_path))
    assert res["ok"] is True
    assert res["diff_empty"] is True
