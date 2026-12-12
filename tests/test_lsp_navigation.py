from pathlib import Path
from unittest.mock import patch

from cmdai.agent import lsp_client


def test_multilang_extension_mapping():
    assert lsp_client._EXT_TO_LANG[".rs"] == ("rust", "rust")
    assert lsp_client._EXT_TO_LANG[".go"] == ("go", "go")
    assert lsp_client._EXT_TO_LANG[".cpp"] == ("cpp", "cpp")
    assert lsp_client._EXT_TO_LANG[".java"] == ("java", "java")
    assert lsp_client._EXT_TO_LANG[".cs"] == ("csharp", "csharp")
    assert lsp_client._EXT_TO_LANG[".php"] == ("php", "php")
    assert lsp_client._EXT_TO_LANG[".rb"] == ("ruby", "ruby")


def test_detect_lsp_command_respects_config_override():
    class FakeSettings:
        config = {"lsp": {"servers": {"rust": "custom-rust-lsp --stdio"}}}

    with patch("cmdai.core.settings.get_settings", return_value=FakeSettings()), \
         patch("cmdai.agent.lsp_client.shutil.which", side_effect=lambda name: "/usr/bin/" + name if name == "custom-rust-lsp" else None):
        cmd = lsp_client._detect_lsp_command("rust")
        assert cmd == ["custom-rust-lsp", "--stdio"]


def test_lsp_navigation_methods(tmp_path):
    target = tmp_path / "demo.py"
    target.write_text("def greet():\n    return 1\n", encoding="utf-8")

    client = lsp_client.PersistentLSPClient(["pyright-langserver", "--stdio"], str(tmp_path), "python")
    client.start = lambda: True
    client._sync_file = lambda fp, lang: target.as_uri()

    def fake_request(method, params, timeout=2.5):
        if method == "textDocument/definition":
            return [{"uri": target.as_uri(), "range": {"start": {"line": 0, "character": 4}}}]
        if method == "textDocument/references":
            return [{"uri": target.as_uri(), "range": {"start": {"line": 1, "character": 11}}}]
        if method == "textDocument/hover":
            return {"contents": {"kind": "markdown", "value": "def greet() -> int"}}
        if method == "workspace/symbol":
            return [{"name": "greet", "kind": 12, "location": {"uri": target.as_uri(), "range": {"start": {"line": 0, "character": 4}}}}]
        return None

    client._request = fake_request

    defs = client.get_definition(str(target), "python", 1, 5)
    assert defs == [{"filepath": "demo.py", "line": 1, "character": 5}]

    refs = client.get_references(str(target), "python", 1, 5)
    assert refs == [{"filepath": "demo.py", "line": 2, "character": 12}]

    hover = client.get_hover(str(target), "python", 1, 5)
    assert "def greet() -> int" in hover

    ws_syms = client.get_workspace_symbols("greet")
    assert len(ws_syms) == 1
    assert ws_syms[0]["name"] == "greet"
    assert ws_syms[0]["source"] == "lsp"


def test_find_references_fallback_to_regex(tmp_path):
    f = tmp_path / "sample.go"
    f.write_text("package main\nfunc hello() {}\nfunc main() { hello() }\n", encoding="utf-8")
    refs = lsp_client.find_references("hello", workdir=str(tmp_path), limit=10)
    assert len(refs) == 2
    assert refs[0]["filepath"] == "sample.go"
