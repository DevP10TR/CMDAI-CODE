"""A turn in progress reaches the disk without Esc or a clean exit."""

from cmdai.core.sessions import SessionManager
from cmdai.tui.app_parts.sessions_mixin import SessionsMixin


class Holder(SessionsMixin):
    def __init__(self, manager):
        self.session_manager = manager
        self.agent_runner = None
        self.current_session_id = "session_1"
        self.current_model_id, self.current_provider = "m", "p"
        self.workdir, self.agent_mode, self.session_title = manager.project_dir, "code", ""
        self.messages = [{"role": "user", "content": "write a poem"}]
        self._transcript = [{"kind": "user", "text": "write a poem"}]
        self._active_generation_data = {}


def test_turn_in_progress_is_saved_without_touching_live_state(tmp_path):
    manager = SessionManager(str(tmp_path))
    app = Holder(manager)
    chunks = ["Roses are ", "red"]
    app._active_generation_data = {
        "session_1": {"step_chunks": chunks},
        "session_2": {
            "title": "Other work",
            "messages": [{"role": "user", "content": "other"}],
            "transcript": [{"kind": "user", "text": "other"}],
            "step_chunks": ["half an answer"],
        },
    }
    app._save_before_close()

    saved = manager.load_session("session_1")
    assert saved["messages"][-1] == {"role": "assistant", "content": "Roses are red"}
    assert manager.load_session("session_2")["messages"][-1]["content"] == "half an answer"
    assert manager.load_session("session_2")["title"] == "Other work"
    assert len(app.messages) == 1 and len(app._transcript) == 1

    chunks.append(", violets are blue")
    app._save_before_close()
    saved = manager.load_session("session_1")
    assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
    assert saved["messages"][-1]["content"].endswith("violets are blue")
