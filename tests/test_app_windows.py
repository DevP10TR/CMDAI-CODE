"""The windows the app opens in a web browser: one look, one theme, nothing cut off."""

import json
import pathlib
import re
import urllib.request

import pytest

from cmdai.browser import engine, viewer
from cmdai.core import screenshot_viewer, window_style
from cmdai.core.exporter import _format_markdown_simple, render_session_html

WEB_CSS = pathlib.Path(__file__).resolve().parents[1] / "web" / "ui" / "styles.css"
needs_browser = pytest.mark.skipif(not engine.find_chromium_binary(), reason="needs Chrome or Edge")
LONG = "a-very-long-word-without-any-space" * 6
REPORT = f"# Result\n\nThe page **works**.\n\n- first {LONG}\n- second\n\n| a | b |\n|---|---|\n| 1 | 2 |"


@pytest.fixture
def theme(monkeypatch):
    from cmdai.core import settings

    class Store:
        config = {"settings": {"theme": "dark"}}

        def save_config(self):
            pass

    store = Store()
    monkeypatch.setattr(settings, "get_settings", lambda: store)
    return store


@pytest.fixture
def live(monkeypatch, tmp_path):
    from PIL import Image

    shot = tmp_path / "shot.png"
    Image.new("RGB", (900, 600), "teal").save(shot)
    eng = engine.BrowserEngine()
    monkeypatch.setattr(viewer, "get_browser_engine", lambda: eng)
    eng.shot = str(shot)
    return eng


def report(**extra):
    return {
        "model": "deepseek · " + LONG[:60], "url": "http://127.0.0.1:1/", "title": "Page " + LONG, "favicon": "",
        "elapsed": 3.2, "steps": ["Opened it", "click Save failed: gone " + LONG], "steps_count": 2, "console_errors": 1,
        "errors": ["[error] boom " + LONG], "summary": REPORT, "summary_html": _format_markdown_simple(REPORT), **extra,
    }


def tokens(css, start):
    block = css[css.index(start):]
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", block[:block.index("}")]))


@pytest.mark.skipif(not WEB_CSS.is_file(), reason="the web UI is not here")
def test_colours_and_rounding_are_those_of_the_web_ui():
    web = WEB_CSS.read_text(encoding="utf-8")
    for start in ('[data-theme="light"] {', '[data-theme="dark"] {'):
        ours, theirs = tokens(window_style.TOKENS_CSS, start), tokens(web, start)
        shared = set(ours) & set(theirs)
        assert len(shared) >= 25
        assert {k: ours[k] for k in shared} == {k: theirs[k] for k in shared}


def fetch(url, body=None, **headers):
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=5) as res:
        return res.status, res.read().decode("utf-8")


def test_one_theme_for_all_windows(theme, live):
    base = viewer.ensure_viewer_server()
    shot = screenshot_viewer.open_screenshot_in_web(live.shot, open_browser=False)
    assert 'data-theme="dark"' in fetch(base)[1] and 'data-theme="dark"' in fetch(shot)[1]
    fetch(shot.split("/view/")[0] + "/api/theme", {"theme": "light"})
    assert theme.config["settings"]["theme"] == "light"
    assert 'data-theme="light"' in fetch(base)[1]
    assert json.loads(fetch(base + "api/state")[1])["theme"] == "light"
    fetch(base + "api/theme", {"theme": "dark"})
    assert 'data-theme="dark"' in window_style.render_notice("Signed in", "Done")
    assert 'data-theme="dark"' in render_session_html("s", [], {}, "m", ".")


def test_another_site_cannot_drive_the_viewer(theme, live):
    base = viewer.ensure_viewer_server()
    with pytest.raises(urllib.error.HTTPError):
        fetch(base + "api/theme", {"theme": "light"}, Origin="https://example.com")
    assert theme.config["settings"]["theme"] == "dark"


def test_a_message_never_becomes_markup(theme):
    page = window_style.render_notice("<b>x</b>", "<script>1</script>")
    assert "<b>x</b>" not in page and "<script>1" not in page
    assert "<" not in window_style.as_script_value("</script>")


