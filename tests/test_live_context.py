from cmdai.core import session_runtime
from cmdai.core.session_runtime import SessionRuntime


def test_context_grows_after_each_step(tmp_path, monkeypatch):
    (tmp_path / "big.txt").write_text("some words here\n" * 400, encoding="utf-8")
    replies = iter(['<tool:read path="big.txt" />', "Done."])
    monkeypatch.setattr(session_runtime, "stream_chat_completion", lambda **_: (next(replies), ""))
    seen = []
    runtime = SessionRuntime(workdir=str(tmp_path), provider="openai", model="x", mode="auto")
    assert runtime.run_turn("Read big.txt", on_context=seen.append) == "Done."
    assert len(seen) == 2
    assert seen[1] > seen[0] + 500
