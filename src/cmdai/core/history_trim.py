"""Clear old tool results from the copy of the history that is sent to the model.

The saved session and the screen keep everything. Old results are replaced by a
short note that names the tool and its target, so the model can run it again.

Clearing changes the prompt prefix and so invalidates the provider's prompt
cache. It therefore happens in large batches, and the outcome depends only on
the messages: appending to the history gives the same prefix until the next
batch is due.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

KEEP_RECENT_CHARS = 60_000
CLEAR_AT_LEAST_CHARS = 60_000
KEEP_TOOL_USES = 3
MIN_CLEAR_CHARS = 800

# Small state the model still relies on, or schemas it needs to make a call.
KEPT_TOOLS = frozenset({
    "mcp", "todo", "scratch", "memory", "ask", "exit_plan_mode", "enter_plan_mode",
})

_MARK = "[cleared to save context: "
_CLEARED_RE = re.compile(r"\s*" + re.escape(_MARK) + r"\d+ characters[^\]]*\]\s*")
_XML_RESULT_RE = re.compile(
    r'<(tool_response|tool_result) name="([^"]+)">(.*?)</\1>', re.DOTALL
)
_XML_BODY_RE = re.compile(
    r"(<tool:(write|edit|multi_edit)\b[^>]*>)(.*?)(</tool:\2>)", re.DOTALL
)
_SAVED_RE = re.compile(r"Full output saved to: (\S.*)")
_FILE_RE = re.compile(r"^\s*File: (.+)$", re.MULTILINE)
_TARGET_KEYS = ("path", "cmd", "command", "query", "pattern", "url", "name", "target", "dir")
_BIG_ARG_TOOLS = frozenset({"write", "edit", "multi_edit"})


def is_cleared_text(value: Any) -> bool:
    """True when a tool argument is only the clearing note (a model copying it back)."""
    return isinstance(value, str) and bool(_CLEARED_RE.fullmatch(value))


def _note(chars: int, hint: str = "") -> str:
    return f"{_MARK}{chars} characters{hint}]"


def _result_note(tool: str, target: str, text: str) -> str:
    saved = _SAVED_RE.search(text)
    label = f"{tool} {target}".strip().replace("]", ")").replace("\n", " ")[:160]
    hint = f" from {label}"
    if saved:
        hint += f"; full output in {saved.group(1).strip()}"
    return _note(len(text), hint + "; call the tool again if you need it")


def _clear_xml_results(text: str) -> str:
    def repl(m: "re.Match[str]") -> str:
        tag, name, body = m.group(1), m.group(2), m.group(3)
        if name.lower() in KEPT_TOOLS or len(body) <= MIN_CLEAR_CHARS:
            return m.group(0)
        file_m = _FILE_RE.search(body[:400])
        note = _result_note(name, file_m.group(1).strip() if file_m else "", body)
        return f'<{tag} name="{name}">{note}</{tag}>'

    return _XML_RESULT_RE.sub(repl, text)


def _clear_value(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MIN_CLEAR_CHARS:
        return _note(len(value))
    if isinstance(value, list):
        return [_clear_value(v) for v in value]
    if isinstance(value, dict):
        return {k: (v if k == "path" else _clear_value(v)) for k, v in value.items()}
    return value


def _clear_call(tc: Dict[str, Any]) -> Dict[str, Any]:
    fn = tc.get("function") if isinstance(tc, dict) else None
    if not isinstance(fn, dict) or str(fn.get("name") or "").lower() not in _BIG_ARG_TOOLS:
        return tc
    raw = fn.get("arguments")
    if not isinstance(raw, str) or len(raw) <= MIN_CLEAR_CHARS:
        return tc
    try:
        parsed = json.loads(raw)
    except ValueError:
        return tc
    if not isinstance(parsed, dict):
        return tc
    return {**tc, "function": {**fn, "arguments": json.dumps(_clear_value(parsed), ensure_ascii=False)}}


def _call_target(tc: Any) -> Tuple[str, str]:
    fn = (tc.get("function") if isinstance(tc, dict) else None) or {}
    name = str(fn.get("name") or "")
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except (TypeError, ValueError):
        args = {}
    if isinstance(args, dict):
        for key in _TARGET_KEYS:
            if args.get(key):
                return name, str(args[key])
    return name, ""


def _cleared_message(msg: Any, targets: Dict[str, Tuple[str, str]]) -> Any:
    """Return a cleared copy of one message, or the same object when nothing applies."""
    if not isinstance(msg, dict) or msg.get("images"):
        return msg
    role = msg.get("role")
    content = msg.get("content")
    if role == "tool" and isinstance(content, str):
        name, target = targets.get(str(msg.get("tool_call_id") or ""), ("", ""))
        name = str(msg.get("name") or name or "tool")
        if name.lower() in KEPT_TOOLS or len(content) <= MIN_CLEAR_CHARS:
            return msg
        return {**msg, "content": _result_note(name, target, content)}
    if role == "user" and isinstance(content, str) and "<tool_res" in content:
        new = _clear_xml_results(content)
        return msg if new == content else {**msg, "content": new}
    if role == "assistant":
        out = msg
        tcs = msg.get("tool_calls")
        if isinstance(tcs, list) and tcs:
            new_tcs = [_clear_call(tc) for tc in tcs]
            if any(a is not b for a, b in zip(new_tcs, tcs)):
                out = {**out, "tool_calls": new_tcs}
        if isinstance(content, str) and "<tool:" in content:
            new = _XML_BODY_RE.sub(
                lambda m: m.group(0) if len(m.group(3)) <= MIN_CLEAR_CHARS
                else m.group(1) + _note(len(m.group(3))) + m.group(4),
                content,
            )
            if new != content:
                out = {**out, "content": new}
        return out
    return msg


def _size(msg: Any) -> int:
    if not isinstance(msg, dict):
        return 0
    content = msg.get("content")
    total = len(content) if isinstance(content, str) else 0
    for tc in msg.get("tool_calls") or []:
        fn = (tc.get("function") if isinstance(tc, dict) else None) or {}
        total += len(str(fn.get("arguments") or ""))
    return total


def trim_history(messages: List[Any]) -> Tuple[List[Any], int]:
    """Return (messages to send, number of leading messages that were cleared).

    The input list and its messages are never modified, and the result has the
    same length, so indexes stay valid.
    """
    targets: Dict[str, Tuple[str, str]] = {}
    for msg in messages:
        if isinstance(msg, dict):
            for tc in msg.get("tool_calls") or []:
                if isinstance(tc, dict) and tc.get("id"):
                    targets[str(tc["id"])] = _call_target(tc)

    cleared = [_cleared_message(m, targets) for m in messages]
    gains = [_size(m) - _size(c) if c is not m else 0 for m, c in zip(messages, cleared)]

    boundary = 0        # messages before this index are sent cleared
    tail = 0            # first message of the protected recent part
    tail_chars = 0
    pending = 0         # what clearing boundary..tail would save
    uses: List[int] = []  # indexes of assistant messages that were followed by results
    last_assistant = -1
    for i, msg in enumerate(messages):
        tail_chars += _size(msg)
        role = msg.get("role") if isinstance(msg, dict) else ""
        if role == "assistant":
            last_assistant = i
        elif last_assistant >= 0 and (not uses or uses[-1] != last_assistant) and (
            role == "tool" or "<tool_res" in str(msg.get("content") or "")[:4000]
        ):
            uses.append(last_assistant)
        # The latest results have not been seen by the model yet: always keep them.
        limit = uses[-KEEP_TOOL_USES] if len(uses) >= KEEP_TOOL_USES else 0
        while tail < limit and tail_chars > KEEP_RECENT_CHARS:
            tail_chars -= _size(messages[tail])
            pending += gains[tail]
            tail += 1
        if pending >= CLEAR_AT_LEAST_CHARS:
            boundary = tail
            pending = 0
    if boundary == 0:
        return list(messages), 0
    return cleared[:boundary] + list(messages[boundary:]), boundary


def trim_for_request(
    messages: List[Any], provider_id: str = "", config: Optional[Dict[str, Any]] = None
) -> Tuple[List[Any], int]:
    """`trim_history` unless it is switched off or the provider clears results itself."""
    if provider_id == "anthropic" or not trimming_enabled(config):
        return list(messages), 0
    return trim_history(messages)


def trimming_enabled(config: Optional[Dict[str, Any]] = None) -> bool:
    """Read the `session.trim_history` setting (on by default)."""
    if config is None:
        try:
            from .settings import get_settings

            config = get_settings().config
        except Exception:
            return True
    session = (config or {}).get("session")
    return bool(session.get("trim_history", True)) if isinstance(session, dict) else True
