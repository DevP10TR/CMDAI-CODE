"""The headless browser against real local pages: every action does what it says."""

import functools
import http.server
import json
import threading
import time

import pytest

from cmdai.browser import agent, engine
from cmdai.browser.actions import BrowserModel, StallGuard, actions_of, browser_generation

pytestmark = pytest.mark.skipif(not engine.find_chromium_binary(), reason="needs Chrome or Edge")

PAGE = """<!doctype html><title>start</title>
<input id="name" value="old"><button id="top" onclick="document.title='top'">Top</button>
<button id="ask" onclick="window.answer=confirm('Delete it?');document.title='answered '+answer">Ask</button>
<a id="tab" href="second.html" target="_blank">New tab</a>
<select id="color"><option>Red</option><option>Blue</option></select>
<img src="missing.png"><iframe src="frame.html" width="300" height="60"></iframe>
<div id="cover" style="position:fixed;left:0;top:300px;width:200px;height:60px;z-index:5;background:#fff">Cookies</div>
<button id="under" style="position:absolute;left:20px;top:310px">Under</button>
<div style="height:3000px"></div><button id="low" onclick="document.title='low'">Low</button>
<script>
window.keys=[];addEventListener('keydown',e=>keys.push(e.key+(e.repeat?'*':'')));
document.getElementById('color').onchange=e=>document.title=e.target.value;
console.error('from the page');
</script>"""
DRAG = """<!doctype html><title>drag</title><style>body{margin:0}div{position:absolute;width:80px;height:80px;top:20px}</style>
<div id="a" draggable="true" style="left:20px" ondragstart="event.dataTransfer.setData('text','card')">Card</div>
<div id="b" onclick="1" style="left:400px" ondragover="event.preventDefault()" ondrop="document.title=event.dataTransfer.getData('text')">Box</div>
<canvas id="c" width="300" height="200" style="position:absolute;top:200px;left:0"></canvas>
<script>window.path=[];let on=false;c.onmousedown=()=>on=true;c.onmouseup=()=>on=false;c.onmousemove=e=>{if(on)path.push(e.offsetX)}</script>"""
FILES = {
    "index.html": PAGE, "drag.html": DRAG,
    "second.html": "<title>second</title><p>Second page text</p>",
    "frame.html": "<button id='inner' onclick=\"parent.document.title='inside'\">Inner</button>",
}


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    for name, text in FILES.items():
        (root / name).write_text(text, encoding="utf-8")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def shared():
    eng = engine.BrowserEngine()
    yield eng
    eng.close()


@pytest.fixture
def eng(shared, site):
    shared.set_viewport("desktop")
    assert shared.open_url(f"{site}/index.html")["success"]
    shared.take_notes()
    return shared


def number(eng, name):
    return next(e["index"] for e in eng.elements if e["id"] == f"#{name}")


def js(eng, code):
    return eng._run_coro(eng._eval_js_async(code))


def test_a_button_below_the_view_is_really_clicked(eng):
    assert next(e for e in eng.elements if e["id"] == "#low")["where"] == "below"
    assert eng.click(index=number(eng, "low"))["success"]
    assert eng.title == "low"


def test_scrolling_is_finished_before_the_page_is_read(eng):
    eng.scroll("down", 900)
    assert eng.scroll_pos["top"] == 900
    eng.scroll("up", 400)
    assert eng.scroll_pos["top"] == 500
    eng.scroll("bottom")
    assert eng.scroll_pos["top"] > 2000


def test_typing_replaces_and_can_add(eng):
    field = number(eng, "name")
    assert eng.type_text("new", index=field)["success"]
    assert js(eng, "document.getElementById('name').value") == "new"
    eng.press("End")
    eng.type_text("er", index=field, append=True)
    assert js(eng, "document.getElementById('name').value") == "newer"
    eng.type_text("", index=field)
    assert js(eng, "document.getElementById('name').value") == ""


def test_a_dialog_does_not_stop_the_browser(eng):
    began = time.monotonic()
    assert eng.click(index=number(eng, "ask"))["success"]
    assert time.monotonic() - began < 5
    assert eng.title == "answered true"
    assert any("Delete it?" in n for n in eng.take_notes())


def test_a_new_tab_is_followed_and_back_returns(eng):
    eng.click(index=number(eng, "tab"))
    assert eng.title == "second" and "Second page text" in eng.text
    assert eng.go_back()["success"]
    assert eng.title == "start"


def test_errors_of_the_page_are_seen(eng):
    texts = " ".join(e["text"] for e in eng.all_errors)
    assert "from the page" in texts and "missing.png" in texts and "404" in texts


def test_an_address_that_does_not_answer_is_an_error(eng, site):
    res = eng.open_url("http://127.0.0.1:1/")
    assert not res["success"] and "Could not open" in res["error"]
    res = eng.open_url(f"{site}/nothing.html")
    assert res["success"] and res["http_status"] == 404


