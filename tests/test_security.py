"""Protection of the local servers, keys, downloads, updates and the CI workflows."""

import http.client
import json
import re
import subprocess
from pathlib import Path

import pytest
from conftest import WEB_TOKEN, web_client

from cmdai.core import oauth, secret_store, tunnel, updater
from cmdai.core.server import BackgroundHTTPServer
from cmdai.core.settings import SettingsManager

ROOT = Path(__file__).resolve().parents[1]


# ── local servers ──────────────────────────────────────────────────────────


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    return web_client(app_root=tmp_path, workdir=tmp_path)


def test_bridge_answers_only_with_the_token(bridge):
    assert bridge.get("/api/fs/dirs").status_code == 200
    for bad in ("", "wrong", WEB_TOKEN + "x"):
        for path in ("/api/bootstrap", "/api/terminal/run", "/", "/docs", "/openapi.json"):
            assert bridge.get(path, headers={"X-CMDAI-Token": bad}).status_code == 401


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": "http://127.0.0.1:1"},
    {"Host": "evil.example"}, {"Host": "127.0.0.1.evil.example:7860"},
])
def test_bridge_refuses_foreign_pages_even_with_the_token(bridge, headers):
    reply = bridge.get("/api/fs/dirs", headers=headers)
    assert reply.status_code == 403
    assert not any(h.lower().startswith("access-control") for h in reply.headers)


def test_bridge_cannot_be_built_without_a_token(tmp_path):
    from cmdai.desktop_bridge.server import create_app

    with pytest.raises(TypeError):
        create_app(app_root=tmp_path, workdir=tmp_path)
    with pytest.raises(ValueError):
        create_app(app_root=tmp_path, workdir=tmp_path, auth_token="")


@pytest.fixture
def api_server(tmp_path):
    srv = BackgroundHTTPServer(port=0, workdir=str(tmp_path))
    assert srv.start()
    yield srv
    srv.stop()


def _ask(srv, path, method="GET", **headers):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    conn.request(method, path, headers={k.replace("_", "-"): v for k, v in headers.items()})
    reply = conn.getresponse()
    reply.read()
    conn.close()
    return reply


def test_every_endpoint_of_the_api_server_needs_the_token(api_server):
    paths = ("/", "/api/version", "/api/tags", "/api/v1/health", "/api/v1/sessions", "/api/live/state", "/nope")
    for path in paths:  # nothing enabled yet: closed, also for an empty token
        assert _ask(api_server, path).status == 401
    token = api_server.enable_api()
    for path in paths:
        assert _ask(api_server, path).status == 401
        assert _ask(api_server, path, X_CMDAI_Token="wrong").status == 401
    assert _ask(api_server, "/api/v1/run", "POST").status == 401
    assert _ask(api_server, "/api/v1/health", X_CMDAI_Token=token).status == 200
    ok = _ask(api_server, "/api/v1/health", Authorization=f"Bearer {token}")
    assert ok.status == 200 and ok.getheader("Access-Control-Allow-Origin") is None
    assert _ask(api_server, "/api/v1/health", X_CMDAI_Token=token, Origin="https://evil.example").status == 403
    assert _ask(api_server, "/api/v1/health", X_CMDAI_Token=token, Host="evil.example").status == 403


def test_a_live_link_does_not_open_the_rest(api_server):
    token = api_server.enable_spectate()
    assert _ask(api_server, "/api/live/state", X_CMDAI_Token=token).status == 200
    assert _ask(api_server, "/api/remote/state", X_CMDAI_Token=token).status == 401


def test_sdk_sends_the_token(api_server, monkeypatch):
    from cmdai.sdk import CMDAIClient

    token = api_server.enable_api("my-token")
    url = f"http://127.0.0.1:{api_server.port}"
    assert CMDAIClient(base_url=url, token=token).health()["ok"]
    monkeypatch.setenv("CMDAI_SERVER_TOKEN", token)
    assert CMDAIClient(base_url=url).health()["ok"]


# ── keys ───────────────────────────────────────────────────────────────────