@needs_browser
def test_every_window_fits_a_phone_and_a_desktop(theme, live, tmp_path):
    base = viewer.ensure_viewer_server()
    shot = {"label": "Home " + LONG, "path": live.shot, "device": "desktop", "width": 900, "height": 600, "size_bytes": 4096}
    chat = [{"role": "user", "content": "Hi " + LONG}, {"role": "assistant", "content": REPORT + "\n\n```py\n" + LONG + "\n```"}]
    files = {
        "export": render_session_html("chat", chat, {}, "model-" + LONG[:50], "."),
        "notice": window_style.render_notice("Signed in", "You can close this tab."),
    }
    for name, text in files.items():
        (tmp_path / f"{name}.html").write_text(text, encoding="utf-8")

    def running():
        live.last_session = None
        live.running, live.latest_frame = True, pathlib.Path(live.shot).read_bytes()

    def ended(session):
        live.running, live.latest_frame, live.last_session = False, b"", session

    pages = [
        ("empty", lambda: ended(None), base, "!document.getElementById('empty').classList.contains('hidden')"),
        ("live", running, base, "document.getElementById('stage').clientWidth > 200"),
        ("report", lambda: ended(report()), base,
         "document.querySelectorAll('#sum-body li').length === 2 && document.querySelectorAll('#sum-steps li.bad').length === 1"),
        ("gallery", lambda: ended(report(mode="shots", captures=[shot, shot], count=2)), base,
         "document.querySelectorAll('.shot-card').length === 2 && (document.querySelector('.shot-card').click(), true)"
         " && !document.getElementById('preview').classList.contains('hidden')"),
        ("screenshot", lambda: None, screenshot_viewer.open_screenshot_in_web(live.shot, title="T " + LONG, open_browser=False),
         "document.getElementById('dims').textContent.startsWith('900')"),
        ("export", lambda: None, (tmp_path / "export.html").as_uri(), "document.querySelectorAll('.turn-anchor').length === 1"),
        ("notice", lambda: None, (tmp_path / "notice.html").as_uri(), "!!document.querySelector('#brand-logo svg')"),
    ]
    outside = """(() => {
      const bad = [];
      for (const el of document.querySelectorAll('button, a, input, h1, .card, .stage, .shot-frame, .cap-tag')) {
        const r = el.getBoundingClientRect();
        if (!r.width) continue;
        if (r.left < -1 || r.right > innerWidth + 1) bad.push(el.id || el.className || el.tagName);
      }
      if (document.documentElement.scrollWidth > innerWidth + 1) bad.push('page');
      return bad;
    })()"""
    look = engine.BrowserEngine()
    try:
        for device in ("mobile", "desktop"):
            look.set_viewport(device)
            for name, prepare, url, ready in pages:
                prepare()
                assert look.open_url(url)["success"], name
                for _ in range(20):
                    if look._run_coro(look._eval_js_async(ready)):
                        break
                    look.wait_seconds(0.2)
                else:
                    pytest.fail(f"{name} on {device} did not show its content: {look.all_errors}")
                assert look._run_coro(look._eval_js_async(outside)) == [], (name, device)
                assert [e for e in look.all_errors if "favicon" not in e["text"]] == [], (name, device)
    finally:
        look.close()
        live.running = False


SAME = {
    "body": (".workspace-body", ["backgroundColor"]),
    ".app-shell": (".main-canvas-card", ["backgroundColor", "borderTopLeftRadius", "borderTopColor"]),
    "#take": ("#btn-browser-take-control", ["backgroundColor", "borderTopColor", "borderTopLeftRadius", "color", "fontWeight"]),
    ".win-title": ("#view-browser .subapp-title", ["fontSize", "fontWeight", "color"]),
    ".omnibox-bar": (".browser-omnibox-bar", ["backgroundColor", "borderBottomColor", "paddingTop", "paddingLeft"]),
    ".omnibox": (".browser-omnibox-pill", ["backgroundColor", "borderTopColor", "borderTopLeftRadius", "height"]),
    ".console-bar": (".browser-console-bar", ["backgroundColor", "borderTopColor"]),
    ".chip": (".browser-chip", ["backgroundColor", "borderTopColor", "borderTopLeftRadius", "color", "fontSize"]),
}


@needs_browser
@pytest.mark.skipif(not WEB_CSS.is_file(), reason="the web UI is not here")
def test_the_browser_window_is_the_panel_of_the_web_ui(theme, live, tmp_path):
    logo = re.search(r"const LOGO_MARK = `(.*?)`", (WEB_CSS.parent / "app.js").read_text(encoding="utf-8"))[1]
    for path in re.findall(r' d="([^"]+)"', logo):
        assert f'd="{path}"' in window_style.LOGO
    base = viewer.ensure_viewer_server()
    web_page = tmp_path / "web.html"
    _head, body = (WEB_CSS.parent / "index.html").read_text(encoding="utf-8").split("</head>", 1)
    web_page.write_text(
        f'<!DOCTYPE html><html><head><link rel="stylesheet" href="{WEB_CSS.as_uri()}"></head>'
        + re.sub(r"<script\b.*?</script>", "", body, flags=re.S), encoding="utf-8")
    look = engine.BrowserEngine()

    def styles(url, picks, mode):
        assert look.open_url(url)["success"]
        return look._run_coro(look._eval_js_async(
            f"(() => {{ document.documentElement.setAttribute('data-theme', '{mode}'); const out = [];"
            "document.head.insertAdjacentHTML('beforeend', '<style>* { transition: none !important }</style>');"
            f"for (const [sel, props] of {json.dumps(picks)}) {{ const s = getComputedStyle(document.querySelector(sel));"
            "out.push(props.map((p) => p + ' ' + s[p])); } return out; })()"))

    try:
        for mode in ("light", "dark"):
            ours = styles(base, [(sel, props) for sel, (_, props) in SAME.items()], mode)
            web = styles(web_page.as_uri(), list(SAME.values()), mode)
            assert ours and dict(zip(SAME, ours)) == dict(zip(SAME, web))
    finally:
        look.close()
