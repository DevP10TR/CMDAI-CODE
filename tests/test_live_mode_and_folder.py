"""Two crashes: text before a tool call in the live terminal, and the automations folder button."""
import os

import pytest

from cmdai.core import tiny_cli
from cmdai.tui.modals import settings as settings_modal


def test_text_before_a_tool_call_is_shown_in_live_mode(tmp_path, monkeypatch):
    replies = ['Reading the file.\n<tool:ls path="." />', "Done."]

    def step(*args, on_token=None, **kwargs):
        text = replies.pop(0)
        for part in text.splitlines(keepends=True):
            on_token(part)
        return text, "", {}

    monkeypatch.setattr(tiny_cli, "call_model_step", step)
    session = tiny_cli.TinySession(workdir=str(tmp_path))
    answer = session.run_turn("look", on_live_stream=lambda t: None, on_live_tool=lambda t: None,
                              emit_scrollback=lambda r: None)
    assert answer == "Done." and not replies
    prose = [e["text"] for e in session.transcript_events if e.get("kind") == "prose"]
    assert prose == ["Reading the file.", "Done."]


@pytest.mark.skipif(os.name != "nt", reason="the button opens Explorer")
def test_the_automations_folder_opens(tmp_path, monkeypatch):
    opened, folder = [], str(tmp_path / "automations")
    monkeypatch.setattr(os, "startfile", opened.append)

    class Modal:
        _automations_ready = staticmethod(lambda: True)
        _automations_folder = staticmethod(lambda: folder)

    owner = next(c for c in vars(settings_modal).values() if hasattr(c, "_act_automations_folder"))
    owner._act_automations_folder(Modal())
    assert opened == [folder] and os.path.isdir(folder)