@pytest.fixture
def keys(tmp_path, monkeypatch):
    """A settings folder with a plain-text key, and nothing else of this computer in reach."""
    for name in ("OPENAI_API_KEY", "OPENAI_KEY", "MISTRAL_API_KEY", "MISTRAL_KEY"):
        monkeypatch.delenv(name, raising=False)
    shared, peer = tmp_path / "shared.json", tmp_path / "peer.json"
    monkeypatch.setattr(SettingsManager, "_SHARED_STORE_PATH", str(shared))
    monkeypatch.setattr(SettingsManager, "_peer_config_paths", lambda self, hint=None: [str(peer)] if peer.exists() else [])
    monkeypatch.setenv("CMDAI_KEY_MIGRATION", "on")
    (tmp_path / "config.json").write_text(json.dumps(
        {"api_keys": {"openai": "sk-own"}, "settings": {"use_system_keyring": False}}))
    shared.write_text(json.dumps({"api_keys": {"openai": "sk-own"}, "provider_urls": {"x": "http://x"}}))
    return tmp_path


def _texts(folder):
    return (folder / "config.json").read_text() + (folder / "shared.json").read_text()


def test_keys_move_to_the_password_store(keys, fake_keyring):
    (keys / "peer.json").write_text(json.dumps({"api_keys": {"mistral": "sk-peer"}}))
    s = SettingsManager(str(keys))
    s.migrate_api_keys()
    assert "sk-" not in _texts(keys) and s.config["api_keys"] == {}
    assert json.loads((keys / "shared.json").read_text())["provider_urls"] == {"x": "http://x"}
    again = SettingsManager(str(keys))
    assert again.get_api_key("openai") == "sk-own" and again.get_api_key("mistral") == "sk-peer"
    assert again.get_api_key_source("openai") == "keyring"
    # The other copy of the program keeps its file, and the user is told about it.
    assert "sk-peer" in (keys / "peer.json").read_text()
    assert again.plain_text_key_files() == [str(keys / "peer.json")]
    assert "peer.json" in again.key_storage_warning()
    # Deleting a key works, although the other copy still has it.
    again.set_api_key("mistral", "")
    assert SettingsManager(str(keys)).get_api_key("mistral") == ""


@pytest.mark.parametrize("fault", ["raises", "forgets"])
def test_plain_text_stays_until_the_key_is_really_stored(keys, fake_keyring, monkeypatch, fault):
    def broken(self, service, username, password):
        if fault == "raises":
            raise RuntimeError("locked")

    monkeypatch.setattr(type(fake_keyring), "set_password", broken)
    s = SettingsManager(str(keys))
    s.migrate_api_keys()
    assert "sk-own" in (keys / "config.json").read_text()
    assert SettingsManager(str(keys)).get_api_key("openai") == "sk-own"
    monkeypatch.undo()


def test_a_different_stored_key_is_not_lost(keys, fake_keyring):
    secret_store.store("openai", "sk-stored")
    s = SettingsManager(str(keys))
    s.migrate_api_keys()
    assert s.get_api_key("openai") == "sk-stored"
    assert "sk-own" in (keys / "config.json").read_text() and s.key_storage_warning()


def test_without_a_password_store_the_file_is_private(keys, monkeypatch):
    closed = []
    real = secret_store.restrict_to_owner
    monkeypatch.setattr(secret_store, "restrict_to_owner", lambda p: closed.append(p) or real(p))
    s = SettingsManager(str(keys))
    s.migrate_api_keys()
    assert s.set_api_key("mistral", "sk-new")
    assert SettingsManager(str(keys)).get_api_key("mistral") == "sk-new"
    assert closed and "no system password store" in s.key_storage_warning()


def test_new_keys_and_oauth_tokens_skip_the_files(keys, fake_keyring):
    s = SettingsManager(str(keys))
    s.migrate_api_keys()
    assert s.set_api_key("openai", "sk-changed")
    assert "sk-" not in _texts(keys) and s.get_api_key("openai") == "sk-changed"

    store = keys / "oauth.json"
    store.write_text(json.dumps({"accounts": [
        {"id": "a1", "provider": "openrouter_oauth", "label": "x", "access_token": "tok-old"}]}))
    mgr = oauth.OAuthManager(str(store))
    acc = mgr.add_account("openrouter_oauth", access_token="tok-new", refresh_token="tok-ref")
    assert "tok-" not in store.read_text()
    again = oauth.OAuthManager(str(store))
    assert again.get_token_for_provider("a1") == "tok-old"
    assert (again.get_account(acc.id).access_token, again.get_account(acc.id).refresh_token) == ("tok-new", "tok-ref")
    again.remove_account(acc.id)
    assert not any(acc.id in name for _service, name in fake_keyring.data)