def test_lists_keys_and_frames(eng):
    assert eng.select_option("blue", index=number(eng, "color"))["success"]
    assert eng.title == "Blue"
    res = eng.select_option("Green", index=number(eng, "color"))
    assert not res["success"] and "Red, Blue" in res["error"]
    assert eng.press("w", seconds=0.8)["success"]
    keys = js(eng, "window.keys")
    assert keys[0] == "w" and "w*" in keys
    assert not eng.press("NoSuchKey")["success"]
    assert eng.click(index=number(eng, "inner"))["success"]
    assert eng.title == "inside"


def test_a_covered_button_is_reported(eng):
    res = eng.click(index=number(eng, "under"))
    assert not res["success"] and "covered" in res["error"]


def test_dragging_cards_and_drawing(eng, site):
    eng.open_url(f"{site}/drag.html")
    assert eng.drag(index=number(eng, "a"), to_index=number(eng, "b"))["success"]
    assert eng.title == "card"
    assert eng.drag(x=20, y=260, to_x=200, to_y=260)["success"]
    assert js(eng, "path.length") > 5


def test_it_waits_for_the_next_task_without_the_old_page(site):
    eng = engine.BrowserEngine()
    try:
        eng.open_url(f"{site}/index.html")
        js(eng, "localStorage.setItem('k','v')")
        first = eng._proc.pid
        eng.release()
        assert not eng.running and eng._proc.poll() is None
        assert eng.open_url(f"{site}/index.html")["success"]
        assert eng._proc.pid == first
        assert js(eng, "localStorage.getItem('k')") is None
        eng.release()
        eng._close_idle()
        assert eng._proc is None
    finally:
        eng.close()


# --------------------------------------------------------------- the agent


@pytest.fixture
def ask(monkeypatch, shared, site):
    monkeypatch.setattr(agent, "get_browser_engine", lambda: shared)
    monkeypatch.setattr(agent, "_resolve_browser_model", lambda settings: ("openai", "gpt-4o", "k", ""))

    def run(answers, url="index.html", **kwargs):
        seen = []

        def model(messages):
            seen.append(messages)
            answer = answers[min(len(seen), len(answers)) - 1]
            return answer(shared) if callable(answer) else answer if isinstance(answer, str) else json.dumps(answer)

        res = agent.run_browser_agent("Test it", url=f"{site}/{url}" if "://" not in url else url, model_call_override=model, **kwargs)
        return res, seen

    return run


def text_of(messages):
    body = messages[-1]["content"]
    return body if isinstance(body, str) else body[0]["text"]


def test_several_actions_run_from_one_answer(ask):
    res, seen = ask([
        lambda e: json.dumps({"actions": [
            {"action": "type", "index": number(e, "name"), "text": "Ann"},
            {"action": "click", "index": number(e, "top")},
        ]}),
        {"actions": [{"action": "done", "summary": "All good"}]},
    ])
    assert res["success"] and res["summary"] == "All good"
    assert len(seen) == 2 and len(res["steps"]) == 3
    assert '"Ann"' in text_of(seen[1])


def test_a_step_says_what_it_changed(ask):
    res, _ = ask([
        lambda e: json.dumps({"actions": [
            {"action": "click", "index": number(e, "top")}, {"action": "click", "index": number(e, "top")},
        ]}),
        {"action": "done", "summary": "ok"},
    ])
    assert 'title is now "top"' in res["steps"][1]
    assert "title" not in res["steps"][2] and "skipped" not in " ".join(res["steps"])


def test_looking_round_a_seen_page_is_noticed(ask):
    looks = [{"action": "scroll", "direction": d} for d in ("bottom", "top", "bottom", "top", "bottom")]
    res, seen = ask([*looks, lambda e: json.dumps({"action": "done", "summary": "seen"})])
    assert res["summary"] == "seen"
    assert ["already seen" in text_of(m) for m in seen] == [False, False, False, True, False, True]


def test_actions_after_a_page_change_are_held_back(ask):
    res, seen = ask([
        lambda e: json.dumps({"actions": [
            {"action": "click", "index": number(e, "tab")}, {"action": "click", "index": 2},
        ]}),
        {"action": "done", "summary": "ok"},
    ])
    assert "skipped the 1 action after it" in res["steps"][-1]
    assert "Second page text" in text_of(seen[1])


def test_an_unreadable_answer_is_asked_for_once_more(ask):
    res, seen = ask(['{"thought": "cut of', {"action": "done", "summary": "fine"}])
    assert res["success"] and res["summary"] == "fine" and len(seen) == 2
    res, _ = ask(['{"thought": "cut of'])
    assert not res["success"] and "no readable answer" in res["error"]


def test_a_page_that_does_not_open_is_an_error(ask):
    res, seen = ask([{"action": "done", "summary": "x"}], url="http://127.0.0.1:1/")
    assert not res["success"] and "Could not open" in res["error"] and not seen


