"""What the browser agent and the shots agent share: reading the page, asking the model, acting."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Tuple

from .engine import BrowserEngine

ACTION_GUIDE = (
    "Actions:\n"
    '- {"action": "click", "index": 3} - also "double": true, or "x" and "y" for a spot on a canvas or picture\n'
    '- {"action": "type", "index": 3, "text": "...", "submit": false} - replaces what the field holds; "append": true adds to it\n'
    '- {"action": "select", "index": 3, "text": "option"}\n'
    '- {"action": "press", "key": "ArrowUp", "seconds": 1, "times": 1} - a key or a combination such as "Control+A" or "w+Space"; "seconds" holds it down\n'
    '- {"action": "hover", "index": 3}\n'
    '- {"action": "drag", "index": 3, "to_index": 5} - or "x", "y", "to_x", "to_y"\n'
    '- {"action": "scroll", "direction": "up|down|left|right|top|bottom", "amount": 480} - "index" scrolls inside that element\n'
    '- {"action": "open", "url": "..."}, {"action": "back"}, {"action": "wait", "seconds": 1.5}\n'
    '- {"action": "read"} - the text of the whole page\n'
    '- {"action": "set_viewport", "device": "desktop|mobile|tablet"}\n'
)
BATCH_RULE = (
    "- Give several actions in one answer when you already know them, such as filling in a form and sending it. "
    "They run in order; when one fails or another page opens, the rest are skipped and you see the page as it is.\n"
)
SEEN_IT_ALL = (
    "You have already seen this whole page and it has not changed since. If the actions of the task are done, "
    "finish now and report what you saw, also when the page showed no message."
)
UNREADABLE = "Your last answer was not one JSON object in the described format. Answer again with only that object."


_CHANGING = ("click", "double_click", "press", "key", "drag", "select", "hover")


class ModelFailed(RuntimeError):
    """The model gave no usable answer."""


def browser_generation(cfg: Dict[str, Any], cap: Any) -> Dict[str, Any]:
    """The chat's generation settings with the thinking level chosen for the browser."""
    from ..core.capabilities import LEVEL_INTENSITY, normalize_level, normalize_levels

    params = dict(cfg.get("generation") or {})
    choice = str((cfg.get("browser") or {}).get("reasoning_level") or "low").strip().lower()
    if choice == "chat":
        return params
    level = normalize_level(choice) or "low"
    levels = [lv for lv in normalize_levels(getattr(cap, "levels", None) or []) if lv in LEVEL_INTENSITY]
    if level in LEVEL_INTENSITY and levels and level not in levels:
        level = max(levels, key=lambda lv: LEVEL_INTENSITY[lv])
    params["reasoning_level"] = level
    return params