# ── Copilot, cloudflared ───────────────────────────────────────────────────


def test_copilot_needs_its_own_client_id(bridge, monkeypatch):
    assert "Iv1." not in (ROOT / "src/cmdai/core/oauth.py").read_text(encoding="utf-8")
    spec = oauth.OAUTH_PROVIDER_SPECS["github_copilot"]
    listed = lambda: [p["id"] for p in bridge.get("/api/oauth/accounts").json()["providers"]]
    monkeypatch.setitem(spec, "client_id", "")
    assert "github_copilot" not in listed() and "openrouter_oauth" in listed()
    assert bridge.post("/api/oauth/connect", json={"provider": "github_copilot"}).status_code == 404
    monkeypatch.setitem(spec, "client_id", "mine")
    assert "github_copilot" in listed()


class _Download:
    def __init__(self, data):
        self.data, self.headers = data, {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self, _size):
        data, self.data = self.data, b""
        return data


def test_cloudflared_with_a_wrong_checksum_is_deleted(tmp_path, monkeypatch):
    import hashlib

    target = tmp_path / "bin" / "cloudflared.exe"
    monkeypatch.setattr(tunnel, "get_local_cloudflared_path", lambda: str(target))
    monkeypatch.setattr(tunnel.sys, "platform", "win32")
    monkeypatch.setattr(tunnel.shutil, "which", lambda _name: None)
    monkeypatch.setattr(tunnel.urllib.request, "urlopen", lambda *a, **k: _Download(b"tampered"))
    ok, detail = tunnel.install_cloudflared()
    assert not ok and "checksum" in detail and list(target.parent.iterdir()) == []
    target.write_bytes(b"an older copy")
    assert tunnel.find_cloudflared() is None
    monkeypatch.setattr(tunnel, "CLOUDFLARED_WIN_SHA256", hashlib.sha256(b"tampered").hexdigest())
    assert tunnel.install_cloudflared()[0] and tunnel.find_cloudflared() == str(target)
    assert "latest" not in tunnel.CLOUDFLARED_WIN_URL and tunnel.CLOUDFLARED_VERSION in tunnel.CLOUDFLARED_WIN_URL


# ── updates ────────────────────────────────────────────────────────────────


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    origin, app = tmp_path / "origin", tmp_path / "app"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")

    def publish(text):
        (origin / "cmdai.py").write_text(text)
        _git(origin, "add", ".")
        _git(origin, "commit", "-qm", text)

    publish("v1")
    _git(tmp_path, "clone", "-q", str(origin), str(app))
    monkeypatch.setattr(updater, "resolve_app_root", lambda root=None: str(app))
    monkeypatch.setattr(updater, "_ensure_safe_directory", lambda root: None)
    monkeypatch.setattr(updater, "_display_version", lambda root, mod: "v1.0.0")
    monkeypatch.setattr("cmdai.core.releases.get_releases", lambda refresh=True: ([], "test"))
    return app, publish


def test_update_without_consent_installs_nothing(checkout, monkeypatch, capsys):
    app, publish = checkout
    publish("second \x1b[31mchange")
    assert updater.run_cli_update(str(app)) == 1  # no terminal, no --yes
    out = capsys.readouterr().out
    assert "second" in out and "\x1b[31m" not in out and "--yes" in out
    monkeypatch.setattr(updater.sys, "stdin", type("Tty", (), {"isatty": lambda self: True})())
    for answer in ("", "n", "x"):
        monkeypatch.setattr("builtins.input", lambda _q, a=answer: a)
        assert updater.run_cli_update(str(app)) == 0
    assert (app / "cmdai.py").read_text() == "v1"
    monkeypatch.setattr("builtins.input", lambda _q: "y")
    assert updater.run_cli_update(str(app)) == 0
    assert (app / "cmdai.py").read_text().startswith("second")


