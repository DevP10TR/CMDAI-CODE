"""Autonomous Isolated Shots Subagent for multi-capture & interactive screenshots.

Runs in its own isolated headless BrowserEngine (never touches `get_browser_engine()`),
can click controls, navigate links, switch desktop/mobile/tablet viewports, and capture
multiple crisp 2x Retina PNG screenshots into ONE clickable `● Shots` tree card.
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from ..core.exporter import _format_markdown_simple
from .actions import (
    ACTION_GUIDE, BATCH_RULE, BrowserModel, ModelFailed, StallGuard, actions_of, describe_page, perform_all,
)
from .agent import _build_vision_user_msg, _clean_whisper_label, take_turn, thinking_label
from .engine import get_browser_engine


_SHOTS_SUBAGENT_SYS = (
    "You control a headless browser to take the screenshots a task asks for.\n"
    "On each step you receive the task, the steps done so far, the captures taken so far, "
    "the current page (URL, interactive elements with their numbers, text, errors) and a picture of it.\n"
    "Respond ONLY with ONE raw JSON object (no markdown fences, no extra prose):\n"
    '{"thought": "2-5 word status", "actions": [{"action": "click", "index": 3}]}\n'
    + ACTION_GUIDE +
    '- {"action": "capture", "label": "short caption", "selector": "", "full_page": false} - keeps a screenshot\n'
    '- {"action": "shots_done", "summary": "short summary of the screenshots"}\n'
    "Rules:\n"
    "- Use `capture` with a crisp short `label` whenever you reach a requested page, modal, tab state, or viewport.\n"
    "- Set `full_page` to true only when the task asks for the whole scrollable page.\n"
    "- Never capture duplicate unchanged views.\n"
    + BATCH_RULE +
    "- Call `shots_done` once all requested screenshots have been captured."
)


def run_shots_agent(
    task: str,
    url: str,
    display_target: str = "",
    workdir: str = ".",
    device: str = "desktop",
    max_steps: int = 16,
    max_captures: int = 10,
    on_step: Optional[Callable[[str], None]] = None,
    on_capture: Optional[Callable[[Dict[str, Any]], None]] = None,
    is_aborted: Optional[Callable[[], bool]] = None,
    model_call_override: Optional[Callable[[List[Dict[str, Any]]], str]] = None,
) -> Dict[str, Any]:
    """Run an isolated autonomous subagent that navigates/clicks and collects multiple PNG captures."""
    from ..agent.tools import _resolve_browser_url

    model = BrowserModel(model_call_override)
    if not model.ready:
        return {
            "success": False,
            "error": (
                "No usable shots model is configured. Pick a real provider/model "
                "(or a valid Orchestrator preset) in /models."
            ),
        }
    if url and not str(url).lower().startswith(("http://", "https://", "file://")):
        url = _resolve_browser_url(url, workdir)
    if not url or not str(url).lower().startswith(("http://", "https://", "file://")):
        return {"success": False, "error": f"Provide a valid URL or workspace HTML file (got '{url}')."}

    def user_stopped() -> bool:
        return bool(is_aborted and is_aborted())

    eng = get_browser_engine()
    if not take_turn(eng, user_stopped, on_step):
        return {"success": False, "error": "Stopped by the user."}
    try:
        return _collect(eng, model, task, url, display_target, device, max_steps, max_captures, on_step, on_capture, user_stopped)
    except Exception as exc:
        return {"success": False, "error": f"shots agent failed: {exc}"}
    finally:
        eng.should_stop = None
        eng.viewer_mode = "browser"
        if not eng.take_control:
            eng.release()
        eng.busy.release()


def _collect(eng: Any, model: BrowserModel, task: str, url: str, display_target: str, device: str,
             max_steps: int, max_captures: int, on_step: Optional[Callable[[str], None]],
             on_capture: Optional[Callable[[Dict[str, Any]], None]], user_stopped: Callable[[], bool]) -> Dict[str, Any]:
    from ..agent.tools import _SUBPAGE_LINKS_JS, _capture_from_engine, _screenshot_dir

    eng.last_session = None
    eng.viewer_mode = "shots"
    eng.set_viewport(device=device or "desktop")
    eng.scale = 2
    t0 = time.monotonic()
    captures: List[Dict[str, Any]] = []
    steps: List[str] = []
    summary = failure = page_text = warning = ""
    guard = StallGuard()

    if on_step:
        on_step(f"{display_target or url} · opening")
    eng.should_stop = user_stopped
    opened = eng.open_url(url)
    if not opened.get("success"):
        return {"success": False, "error": "Stopped by the user." if user_stopped() else opened.get("error") or f"Failed to open {url}"}
    title = (eng.title or "").strip()
    favicon = (eng.favicon or "").strip()
    steps.append(f"Opened {eng.url}")

    def stop() -> bool:
        return user_stopped() or not eng.running

    eng.should_stop = stop

    def capture(act: Dict[str, Any]) -> str:
        label = str(act.get("label") or eng.title or f"View {len(captures) + 1}").strip()[:60]
        path = os.path.join(_screenshot_dir(), f"{uuid.uuid4().hex}.png")
        res = _capture_from_engine(
            eng, path, selector=str(act.get("selector") or "").strip(),
            full_page=str(act.get("full_page")).lower() == "true",
        )
        if not res.get("success"):
            return f"Capture of '{label}' failed: {res.get('error') or 'no picture'}"
        entry = {
            "label": label,
            "path": res["path"],
            "target": display_target or eng.url,
            "device": eng.device,
            "width": res.get("width", 0),
            "height": res.get("height", 0),
            "size_bytes": res.get("size_bytes", 0),
            "selector": res.get("selector", ""),
            "full_page": res.get("full_page", False),
        }
        captures.append(entry)
        eng.emit_capture_flash(label)
        if on_capture:
            try:
                on_capture(entry)
            except Exception:
                pass
        return f"Captured '{label}'" + (f" ({res['note']})" if res.get("note") else "")

    def note(done: str) -> None:
        steps.append(done)
        if on_step:
            on_step(done)

    def on_done(act: Dict[str, Any], res: Dict[str, Any], done: str) -> None:
        nonlocal page_text
        page_text = str(res.get("text") or "") or page_text
        note(done)

    number = 0
    while number < max_steps and len(captures) < max_captures and not stop():
        number += 1
        links: List[str] = []
        try:
            found = eng._run_coro(eng._eval_js_async(_SUBPAGE_LINKS_JS), timeout=6.0) or []
            links = [f"  - {x.get('label', 'link')} -> {x['url']}" for x in list(found)[:15] if isinstance(x, dict) and x.get("url")]
        except Exception:
            pass
        observation = (
            f"Task: {task}\n"
            "Steps so far:\n" + "\n".join(f"  - {h}" for h in steps[-40:]) + "\n"
            f"Step {number} of {max_steps}. Captures ({len(captures)} of at most {max_captures}): "
            + (", ".join(c["label"] for c in captures) or "none") + "\n"
            + describe_page(eng, page_text)
            + ("\nNavigation links:\n" + "\n".join(links) if links else "")
            + (f"\n\nWARNING: {warning}" if warning else "")
        )
        page_text = warning = ""
        eng.set_cursor(state="thinking", label="Thinking")
        try:
            answer = model.ask(
                [
                    {"role": "system", "content": _SHOTS_SUBAGENT_SYS},
                    _build_vision_user_msg(observation, eng.latest_frame, model.vision),
                ],
                stop,
                thinking_label(eng),
            )
        except ModelFailed as exc:
            failure = str(exc)
            break
        if stop():
            break
        thought = _clean_whisper_label(str(answer.get("thought") or ""))
        if thought:
            eng.set_cursor(state="thinking", label=thought)
        acts = actions_of(answer)
        if not acts:
            warning = "Your answer held no action."
            continue
        if guard.check(acts, eng):
            warning = "These same actions were repeated and the page did not change. Try something else, or finish with `shots_done`."
            continue

        finished = False
        before = len(steps)
        while acts and not finished and not stop():
            name = str(acts[0].get("action")).strip().lower()
            if name in ("shots_done", "done", "stop", "finish"):
                summary = str(acts[0].get("summary") or thought or "Screenshots captured.").strip()
                finished = True
            elif name == "capture":
                if len(captures) >= max_captures:
                    break
                note(capture(acts.pop(0)))
            else:
                run = []
                while acts and str(acts[0].get("action")).strip().lower() not in ("capture", "shots_done", "done", "stop", "finish"):
                    run.append(acts.pop(0))
                count = len(steps)
                page = eng.page_seq
                perform_all(eng, run, stop, on_done)
                # A new page is waited for, so a capture asked for together with the click is of it.
                broken = any(" failed" in s or "; skipped" in s for s in steps[count:])
                if broken or (eng.page_seq != page and acts and str(acts[0].get("action")).strip().lower() != "capture"):
                    break
        if finished and not any(" failed" in s for s in steps[before:]):
            break
        summary = ""

    if not captures and not user_stopped() and eng.running:
        note(capture({"label": eng.title or display_target or "Home"}))
    if eng.crashed:
        failure = "The browser closed unexpectedly."
    if not captures:
        return {"success": False, "error": failure or ("Stopped by the user." if stop() else "Shots subagent failed to capture any screenshots.")}

    elapsed = round(time.monotonic() - t0, 1)
    summary = summary or f"Captured {len(captures)} screenshots." + (f" {failure}" if failure else "")
    eng.last_session = {
        "mode": "shots",
        "model": model.label,
        "url": display_target or url,
        "title": title or display_target or url,
        "favicon": favicon or eng.favicon,
        "elapsed": elapsed,
        "count": len(captures),
        "steps_count": len(steps),
        "steps": list(steps),
        "summary": summary,
        "summary_html": _format_markdown_simple(summary),
        "captures": [
            {k: c.get(k) for k in ("label", "path", "device", "width", "height", "size_bytes")}
            for c in captures
        ],
    }
    return {
        "success": True,
        "path": captures[0]["path"],
        "size_bytes": sum(int(c.get("size_bytes", 0) or 0) for c in captures),
        "width": captures[0].get("width", 0),
        "height": captures[0].get("height", 0),
        "target": display_target or url,
        "captures": captures,
        "count": len(captures),
        "steps_count": len(steps),
        "elapsed": elapsed,
        "summary": summary,
        "source": "shots_agent",
    }