class BrowserModel:
    """The model that drives the browser."""

    def __init__(self, override: Optional[Callable[[List[Dict[str, Any]]], str]] = None) -> None:
        from ..core.capabilities import get_model_capability, refresh_model_capability
        from ..core.settings import get_settings
        from .agent import _resolve_browser_model

        settings = get_settings()
        self.override = override
        self.provider, self.model, self.api_key, label = _resolve_browser_model(settings)
        self.label = f"{label} · {self.model}" if label else (self.model or self.provider)
        self.vision = False
        self.params: Dict[str, Any] = {}
        if not self.provider or not self.model:
            return
        cap = None
        remote = self.provider != "local_gguf"
        try:
            cap = get_model_capability(self.model, self.provider, api_key=self.api_key, timeout=0.6)
            self.vision = bool(cap.vision) and remote
            if not self.vision and self.provider not in ("local_gguf", "localllmapi"):
                fresh = refresh_model_capability(self.provider, self.model, self.api_key, timeout=2.0)
                if fresh is not None:
                    self.vision = bool(fresh.vision)
        except Exception:
            self.vision = remote
        self.params = browser_generation(settings.config or {}, cap)

    @property
    def ready(self) -> bool:
        return bool(self.provider and self.model)

    def _answer(self, messages: List[Dict[str, Any]], on_thinking: Any, stop: Callable[[], bool]) -> str:
        if self.override is not None:
            return self.override(messages)
        if self.provider == "local_gguf":
            from ..core.engine import SimpleGGUFLoader
            loader = SimpleGGUFLoader()
            ok, err = loader.ensure_loaded(self.model)
            if not ok:
                raise ModelFailed(err or "Local model failed to load")
            return "".join(loader.stream_chat(messages, max_tokens=2048))
        from ..core.providers import stream_chat_completion
        text, _ = stream_chat_completion(
            provider_id=self.provider,
            model_id=self.model,
            messages=messages,
            api_key=self.api_key,
            generation_params=self.params,
            on_thinking=on_thinking,
            is_aborted=stop,
        )
        return text

    def ask(self, messages: List[Dict[str, Any]], stop: Callable[[], bool], on_thinking: Any = None) -> Dict[str, Any]:
        """The answer as an object; an unreadable one is asked for once more."""
        from ..core.resource_limits import is_summarization_error_text
        from .agent import _extract_json_obj

        text = ""
        for attempt in range(2):
            text = str(self._answer(messages, on_thinking, stop) or "").strip()
            if stop():
                return {}
            if self.override is None and text and is_summarization_error_text(text):
                raise ModelFailed(text)
            found = _extract_json_obj(text)
            if found:
                return found
            if attempt == 0:
                messages = messages + [
                    {"role": "assistant", "content": text[:2000] or "(empty)"},
                    {"role": "user", "content": UNREADABLE},
                ]
        if text and "{" not in text and "DSML" not in text:
            return {"action": "done", "summary": text}  # a plain report instead of the object
        raise ModelFailed(f"The model gave no readable answer: {text[:600] or '(empty)'}")


