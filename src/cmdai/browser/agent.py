"""Browser subagent: carries out one task in the headless browser, in its own context.

Every step sends the task, what was done so far, the page as text and one
picture. The model answers with one or more actions until it is done.
"""

from __future__ import annotations

import base64
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..core.exporter import _format_markdown_simple
from .actions import (
    ACTION_GUIDE, BATCH_RULE, SEEN_IT_ALL, BrowserModel, ModelFailed, StallGuard, actions_of, describe_page, perform_all,
)
from .engine import get_browser_engine


_PHASE_KEYWORDS = [
    (("console", "error", "bug", "exception", "warning", "fail"), "Checking console"),
    (("model", "models"), "Checking Models"),
    (("log", "logs", "history", "request"), "Checking logs"),
    (("setting", "config", "theme", "dark", "light"), "Checking settings"),
    (("layout", "design", "ui", "style", "visual", "look", "wygl"), "Inspecting UI"),
    (("button", "click", "link", "tab", "menu", "nav"), "Finding element"),
    (("type", "input", "form", "search", "field"), "Preparing input"),
    (("scroll", "bottom", "below", "down"), "Scanning page"),
    (("done", "finish", "summary", "complete", "koniec", "podsum"), "Wrapping up"),
]


def _infer_phase_label(chunk_tail: str) -> str:
    low = (chunk_tail or "").lower()
    for keys, lbl in _PHASE_KEYWORDS:
        if any(k in low for k in keys):
            return lbl
    return "Thinking"


def _clean_whisper_label(raw: str) -> str:
    return (raw or "").strip().rstrip(".… ").strip()[:34]


_BROWSER_SUBAGENT_SYS = (
    "You control a headless browser to carry out a task.\n"
    "On each step you receive the task, the steps done so far, the current page "
    "(URL, interactive elements with their numbers, text, errors) and a screenshot of it.\n"
    "Respond ONLY with ONE raw JSON object (no markdown fences, no extra prose):\n"
    '{"thought": "2-5 word status", "note": "", "actions": [{"action": "click", "index": 3}]}\n'
    + ACTION_GUIDE +
    '- {"action": "done", "summary": "complete final report"}\n'
    "Rules:\n"
    "- Keep `thought` ultra-short (max 34 chars, e.g. 'Opening Models tab').\n"
    "- Use `note` for something you saw that the final report needs; earlier screenshots are not shown again.\n"
    + BATCH_RULE +
    "- An element keeps its number for as long as it stays on the page.\n"
    "- There is no step limit: cover everything the task asks for.\n"
    "- Report what you really saw, including errors and things that did not work.\n"
    "- Never repeat the same action if the page did not change.\n"
    "- Send a form or an order only once. A new page title or address after it is a result too; "
    "when the page shows no message, finish and say so in the report."
)


_FINAL_ACTIONS = ("done", "browser_stop", "stop", "finish")


def _coerce_dsml_value(raw_val: str, is_string: bool) -> Any:
    if is_string:
        return raw_val
    v = raw_val.strip()
    low = v.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null" or low == "none":
        return None
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        pass
    try:
        return json.loads(v)
    except Exception:
        return v


