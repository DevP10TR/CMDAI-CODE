"""Make the package importable without the root ``cmdai.py`` shadowing it."""

import os
import sys

import pytest

# Before anything imports the app, and inherited by the processes tests start:
# keep the user's real keys and the system password store out of the tests.
os.environ["CMDAI_KEY_MIGRATION"] = "off"
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, "src")
if _SRC in sys.path:
    sys.path.remove(_SRC)
sys.path.insert(0, _SRC)

# The automations are an optional part; without it there is nothing to test.
_PART = os.path.join(_ROOT, "automations")
_HAS_PART = os.path.isfile(os.path.join(_PART, "cmdai_automations", "__init__.py"))
if _HAS_PART:
    sys.path.insert(1, _PART)


@pytest.fixture(autouse=True)
def _isolate_cmdai_sessions(tmp_path, monkeypatch):
    monkeypatch.setenv("CMDAI_SESSIONS_DIR", str(tmp_path / "cmdai_sessions"))
    monkeypatch.setenv("CMDAI_AUTOMATIONS_DIR", str(tmp_path / "cmdai_automations"))
    # Never look at or touch the real Windows Task Scheduler.
    if _HAS_PART:
        from cmdai_automations import background
        monkeypatch.setattr(background, "_schtasks", lambda *args: __import__("subprocess").CompletedProcess(args, 1, b"", b""))
        monkeypatch.setattr(background, "_known", None)
        monkeypatch.setattr(background, "show_message", lambda title, text: False)
    # The file shared by all copies of the program, and the copies themselves:
    # a test that saves settings would write the user's keys there.
    from cmdai.core.settings import SettingsManager

    monkeypatch.setattr(SettingsManager, "_SHARED_STORE_PATH", str(tmp_path / "cmdai_shared.json"))
    monkeypatch.setattr(SettingsManager, "_peer_config_paths", lambda self, cfg_hint=None: [])
    # Nor may a test that starts the whole program save over the user's own settings.
    save = SettingsManager.save_config
    own = os.path.normcase(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json"))

    def save_elsewhere(self, *args, **kwargs):
        return os.path.normcase(os.path.abspath(self.config_path)) == own or save(self, *args, **kwargs)

    monkeypatch.setattr(SettingsManager, "save_config", save_elsewhere)


WEB_TOKEN = "test-token"


def web_client(**app_args):
    """A signed-in client of the web UI backend."""
    from fastapi.testclient import TestClient

    from cmdai.desktop_bridge.server import create_app

    return TestClient(
        create_app(**app_args, auth_token=WEB_TOKEN),
        base_url="http://127.0.0.1:7860",
        headers={"X-CMDAI-Token": WEB_TOKEN},
    )


@pytest.fixture
def fake_keyring():
    """An in-memory password store; `.data` is what it holds."""
    import keyring
    from keyring.backend import KeyringBackend
    from keyring.errors import PasswordDeleteError

    class Memory(KeyringBackend):
        priority = 1

        def __init__(self):
            super().__init__()
            self.data = {}

        def get_password(self, service, username):
            return self.data.get((service, username))

        def set_password(self, service, username, password):
            self.data[(service, username)] = password

        def delete_password(self, service, username):
            if self.data.pop((service, username), None) is None:
                raise PasswordDeleteError(username)

    before = keyring.get_keyring()
    backend = Memory()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(before)