@pytest.mark.parametrize("components", [None, ["cli"]])
def test_update_installs_the_approved_commit_not_a_newer_one(checkout, components):
    app, publish = checkout
    publish("seen")
    offer = updater.check_update(str(app), components=components)
    assert [i.changes for i in offer.items] == [["seen"]]
    publish("slipped in later")
    _git(app, "fetch", "-q")
    assert updater.run_update(str(app), components=components, offer=offer).ok
    assert (app / "cmdai.py").read_text() == "seen"


def test_update_of_a_zip_install_keeps_local_edits_in_a_stash(checkout, tmp_path):
    app, publish = checkout
    publish("v2")
    origin = _git(app, "remote", "get-url", "origin")
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path / "zip")], check=True)
    zipped = tmp_path / "zip"
    (zipped / "cmdai.py").write_text("v1 with my edit")
    (zipped / "config.json").write_text("mine")
    _git(zipped, "remote", "add", "origin", origin)
    _git(zipped, "fetch", "-q", "origin", "main")
    rev = _git(zipped, "rev-parse", "origin/main")
    assert updater._move_to(str(zipped), rev)[0] == "OK"
    assert (zipped / "cmdai.py").read_text() == "v2" and (zipped / "config.json").read_text() == "mine"
    assert "my edit" in _git(zipped, "stash", "show", "-p")


def test_a_zip_copy_updates_itself_not_another_folder(tmp_path, monkeypatch):
    zipped, other = tmp_path / "zip", tmp_path / "CMDAI-CODE"
    (other / ".git").mkdir(parents=True)
    zipped.mkdir()
    (zipped / "cmdai.py").write_text("x")
    monkeypatch.setenv("CMDAI_CODE_ROOT", str(other))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert updater.resolve_app_root(str(zipped)) == str(zipped)


def test_web_update_needs_the_offer_that_was_shown(bridge, monkeypatch):
    offer = updater.UpdateOffer("v1", "v2", [updater.UpdateItem("cli", "CLI", "main", "a" * 40, ["x"], 1)])
    ran = []
    monkeypatch.setattr(updater, "check_update", lambda *a, **k: offer)
    monkeypatch.setattr(updater, "run_update", lambda *a, **k: ran.append(k["offer"]) or updater.UpdateResult(ok=True))
    run = lambda approve: bridge.post("/api/update/run", json={"approve": approve}).status_code
    assert run(offer.approved) == 409
    shown = bridge.get("/api/update/check").json()
    assert shown["available"] and run({"cli": "b" * 40}) == 409 and not ran
    shown = bridge.get("/api/update/check").json()
    assert run(shown["approve"]) == 200 and ran == [offer]


# ── workflows, dependencies ────────────────────────────────────────────────


def test_workflows_pin_actions_and_keep_untrusted_text_out_of_scripts():
    files = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        for used in re.findall(r"uses:\s*(\S+)", text):
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", used), used
        # Every `run:` script: no expression may be pasted into it.
        for block in re.findall(r"run:\s*(\|\s*\n(?:[ ]{10,}.*\n?)+|.*)", text):
            assert "${{" not in block, block
        assert "\npermissions:\n  contents: read\n" in text
    assistant = (ROOT / ".github/workflows/cmdai-code-assistant.yml").read_text(encoding="utf-8")
    # The bot stays off until the owner turns it on in the repository settings.
    assert assistant.count("vars.CMDAI_BOT_ENABLED == 'true'") == assistant.count("runs-on:") == 2
    assert '["OWNER", "MEMBER", "COLLABORATOR"]' in assistant and "author_association" in assistant


def test_locked_dependencies_have_versions_and_checksums():
    for name in ("requirements.lock", "requirements-voice.lock"):
        text = (ROOT / name).read_text(encoding="utf-8")
        entries = re.split(r"\n(?=[a-z0-9])", re.sub(r"^#.*\n", "", text, flags=re.M))
        for entry in filter(str.strip, entries):
            assert "==" in entry.split("\n")[0] and "--hash=sha256:" in entry, entry[:80]


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="PATH in the registry")
def test_starting_the_app_never_changes_path(tmp_path, monkeypatch):
    from cmdai.core import launcher

    changed = []
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(launcher, "_ensure_windows_user_path_contains", lambda p: changed.append(p) or True)
    assert launcher.install_global_launcher(silent=True) is False
    assert changed == [] and list(tmp_path.iterdir()) == []