def actions_of(answer: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The actions of one answer; a single action may also stand at the top level."""
    listed = answer.get("actions")
    if isinstance(listed, dict):
        listed = [listed]
    if isinstance(listed, list):
        found = [a for a in listed if isinstance(a, dict) and a.get("action")]
        if found:
            return found[:20]
    return [answer] if answer.get("action") else []


def describe_page(eng: BrowserEngine, extra_text: str = "") -> str:
    """The page as the model gets it, next to the picture."""
    def line(e: Dict[str, Any]) -> str:
        kind = f" {e['type']}" if e.get("type") else ""
        out = f"  [{e['index']}] <{e['tag']}{kind}{e.get('id', '')}> {e.get('text', '')}".rstrip()
        if e.get("value"):
            out += f" = \"{e['value']}\""
        if e.get("options"):
            out += f" options: {', '.join(e['options'])}"
        if "checked" in e:
            out += " (checked)" if e["checked"] else " (not checked)"
        return out + (" (disabled)" if e.get("disabled") else "")

    elements = eng.elements or []
    seen = [line(e) for e in elements if not e.get("where")]
    away = [f"{line(e)} ({e['where']})" for e in elements if e.get("where")]
    pos = eng.scroll_pos or {}
    lines = [f"Current URL: {eng.url} | Title: {eng.title}"]
    if eng.http_status >= 400:
        lines.append(f"The server answered with HTTP {eng.http_status}.")
    place = f"Viewport: {eng.device} {eng.width}x{eng.height}"
    if pos.get("height", 0) > pos.get("view", 0) + 4:
        place += f" | Scrolled {pos.get('top', 0)} of {pos['height'] - pos['view']} px"
    lines.append(place)
    lines.append("Interactive elements in view:")
    lines += seen or ["  (none)"]
    if away:
        lines += ["Interactive elements outside the view:", *away]
    if eng.hidden_elements:
        lines.append(f"  ... and {eng.hidden_elements} more elements")
    lines.append(f"Text in view: {eng.text[:3000] or '(none)'}")
    if extra_text:
        lines.append(f"Text of the whole page:\n{extra_text}")
    errors = eng.all_errors[-8:]
    lines.append("Errors so far:")
    lines += [f"  - [{e['level']}] {e['text'][:240]}" for e in errors] or ["  (none)"]
    return "\n".join(lines)


def _number(value: Any) -> Optional[int]:
    try:
        return None if value in (None, "") else int(float(str(value).strip().strip("[]")))
    except ValueError:
        return None


def _flag(value: Any) -> bool:
    return value is True or str(value).strip().lower() in ("true", "1", "yes")


def _decimal(value: Any, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def perform(eng: BrowserEngine, act: Dict[str, Any], stop: Callable[[], bool]) -> Tuple[Dict[str, Any], str]:
    """Do one action. Returns its result and what to write in the list of steps."""
    name = str(act.get("action") or "").strip().lower()
    index, selector = _number(act.get("index")), str(act.get("selector") or "").strip()
    x, y = _number(act.get("x")), _number(act.get("y"))
    text = str(act.get("text") if act.get("text") is not None else "")
    named = {e["index"]: e.get("text") or e.get("id") or f"<{e['tag']}>" for e in eng.elements}
    label = str(named.get(index) or selector or (f"[{index}]" if index is not None else ""))[:40]
    if index is not None or selector:
        x = y = None
    before = (eng.url, eng.title, eng.page_sig())

    if name in ("click", "double_click", "hover") and index is None and not selector and (x is None or y is None):
        return {"success": False, "error": "say what to click with `index`, or with `x` and `y`"}, f"{name} failed"

    if name in ("click", "double_click"):
        double = name == "double_click" or _flag(act.get("double"))
        res = eng.click(index=index, selector=selector, x=x, y=y, double=double)
        done = f"{'Double-clicked' if double else 'Clicked'} {(res.get('clicked') or {}).get('label') or label or f'({x}, {y})'}"
    elif name == "hover":
        res = eng.hover(index=index, selector=selector, x=x, y=y)
        done = f"Pointed at {res.get('label') or label}"
    elif name in ("type", "fill", "input"):
        res = eng.type_text(text=text, index=index, selector=selector, submit=_flag(act.get("submit")), append=_flag(act.get("append")))
        done = f"Typed '{text[:40]}'" + (f" in {label}" if label else "") + (" and pressed Enter" if _flag(act.get("submit")) else "")
    elif name == "select":
        res = eng.select_option(text or str(act.get("option") or act.get("value") or ""), index=index, selector=selector)
        done = f"Chose '{res.get('typed') or text}'" + (f" in {label}" if label else "")
    elif name in ("press", "key"):
        key = str(act.get("key") or text)
        secs = _decimal(act.get("seconds"), 0.0)
        times = _number(act.get("times")) or 1
        res = eng.press(key, secs, times)
        done = f"Pressed {key}" + (f" for {secs:g} s" if secs else "") + (f" {times} times" if times > 1 else "")
    elif name == "drag":
        res = eng.drag(index=index, x=x, y=y, to_index=_number(act.get("to_index")), to_x=_number(act.get("to_x")), to_y=_number(act.get("to_y")))
        done = f"Dragged {res.get('label') or label}"
    elif name == "scroll":
        way = str(act.get("direction") or "down").lower()
        res = eng.scroll(direction=way, amount=_number(act.get("amount")) or 480, index=index)
        done = f"Scrolled {way}"
    elif name in ("open", "goto", "navigate"):
        target = str(act.get("url") or "").strip()
        if not target:
            return {"success": False, "error": "`url` is missing"}, "Open failed"
        first = target.split("/")[0].lower()
        relative = target.startswith(("?", "#", ".")) or "." not in first or first.endswith((".html", ".htm"))
        if "://" not in target and not first.startswith(("localhost", "about:")) and (relative or eng.url.startswith("file:")):
            target = urllib.parse.urljoin(eng.url, target)
        res = eng.open_url(target)
        done = f"Opened {eng.url} ({eng.title})" + (f", HTTP {eng.http_status}" if eng.http_status >= 400 else "")
    elif name == "back":
        res = eng.go_back()
        done = f"Went back to {eng.url}"
    elif name == "wait":
        secs = _decimal(act.get("seconds"), 1.5)
        res = eng.wait_seconds(secs, stop)
        done = f"Waited {res.get('waited', secs):.1f} s"
    elif name == "read":
        res = eng.read_text()
        done = "Read the whole page"
    elif name in ("set_viewport", "viewport", "device"):
        res = eng.set_viewport(device=str(act.get("device") or "mobile").strip().lower())
        done = f"Switched to {eng.device} ({eng.width}x{eng.height})"
    else:
        return {"success": False, "error": f"there is no action \"{name}\""}, "Unknown action"

    notes = eng.take_notes()
    if res.get("success") and name in _CHANGING:
        if eng.url != before[0]:
            notes.append(f"now at {eng.url}")
        if eng.title != before[1]:
            notes.append(f"the page title is now \"{eng.title[:80]}\"")
        elif eng.page_sig() == before[2]:
            notes.append("nothing on the page changed")
    if not res.get("success"):
        done = f"{name}{f' {label}' if label else ''} failed: {res.get('error') or 'unknown error'}"
    if notes:
        done += f" ({'; '.join(notes)})"
        res["noted"] = any("dialog" in n or " tab " in n for n in notes)
    return res, done


def perform_all(eng: BrowserEngine, acts: List[Dict[str, Any]], stop: Callable[[], bool],
                on_done: Callable[[Dict[str, Any], Dict[str, Any], str], None]) -> None:
    """Do the actions in order; the rest wait when one fails or the page is another one."""
    for pos, act in enumerate(acts):
        if stop():
            return
        page = eng.page_seq
        res, done = perform(eng, act, stop)
        rest = len(acts) - pos - 1
        moved = eng.page_seq != page or bool(res.get("noted"))
        if rest and (not res.get("success") or moved):
            done += f"; skipped the {rest} action{'s' if rest > 1 else ''} after it"
        on_done(act, res, done)
        if rest and (not res.get("success") or moved):
            return


class StallGuard:
    """Notices when the agent goes round in circles."""

    def __init__(self) -> None:
        self._last: Any = None
        self._still = 0
        self._same = 0
        self.warnings = 0
        self._views: set = set()
        self._looks = 0
        self.look_warnings = 0

    def only_looked(self, acts: List[Dict[str, Any]], eng: BrowserEngine) -> bool:
        """True when the agent keeps coming back to a page it has already seen."""
        view = hash(json.dumps([eng.url, eng.text, [(e["index"], e.get("value"), e.get("checked")) for e in eng.elements]]))
        names = {str(a.get("action")).strip().lower() for a in acts}
        picture = eng.page_sig()  # a game may move while its text stays the same
        looking = names <= {"scroll", "read", "wait", "hover"}
        again = names != {"wait"} and (view if looking else picture) in self._views
        self._views.update((view, picture))
        self._looks = self._looks + 1 if again else 0
        if self._looks < 2:
            return False
        self._looks = 0
        self.look_warnings += 1
        return True

    def check(self, acts: List[Dict[str, Any]], eng: BrowserEngine) -> bool:
        """True when these actions were already done and changed nothing."""
        doing = [{k: v for k, v in a.items() if k not in ("thought", "note", "summary")} for a in acts]
        page, words = eng.page_sig(), (eng.url, eng.text, len(eng.elements))
        last_doing, last_page, last_words = self._last or (None, None, None)
        self._same = self._same + 1 if (doing, words) == (last_doing, last_words) else 1
        self._still = self._still + 1 if (doing, page) == (last_doing, last_page) else 1
        self._last = (doing, page, words)
        # A moving picture never looks the same twice, so there it takes longer.
        if self._still >= 3 or self._same >= 10:
            self._still = self._same = 0
            self._last = None
            self.warnings += 1
            return True
        return False