def test_stop_ends_even_a_waiting_action(ask):
    began = []

    def stop():
        return bool(began) and time.monotonic() - began[0] > 0.5

    def answer(_eng):
        began.append(time.monotonic())
        return '{"action": "press", "key": "w", "seconds": 8}'

    res, _ = ask([answer], is_aborted=stop)
    assert time.monotonic() - began[0] < 4
    assert "Stopped by the user" in res["summary"]


def test_a_crash_is_not_called_a_stop(ask):
    def answer(eng):
        eng._proc.kill()
        eng._proc.wait()
        time.sleep(0.5)
        return '{"action": "click", "index": 1}'

    res, _ = ask([answer])
    assert not res["success"] and "closed unexpectedly" in res["error"]


def test_a_failed_action_before_done_is_shown_first(ask):
    res, seen = ask([
        {"actions": [{"action": "click", "index": 999}, {"action": "done", "summary": "clicked"}]},
        {"action": "done", "summary": "the button is missing"},
    ])
    assert res["summary"] == "the button is missing" and "not on this page" in text_of(seen[1])


def test_thinking_level_is_low_or_the_lowest_there_is():
    class Cap:
        levels = ["high", "medium"]

    chat = {"generation": {"reasoning_level": "max", "temperature": 0.2}}
    assert browser_generation(chat, None) == {"reasoning_level": "low", "temperature": 0.2}
    assert browser_generation(chat, Cap)["reasoning_level"] == "medium"
    assert browser_generation({**chat, "browser": {"reasoning_level": "off"}}, Cap)["reasoning_level"] == "off"
    assert browser_generation({**chat, "browser": {"reasoning_level": "chat"}}, Cap)["reasoning_level"] == "max"


def test_one_action_may_stand_alone():
    assert actions_of({"action": "click", "index": 1}) == [{"action": "click", "index": 1}]
    assert actions_of({"actions": [{"action": "back"}, "junk", {}]}) == [{"action": "back"}]
    assert actions_of({"thought": "x"}) == []
    assert BrowserModel and StallGuard


@pytest.fixture
def shots(monkeypatch, shared, site, tmp_path):
    from cmdai.agent import tools
    from cmdai.browser import shots_agent

    monkeypatch.setattr(shots_agent, "get_browser_engine", lambda: shared)
    monkeypatch.setattr(agent, "_resolve_browser_model", lambda settings: ("openai", "gpt-4o", "k", ""))
    monkeypatch.setattr(tools, "_screenshot_dir", lambda: str(tmp_path))

    def run(answers, **kwargs):
        seen = []

        def model(messages):
            seen.append(messages)
            answer = answers[min(len(seen), len(answers)) - 1]
            return answer(shared) if callable(answer) else json.dumps(answer)

        return shots_agent.run_shots_agent("Take them", f"{site}/index.html", model_call_override=model, **kwargs), seen

    return run


def test_shots_of_several_pages_come_from_one_answer(shots):
    res, seen = shots([
        lambda e: json.dumps({"actions": [
            {"action": "capture", "label": "Start"},
            {"action": "open", "url": "second.html"}, {"action": "capture", "label": "Second"},
            {"action": "set_viewport", "device": "mobile"}, {"action": "capture", "label": "Phone"},
            {"action": "shots_done", "summary": "Three views"},
        ]}),
    ])
    assert res["success"] and res["summary"] == "Three views" and len(seen) == 1
    assert [c["label"] for c in res["captures"]] == ["Start", "Second", "Phone"]
    assert [c["width"] for c in res["captures"]] == [2560, 2560, 780]


def test_shots_stop_when_the_user_stops(shots):
    res, seen = shots([{"action": "capture"}], is_aborted=lambda: True)
    assert not res["success"] and "Stopped" in res["error"] and not seen


def test_the_chat_can_stop_the_browser_tool(monkeypatch, tmp_path):
    from cmdai.agent import tools
    from cmdai.core import settings

    class Store:
        config = {"browser": {"enabled": True}}

    given = {}
    monkeypatch.setattr(settings, "get_settings", lambda: Store())
    monkeypatch.setattr(agent, "run_browser_agent", lambda **kw: given.update(kw) or {"success": True})
    ctx = tools.AgentContext(str(tmp_path))
    ctx.is_aborted = lambda: True
    tools.tool_browser(ctx, task="Look", url="http://127.0.0.1:1/")
    assert given["is_aborted"] is ctx.is_aborted


def test_screenshots_reuse_a_waiting_browser():
    first = engine.take_shot_engine(1280, 800, False)
    second = engine.take_shot_engine(390, 844, True)
    try:
        assert first is not second and second.width == 390
    finally:
        engine.give_back_shot_engine(second)
        engine.give_back_shot_engine(first)
    again = engine.take_shot_engine(1280, 800, False)
    assert again is first
    engine.give_back_shot_engine(again)