def _extract_dsml_action(raw: str) -> Optional[Dict[str, Any]]:
    """Parse DeepSeek DSML tool-call XML blocks (both fullwidth `｜` and spaced ASCII `|`)."""
    txt = raw or ""
    if "DSML" not in txt:
        return None
    inv_m = re.search(
        r"<\s*(?:\||\uff5c)\s*DSML\s*(?:\||\uff5c)\s*invoke\s+name\s*=\s*[\"']([^\"']+)[\"']\s*>(.*?)</\s*(?:\||\uff5c)\s*DSML\s*(?:\||\uff5c)\s*invoke\s*>",
        txt,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if not inv_m:
        return None
    action = inv_m.group(1).strip().lower()
    body = inv_m.group(2)
    result: Dict[str, Any] = {"action": action}
    param_re = re.compile(
        r"<\s*(?:\||\uff5c)\s*DSML\s*(?:\||\uff5c)\s*parameter\s+([^>]*)>(.*?)</\s*(?:\||\uff5c)\s*DSML\s*(?:\||\uff5c)\s*parameter\s*>",
        flags=re.DOTALL | re.IGNORECASE,
    )
    for pm in param_re.finditer(body):
        attrs, val = pm.group(1), pm.group(2)
        name_m = re.search(r"name\s*=\s*[\"']([^\"']+)[\"']", attrs, flags=re.IGNORECASE)
        if not name_m:
            continue
        pname = name_m.group(1).strip()
        str_m = re.search(r"string\s*=\s*[\"']([^\"']+)[\"']", attrs, flags=re.IGNORECASE)
        is_str = (str_m.group(1).strip().lower() != "false") if str_m else True
        result[pname] = _coerce_dsml_value(val, is_str)
    return result


def _extract_json_obj(raw: str) -> Optional[Dict[str, Any]]:
    txt = (raw or "").strip()
    if not txt:
        return None
    txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s*```$", "", txt)
    try:
        obj = json.loads(txt, strict=False)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", txt)
    if m:
        try:
            obj = json.loads(m.group(0), strict=False)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return _extract_dsml_action(txt)


def _build_vision_user_msg(text_body: str, jpeg_bytes: bytes, allow_vision: bool) -> Dict[str, Any]:
    if allow_vision and jpeg_bytes:
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        return {
            "role": "user",
            "content": [
                {"type": "text", "text": text_body},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ],
        }
    return {"role": "user", "content": text_body}


def _resolve_browser_model(settings: Any) -> Tuple[str, str, str, str]:
    """Resolve a real provider/model for the browser/shots subagent.

    The selected model can be an orchestrator preset ("orchestrator",
    "orch_<id>"). Passing that to ``stream_chat_completion`` produced
    ``Unknown provider: orchestrator`` and an empty browser report. In
    orchestrator mode the coder owns browser work, so that side is preferred.
    Returns ``(provider, model, api_key, label)``.
    """
    cfg = settings.config or {}
    candidates: List[Tuple[str, str]] = []

    sub_prov = str(cfg.get("subagent_provider") or "").strip()
    sub_mod = str(cfg.get("subagent_model") or "").strip()
    if sub_mod:
        if ":" in sub_mod and not sub_prov:
            p, m = sub_mod.split(":", 1)
            candidates.append((p.strip(), m.strip()))
        else:
            candidates.append((sub_prov or str(cfg.get("default_provider") or ""), sub_mod))

    candidates.append((
        str(cfg.get("default_provider") or ""),
        str(cfg.get("default_model") or ""),
    ))

    from ..core.model_labels import resolve_runtime_model

    for raw_prov, raw_mod in candidates:
        prov, mod, label = resolve_runtime_model(
            raw_prov, raw_mod, settings, prefer="coder"
        )
        if prov and mod and prov.lower() != "orchestrator":
            try:
                api_key = settings.get_api_key(prov) or ""
            except Exception:
                api_key = ""
            return prov, mod, api_key, label

    # Last resort: any configured orchestrator preset, coder first.
    try:
        presets = settings.get_orchestrator_presets()
    except Exception:
        presets = []
    for preset in presets:
        for key in ("coder", "planner"):
            prov = str(preset.get(f"{key}_provider") or "").strip()
            mod = str(preset.get(f"{key}_model") or "").strip()
            if prov and mod and prov.lower() != "orchestrator":
                try:
                    api_key = settings.get_api_key(prov) or ""
                except Exception:
                    api_key = ""
                return prov, mod, api_key, str(preset.get("name") or "")

    return "", "", "", ""


def run_browser_agent(
    task: str,
    url: str = "",
    workdir: str = ".",
    device: str = "desktop",
    on_step: Optional[Callable[[str], None]] = None,
    is_aborted: Optional[Callable[[], bool]] = None,
    model_call_override: Optional[Callable[[List[Dict[str, Any]]], str]] = None,
) -> Dict[str, Any]:
    """Run the browser subagent until it reports that the task is done."""
    eng = get_browser_engine()
    model = BrowserModel(model_call_override)
    if not model.ready:
        return {
            "success": False,
            "error": (
                "No usable browser model is configured. Pick a real provider/model "
                "(or a valid Orchestrator preset) in /models."
            ),
        }

    def user_stopped() -> bool:
        return bool(is_aborted and is_aborted())

    if not take_turn(eng, user_stopped, on_step):
        return {"success": False, "error": "Stopped by the user."}
    try:
        return _browse(eng, model, task, url, device, on_step, user_stopped)
    finally:
        eng.should_stop = None
        if not eng.take_control:
            eng.release()
        eng.busy.release()


def take_turn(eng: Any, stopped: Callable[[], bool], on_step: Optional[Callable[[str], None]]) -> bool:
    """Wait until another task is done with the browser. False when stopped meanwhile."""
    waiting = False
    while not eng.busy.acquire(timeout=0.2):
        if stopped():
            return False
        if not waiting and on_step:
            on_step("waiting for the browser")
        waiting = True
    return True


def thinking_label(eng: Any) -> Callable[[str], None]:
    """Shows next to the cursor what the model is thinking about, at a calm pace."""
    seen: List[str] = []
    state = {"label": "Thinking", "at": time.monotonic()}

    def on_thinking(chunk: str) -> None:
        if not chunk:
            return
        seen.append(chunk)
        now = time.monotonic()
        if now - state["at"] < 1.2:
            return
        label = _infer_phase_label("".join(seen[-40:])[-140:])
        if label != state["label"]:
            state.update(label=label, at=now)
            eng.set_cursor(state="thinking", label=label)
    return on_thinking


def _browse(eng: Any, model: BrowserModel, task: str, url: str, device: str,
            on_step: Optional[Callable[[str], None]], user_stopped: Callable[[], bool]) -> Dict[str, Any]:
    t0 = time.monotonic()
    eng.last_session = None
    steps: List[str] = []
    history: List[str] = []
    eng.set_viewport(device=device or "desktop")
    if url:
        if on_step:
            on_step(f"{url} · opening")
        eng.should_stop = user_stopped
        opened = eng.open_url(url)
        if not opened.get("success"):
            error = "Stopped by the user." if user_stopped() else opened.get("error") or "Failed to open URL"
            return {"success": False, "error": error, "url": url, "console_errors": eng.all_errors[-10:]}
        steps.append(f"Opened {eng.url} ({eng.title})" + (f", HTTP {eng.http_status}" if eng.http_status >= 400 else ""))
        history.append(steps[-1])
    elif not eng.running:
        return {"success": False, "error": "Provide a `url` to open in the browser."}

    def stop() -> bool:
        return user_stopped() or not eng.running

    eng.should_stop = stop
    summary = failure = page_text = warning = ""
    guard = StallGuard()
    guard.only_looked([], eng)
    number = 0

    while not stop():
        number += 1
        notes = eng.take_notes()
        if notes:
            history.append("; ".join(notes))
        observation = (
            f"Task: {task}\n"
            "Steps so far:\n" + "\n".join(f"  - {h}" for h in history[-40:]) + "\n"
            + describe_page(eng, page_text)
            + (f"\n\nWARNING: {warning}" if warning else "")
        )
        page_text = warning = ""
        eng.set_cursor(state="thinking", label="Thinking")
        try:
            answer = model.ask(
                [
                    {"role": "system", "content": _BROWSER_SUBAGENT_SYS},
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
        note = " ".join(str(answer.get("note") or "").split())
        if note:
            history.append(f"Note: {note[:600]}")
        acts = actions_of(answer)
        final: Optional[Dict[str, Any]] = None
        for pos, act in enumerate(acts):
            if str(act.get("action")).strip().lower() in _FINAL_ACTIONS:
                final, acts = act, acts[:pos]
                break
        if final is None and not acts:
            if answer.get("summary"):
                final = answer
            else:
                warning = "Your answer held no action."
                if guard.check([answer], eng):
                    failure = "The model stopped giving actions."
                    break
                continue
        if acts and guard.check(acts, eng):
            if guard.warnings >= 3:
                summary = f"Ended after the same action was repeated without any change on {eng.url}."
                break
            warning = "These same actions were repeated and the page did not change. Try something else, or finish with `done`."
            continue

        def on_done(act: Dict[str, Any], res: Dict[str, Any], done: str) -> None:
            nonlocal page_text
            page_text = str(res.get("text") or "") or page_text
            steps.append(done)
            history.append(done)
            if on_step:
                on_step(f"step {len(steps)}: {done}")

        before = len(steps)
        perform_all(eng, acts, stop, on_done)
        if final is None and guard.only_looked(acts, eng):
            if guard.look_warnings >= 4:
                summary = f"Ended after looking at the same page again and again on {eng.url}. Steps done: {'; '.join(steps)}"
                break
            warning = SEEN_IT_ALL
        if final is not None:
            if len(steps) - before == len(acts) and not any(" failed" in s or "; skipped" in s for s in steps[before:]):
                summary = str(final.get("summary") or answer.get("summary") or thought or "Browser task completed.").strip()
                break
            warning = "Not finished yet: an action before `done` did not work."

    if eng.crashed:
        failure = "The browser closed unexpectedly."
    done_list = "; ".join(steps) or "none"
    stopped = not summary and not failure
    if stopped:
        summary = f"Stopped by the user. Steps done: {done_list}"
    elif failure:
        summary = f"{failure}\nSteps done: {done_list}"
    errors = list(eng.all_errors)
    elapsed = round(time.monotonic() - t0, 1)
    eng.last_session = {
        "model": model.label,
        "url": eng.url,
        "title": eng.title,
        "favicon": eng.favicon,
        "elapsed": elapsed,
        "steps": list(steps),
        "steps_count": len(steps),
        "answers": number,
        "console_errors": len(errors),
        "errors": [f"[{e['level']}] {e['text']}" for e in errors[-20:]],
        "failed": bool(failure),
        "summary": summary,
        "summary_html": _format_markdown_simple(summary),
    }
    result = {
        "success": not failure,
        "url": eng.url,
        "title": eng.title,
        "steps": steps,
        "steps_count": len(steps),
        "elapsed": elapsed,
        "console_errors": errors[-10:],
        "summary": summary,
    }
    if failure:
        result["error"] = summary
    return result
