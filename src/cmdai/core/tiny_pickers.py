"""Inline self-erasing prompt_toolkit pickers & viewers for `cmdai code tiny`.

Each picker mirrors its corresponding CMDAI CODE TUI modal 1:1 in behavior,
backend integration, and visual styling while rendering inline without taking
over the alternate screen (`full_screen=False, erase_when_done=True`).
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout.containers import ConditionalContainer, HSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.layout import Layout
from prompt_toolkit.layout.processors import AfterInput, BeforeInput, ConditionalProcessor
from prompt_toolkit.styles import Style

from ..agent.verifier import detect_verify_commands
from .capabilities import (
    REASONING_EFFORT_MAP,
    budget_for,
    clean_model_name,
    cycle_order,
    effort_budget_field,
    get_model_capability,
    is_local_provider,
    normalize_level,
)
from .file_kinds import color_for
from .project_scope import compute_single_file_diff, list_safe_changed_files
from .providers import PROVIDERS_CATALOG, fetch_remote_models, has_reasoning

try:
    from .providers import load_custom_providers
except ImportError:  # pragma: no cover
    load_custom_providers = None  # type: ignore[assignment]


SPINNER_FRAMES = ["⌬", "✻"]
LOCAL_PROVIDERS = ("local_gguf", "ollama", "lmstudio", "vllm")
LOCAL_SECTION_ORDER = ("local_gguf", "localllmapi", "ollama", "lmstudio", "vllm")
KEYLESS = ("openrouter",) + LOCAL_PROVIDERS

_PICKER_STYLE = Style.from_dict({
    "title": "#e6edf3 bold",
    "prompt": "#58a6ff bold",
    "placeholder": "#6e7681",
    "section": "#8b949e",
    "dim": "#6e7681",
    "active": "#58a6ff bold",
    "free": "#7ee787",
    "custom": "#79c0ff",
    "warn": "#d29922",
    "err": "#f85149 bold",
    "item": "#e6edf3",
    "sel-bg": "bg:#1c2430",
    "sel-item": "bg:#1c2430 #e6edf3 bold",
    "sel-active": "bg:#1c2430 #79c0ff bold",
    "sel-dim": "bg:#1c2430 #c9d1d9",
    "sel-free": "bg:#1c2430 #7ee787",
    "sel-err": "bg:#1c2430 #f85149 bold",
    "diff-add": "#3fb950",
    "diff-del": "#f85149",
    "diff-hunk": "#79c0ff",
    "diff-hdr": "#8b949e bold",
    "diff-ctx": "#8b949e",
    "mode-auto": "#3fb950 bold",
    "mode-plan": "#d29922 bold",
    "mode-code": "#58a6ff bold",
})


def _safe_hex_color(color: str, fallback: str = "#8b949e") -> str:
    c = str(color or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", c):
        return c
    return fallback


def _provider_display_name(provider_id: str) -> str:
    pid = str(provider_id or "").strip().lower()
    if pid == "orchestrator":
        return "Orchestrator"
    info = PROVIDERS_CATALOG.get(pid)
    if info and getattr(info, "name", ""):
        return str(info.name)
    return pid.upper() if pid else "Model"


def _is_free_model(item: Dict[str, Any]) -> bool:
    i_id = str(item.get("id") or "").lower()
    i_name = str(item.get("name") or "").lower()
    i_badge = str(item.get("badge") or "").lower()
    return any("free" in s for s in (i_id, i_name, i_badge))


def _unusable_note(item: Dict[str, Any]) -> str:
    badge = str(item.get("badge") or "")
    for part in badge.split(" · "):
        if part.upper().startswith("UNUSABLE"):
            return part
    return ""


def _short_model_label(model_id: str, max_len: int = 28) -> str:
    raw = str(model_id or "").strip()
    if "/" in raw:
        raw = raw.split("/")[-1]
    if len(raw) <= max_len:
        return raw
    return raw[: max_len - 1] + "…"


def _scroll_window(
    rows: List[Tuple[str, Any, Any]],
    sel_row: Optional[int],
    max_rows: int = 14,
) -> List[Tuple[str, Any, Any]]:
    if len(rows) <= max_rows:
        return rows
    anchor = sel_row or 0
    start = max(0, min(len(rows) - max_rows, anchor - max_rows // 2))
    if start > 0 and rows[start - 1][0] in ("hdr", "spacer") and start == 1:
        start = 0
    return rows[start : start + max_rows]


# ---------------------------------------------------------------------------
# /models — 1:1 inline ModelSelectModal (Providers -> Models / Orchestrator)
# ---------------------------------------------------------------------------

def build_models_picker_app(
    sess: Any,
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Tuple[Application, Dict[str, Any]]:
    """Create a 2-level inline model picker matching TUI ModelSelectModal."""
    if load_custom_providers is not None:
        try:
            load_custom_providers()
        except Exception:
            pass

    search_buf = Buffer(multiline=False)
    if not hasattr(sess, "_cached_provider_models"):
        sess._cached_provider_models = {}
    if not hasattr(sess, "_cached_fetched_at"):
        sess._cached_fetched_at = {}
    provider_models: Dict[str, List[Dict[str, Any]]] = sess._cached_provider_models
    fetched_at: Dict[str, float] = sess._cached_fetched_at
    fetching_providers: set = set()
    failed_providers: set = set()

    state: Dict[str, Any] = {
        "view": "providers",  # "providers" | "models" | "orchestrator"
        "selected_provider": "",
        "last_provider_id": sess.provider if sess.provider != "orchestrator" else "__orchestrator__",
        "sel": 0,
        "spin_idx": 0,
        "closed": False,
        "rows_cache": [],
    }

    def _ordered_providers() -> List[Tuple[str, Any]]:
        pinned_ids = [pid for pid in LOCAL_SECTION_ORDER if pid in PROVIDERS_CATALOG]
        pinned = [(pid, PROVIDERS_CATALOG[pid]) for pid in pinned_ids]
        rest = sorted(
            ((pid, info) for pid, info in PROVIDERS_CATALOG.items() if pid not in LOCAL_SECTION_ORDER),
            key=lambda kv: str(getattr(kv[1], "name", kv[0])).lower(),
        )
        return pinned + rest

    def _merged_models_for(pid: str) -> List[Dict[str, Any]]:
        base = list(provider_models.get(pid, []))
        known = {str(m.get("id")) for m in base if m.get("id")}
        custom_entries: List[Dict[str, Any]] = []
        for cm in sess.settings.get_custom_models(pid):
            cid = str(cm or "").strip()
            if cid and cid not in known:
                known.add(cid)
                custom_entries.append({
                    "id": cid,
                    "name": cid,
                    "badge": "custom",
                    "thinking": has_reasoning(pid, cid) or False,
                })
        return custom_entries + base

    def _get_recent_models(limit: int = 3) -> List[Tuple[str, str]]:
        prefs = sess.settings.config.get("model_selector") or {}
        raw_recent = prefs.get("recent") if isinstance(prefs, dict) else []
        out: List[Tuple[str, str]] = []
        seen = set()
        if isinstance(raw_recent, list):
            for entry in raw_recent:
                s = str(entry or "").strip()
                if "::" not in s:
                    continue
                pid, mid = s.split("::", 1)
                pid, mid = pid.strip(), mid.strip()
                if (pid == "orchestrator" or pid in PROVIDERS_CATALOG) and mid and (pid, mid) not in seen:
                    seen.add((pid, mid))
                    out.append((pid, mid))
                    if len(out) >= limit:
                        return out
        if not out and sess.provider and sess.model and (sess.provider in PROVIDERS_CATALOG or sess.provider == "orchestrator"):
            out.append((sess.provider, sess.model))
        return out[:limit]

    def _state_text(pid: str) -> Tuple[str, str]:
        if pid in fetching_providers:
            return ("loading", "class:active")
        merged = _merged_models_for(pid)
        count = len(merged)
        key = sess.settings.get_api_key(pid)
        from_catalog = count > 0 and all(m.get("from_catalog") for m in merged)
        if count:
            parts = [f"{count} models"]
            if from_catalog:
                parts.append("catalog")
            elif pid in LOCAL_PROVIDERS or pid == "localllmapi":
                parts.append("local")
            elif key:
                parts.append("key set")
            elif pid not in KEYLESS:
                parts.append("no key")
            return (" · ".join(parts), "class:free")
        if pid == "huggingface":
            return ("add model", "class:dim")
        if not key and pid not in KEYLESS:
            return ("no key", "class:dim")
        if pid in failed_providers:
            return ("no answer", "class:warn")
        return ("", "class:dim")

    def _build_rows() -> Tuple[List[Tuple[str, Any, Any]], List[Any], Optional[int]]:
        """Return (display_rows, selectable_payloads, selected_display_row)."""
        term = search_buf.text.strip().lower()
        view = state["view"]
        rows: List[Tuple[str, Any, Any]] = []
        selectables: List[Any] = []

        if view == "providers":
            recent_items = []
            for pid, mid in _get_recent_models(limit=3):
                if pid == "orchestrator":
                    preset = sess.settings.get_orchestrator_preset(mid)
                    if not preset:
                        continue
                    pname = "orchestrator"
                    search_lbl = str(preset.get("name") or mid).lower()
                else:
                    pinfo = PROVIDERS_CATALOG.get(pid)
                    pname = pinfo.name.lower() if pinfo else pid.lower()
                    search_lbl = mid.lower()
                if term and term not in search_lbl and term not in mid.lower() and term not in pid.lower() and term not in pname:
                    continue
                recent_items.append((pid, mid))

            local_items = []
            cloud_items = []
            for pid, pinfo in _ordered_providers():
                if term and term not in pid.lower() and term not in pinfo.name.lower():
                    continue
                if pid in LOCAL_SECTION_ORDER:
                    local_items.append((pid, pinfo))
                else:
                    cloud_items.append((pid, pinfo))

            has_section = False

            def _add_spacer() -> None:
                if has_section:
                    rows.append(("spacer", None, ""))

            if recent_items:
                _add_spacer()
                rows.append(("hdr", None, "Recent"))
                for pid, mid in recent_items:
                    idx = len(selectables)
                    selectables.append(("recent", pid, mid))
                    rows.append(("recent", idx, (pid, mid)))
                has_section = True

            if not term or any(term in kw for kw in ("orchestrator", "planner", "coder")):
                _add_spacer()
                rows.append(("hdr", None, "Orchestrator"))
                idx = len(selectables)
                selectables.append(("orchestrator_menu", "__orchestrator__", ""))
                rows.append(("orch_menu", idx, "__orchestrator__"))
                has_section = True

            if local_items:
                _add_spacer()
                rows.append(("hdr", None, "Local"))
                for pid, pinfo in local_items:
                    idx = len(selectables)
                    selectables.append(("provider", pid, pinfo))
                    rows.append(("provider", idx, (pid, pinfo)))
                has_section = True

            if cloud_items:
                _add_spacer()
                rows.append(("hdr", None, "Providers"))
                for pid, pinfo in cloud_items:
                    idx = len(selectables)
                    selectables.append(("provider", pid, pinfo))
                    rows.append(("provider", idx, (pid, pinfo)))
                has_section = True

            if not selectables:
                rows.append(("empty", None, "No matching providers"))

        elif view == "orchestrator":
            presets = sess.settings.get_orchestrator_presets()
            shown = [
                p for p in presets
                if not term
                or term in str(p.get("name") or "").lower()
                or term in str(p.get("planner_model") or "").lower()
                or term in str(p.get("coder_model") or "").lower()
            ]
            rows.append(("hdr", None, "Orchestrator Configurations"))
            if not shown:
                msg = "No matching configurations." if term else "No Orchestrator configurations yet."
                rows.append(("empty", None, msg))
            else:
                for p in shown:
                    idx = len(selectables)
                    selectables.append(("orch_use", p, ""))
                    rows.append(("orch_item", idx, p))

        elif view == "models":
            pid = state["selected_provider"]
            pname = _provider_display_name(pid)
            rows.append(("hdr", None, pname))
            models = _merged_models_for(pid)
            shown = [
                m for m in models
                if not term
                or term in str(m.get("id") or "").lower()
                or term in str(m.get("name") or "").lower()
            ]
            shown.sort(
                key=lambda m: (
                    0 if m.get("badge") == "custom" else (1 if _is_free_model(m) else 2),
                    str(m.get("id") or m.get("name") or "").lower(),
                )
            )
            fetching = pid in fetching_providers
            if shown:
                for m in shown:
                    idx = len(selectables)
                    selectables.append(("model", pid, m))
                    rows.append(("model", idx, m))
                if fetching:
                    spin = SPINNER_FRAMES[state["spin_idx"] % len(SPINNER_FRAMES)]
                    rows.append(("loading", None, f"{spin} loading more..."))
            elif fetching:
                spin = SPINNER_FRAMES[state["spin_idx"] % len(SPINNER_FRAMES)]
                rows.append(("loading", None, f"{spin} loading"))
            else:
                if pid == "huggingface":
                    msg = "This provider publishes no list."
                elif pid in LOCAL_PROVIDERS:
                    msg = "Nothing found on this machine."
                elif not sess.settings.get_api_key(pid) and pid not in KEYLESS:
                    msg = "No API key set. Press F5 after setting a key."
                elif pid in failed_providers:
                    msg = "No answer from the provider."
                else:
                    msg = "Nothing matches that search."
                rows.append(("empty", None, msg))

        if selectables:
            state["sel"] = max(0, min(len(selectables) - 1, int(state["sel"])))
        else:
            state["sel"] = 0

        sel_row: Optional[int] = None
        for r_i, (_kind, idx, _data) in enumerate(rows):
            if idx is not None and idx == state["sel"]:
                sel_row = r_i
                break

        state["rows_cache"] = selectables
        return rows, selectables, sel_row

    def _render_header():
        view = state["view"]
        if view == "models":
            title = _provider_display_name(state["selected_provider"])
            hint = "backspace · esc"
        elif view == "orchestrator":
            title = "Orchestrator"
            hint = "backspace · esc"
        else:
            title = "Select Provider"
            hint = "esc"
        pad = max(2, 54 - len(title) - len(hint))
        return [
            ("class:title", f"  {title}"),
            ("class:dim", " " * pad + hint),
        ]

    def _render_list():
        rows, _selectables, sel_row = _build_rows()
        win = _scroll_window(rows, sel_row, max_rows=14)
        frags: List[Tuple[str, str]] = []
        for r_i, (kind, idx, data) in enumerate(win):
            if kind == "spacer":
                frags.append(("", " "))
            elif kind == "hdr":
                frags.append(("class:section", f"  {data}"))
            elif kind == "empty":
                frags.append(("class:dim", f"  {data}"))
            elif kind == "loading":
                frags.append(("class:active", f"  {data}"))
            elif kind == "recent":
                pid, mid = data
                is_sel = idx == state["sel"]
                is_act = (pid == sess.provider) and (mid == sess.model)
                if pid == "orchestrator":
                    preset = sess.settings.get_orchestrator_preset(mid)
                    disp_name = str(preset.get("name") or mid) if preset else mid
                    pname = "Orchestrator"
                else:
                    disp_name = mid
                    pname = _provider_display_name(pid)
                bullet = "• " if is_act else "  "
                bg = "class:sel-bg" if is_sel else ""
                frags.append(("class:sel-active" if is_sel and is_act else ("class:active" if is_act else (bg or "class:item")), f"  {bullet}"))
                frags.append(("class:sel-active" if is_sel and is_act else ("class:active" if is_act else ("class:sel-item" if is_sel else "class:item")), disp_name))
                frags.append(("class:sel-dim" if is_sel else "class:dim", f"  {pname}"))
            elif kind == "orch_menu":
                is_sel = idx == state["sel"]
                is_act = sess.provider == "orchestrator"
                presets = sess.settings.get_orchestrator_presets()
                bullet = "• " if is_act else "  "
                lbl = ("1 config" if len(presets) == 1 else f"{len(presets)} configs") if presets else "no configs"
                frags.append(("class:sel-active" if is_sel and is_act else ("class:active" if is_act else ("class:sel-item" if is_sel else "class:item")), f"  {bullet}Orchestrator"))
                if is_act and presets:
                    frags.append(("class:sel-free" if is_sel else "class:free", f"  {lbl}"))
                else:
                    frags.append(("class:sel-dim" if is_sel else "class:dim", f"  {lbl}"))
            elif kind == "provider":
                pid, pinfo = data
                is_sel = idx == state["sel"]
                is_act = pid == sess.provider
                bullet = "• " if is_act else "  "
                st_txt, st_cls = _state_text(pid)
                frags.append(("class:sel-active" if is_sel and is_act else ("class:active" if is_act else ("class:sel-item" if is_sel else "class:item")), f"  {bullet}{pinfo.name}"))
                if st_txt:
                    if is_sel:
                        use_cls = "class:sel-free" if st_cls == "class:free" else "class:sel-dim"
                    else:
                        use_cls = st_cls
                    frags.append((use_cls, f"  {st_txt}"))
            elif kind == "orch_item":
                p = data
                pid = str(p.get("id") or "")
                pname = str(p.get("name") or pid)
                p_short = _short_model_label(str(p.get("planner_model") or ""), 24)
                c_short = _short_model_label(str(p.get("coder_model") or ""), 24)
                is_sel = idx == state["sel"]
                is_act = (sess.provider == "orchestrator") and (sess.model == pid)
                bullet = "• " if is_act else "  "
                frags.append(("class:sel-active" if is_sel and is_act else ("class:active" if is_act else ("class:sel-item" if is_sel else "class:item")), f"  {bullet}{pname}"))
                frags.append(("class:sel-dim" if is_sel else "class:dim", f"  {p_short} → {c_short}"))
            elif kind == "model":
                m = data
                mid = str(m.get("id") or m.get("name") or "")
                pid = state["selected_provider"]
                is_sel = idx == state["sel"]
                is_act = (pid == sess.provider) and (mid == sess.model)
                bullet = "• " if is_act else "  "
                frags.append(("class:sel-active" if is_sel and is_act else ("class:active" if is_act else ("class:sel-item" if is_sel else "class:item")), f"  {bullet}{mid}"))
                if _is_free_model(m):
                    frags.append(("class:sel-free" if is_sel else "class:free", "  free"))
                elif m.get("badge") == "custom":
                    frags.append(("class:sel-active" if is_sel else "class:custom", "  custom"))
                if _unusable_note(m):
                    frags.append(("class:sel-err" if is_sel else "class:err", "  unusable"))

            if r_i < len(win) - 1:
                frags.append(("", "\n"))
        return frags

    def _render_footer():
        view = state["view"]
        if view == "providers":
            txt = "  ↑↓ Navigate  ·  Enter Open  ·  Type to filter  ·  Esc Cancel"
        else:
            txt = "  ↑↓ Navigate  ·  Enter Select  ·  F5 Refresh  ·  Backspace Back  ·  Esc Cancel"
        return [("class:dim", txt)]

    def _placeholder_text() -> str:
        view = state["view"]
        if view == "models":
            return f"Search {_provider_display_name(state['selected_provider'])} models..."
        if view == "orchestrator":
            return "Search configurations..."
        return "Search providers..."

    app_holder: Dict[str, Application] = {}
    loop_holder: Dict[str, Any] = {"loop": None}

    def _safe_invalidate() -> None:
        if state["closed"]:
            return
        app = app_holder.get("app")
        if app is not None:
            try:
                lp = loop_holder.get("loop")
                if lp is not None and app.is_running:
                    lp.call_soon_threadsafe(app.invalidate)
                else:
                    app.invalidate()
            except Exception:
                pass

    def _fetch_provider(pid: str, silent: bool = False) -> None:
        if pid in fetching_providers or pid not in PROVIDERS_CATALOG:
            return
        fetching_providers.add(pid)
        failed_providers.discard(pid)
        if not silent:
            _safe_invalidate()

        def _worker() -> None:
            try:
                key = sess.settings.get_api_key(pid) or ""
                models = fetch_remote_models(pid, key)
            except Exception:
                models = []
            finally:
                fetching_providers.discard(pid)

            if models:
                provider_models[pid] = models
                failed_providers.discard(pid)
            elif not provider_models.get(pid):
                failed_providers.add(pid)
            fetched_at[pid] = time.time()
            _safe_invalidate()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_search_changed(_b) -> None:
        state["sel"] = 0
        _build_rows()

    search_buf.on_text_changed += _on_search_changed

    def _go_back_to_providers() -> None:
        target = state.get("last_provider_id") or ""
        state["view"] = "providers"
        state["selected_provider"] = ""
        search_buf.text = ""
        _build_rows()
        selectables = state["rows_cache"]
        new_sel = 0
        for i, payload in enumerate(selectables):
            if payload[0] == "provider" and payload[1] == target:
                new_sel = i
                break
            if payload[0] == "orchestrator_menu" and target == "__orchestrator__":
                new_sel = i
                break
        state["sel"] = new_sel

    kb = KeyBindings()

    @kb.add("up")
    def _up(ev) -> None:
        selectables = state["rows_cache"]
        if selectables:
            state["sel"] = (int(state["sel"]) - 1) % len(selectables)
            ev.app.invalidate()

    @kb.add("down")
    def _down(ev) -> None:
        selectables = state["rows_cache"]
        if selectables:
            state["sel"] = (int(state["sel"]) + 1) % len(selectables)
            ev.app.invalidate()

    @kb.add("f5")
    def _refresh(ev) -> None:
        if state["view"] == "models" and state["selected_provider"]:
            _fetch_provider(state["selected_provider"], silent=False)
        elif state["view"] == "providers":
            for pid in LOCAL_SECTION_ORDER:
                if pid in PROVIDERS_CATALOG:
                    _fetch_provider(pid, silent=True)

    @kb.add("backspace")
    def _backspace(ev) -> None:
        if search_buf.text:
            search_buf.delete_before_cursor(1)
            return
        if state["view"] in ("models", "orchestrator"):
            _go_back_to_providers()
            ev.app.invalidate()

    @kb.add("enter")
    def _enter(ev) -> None:
        selectables = state["rows_cache"]
        if not selectables:
            return
        sel = max(0, min(len(selectables) - 1, int(state["sel"])))
        kind, a, b = selectables[sel]

        if kind == "recent":
            pid, mid = a, b
            if pid == "orchestrator":
                preset = sess.settings.get_orchestrator_preset(mid)
                disp = str(preset.get("name") or mid) if preset else mid
            else:
                disp = clean_model_name(mid)
            ev.app.exit(result={
                "provider_id": pid,
                "provider_name": _provider_display_name(pid),
                "model_id": mid,
                "display_name": disp,
            })
            return

        if kind == "orchestrator_menu":
            state["last_provider_id"] = "__orchestrator__"
            state["view"] = "orchestrator"
            search_buf.text = ""
            state["sel"] = 0
            ev.app.invalidate()
            return

        if kind == "provider":
            pid = a
            state["last_provider_id"] = pid
            state["selected_provider"] = pid
            state["view"] = "models"
            search_buf.text = ""
            state["sel"] = 0
            if pid not in fetched_at or (time.time() - float(fetched_at.get(pid) or 0.0)) > 60.0:
                _fetch_provider(pid, silent=False)
            ev.app.invalidate()
            return

        if kind == "orch_use":
            preset = a
            pid_str = str(preset.get("id") or "")
            pname = str(preset.get("name") or pid_str)
            ev.app.exit(result={
                "provider_id": "orchestrator",
                "provider_name": "Orchestrator",
                "model_id": pid_str,
                "display_name": pname,
            })
            return

        if kind == "model":
            pid = a
            m = b
            mid = str(m.get("id") or m.get("name") or "")
            ev.app.exit(result={
                "provider_id": pid,
                "provider_name": _provider_display_name(pid),
                "model_id": mid,
                "display_name": clean_model_name(mid),
            })

    @kb.add("escape")
    def _esc(ev) -> None:
        if state["view"] in ("models", "orchestrator"):
            _go_back_to_providers()
            ev.app.invalidate()
            return
        ev.app.exit(result=None)

    @kb.add("c-c")
    def _ctrl_c(ev) -> None:
        ev.app.exit(result=None)

    # Pre-select first selectable row (Recent / Orchestrator at top), just like ModelSelectModal
    _build_rows()
    state["sel"] = 0

    # Prefetch local + active + configured-key providers in background
    for pid in LOCAL_SECTION_ORDER:
        if pid in PROVIDERS_CATALOG:
            _fetch_provider(pid, silent=True)
    if sess.provider and sess.provider != "orchestrator" and sess.provider in PROVIDERS_CATALOG:
        _fetch_provider(sess.provider, silent=True)
    if "openrouter" in PROVIDERS_CATALOG:
        _fetch_provider("openrouter", silent=True)

    hdr_win = Window(content=FormattedTextControl(_render_header), height=1, dont_extend_height=True)
    search_win = Window(
        content=BufferControl(
            buffer=search_buf,
            input_processors=[
                BeforeInput([("class:prompt", "  › ")]),
                ConditionalProcessor(
                    AfterInput(lambda: [("class:placeholder", _placeholder_text())]),
                    Condition(lambda: not search_buf.text),
                ),
            ],
        ),
        height=1,
        dont_extend_height=True,
    )
    list_win = Window(
        content=FormattedTextControl(_render_list),
        height=Dimension(min=1, max=14),
        dont_extend_height=True,
    )
    spacer_win = Window(height=1, char=" ")
    hint_win = Window(content=FormattedTextControl(_render_footer), height=1, dont_extend_height=True)

    app = Application(
        layout=Layout(HSplit([hdr_win, search_win, list_win, spacer_win, hint_win])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    app_holder["app"] = app

    def _on_pre_run() -> None:
        try:
            import asyncio as _asyncio
            loop_holder["loop"] = _asyncio.get_running_loop()
        except Exception:
            pass

    app.pre_run_callables.append(_on_pre_run)
    return app, state


def pick_model_inline(
    sess: Any,
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Optional[Dict[str, str]]:
    """Run the 2-level inline `/models` selector."""
    app, state = build_models_picker_app(sess, pt_input=pt_input, pt_output=pt_output)
    try:
        return app.run()
    finally:
        state["closed"] = True


# ---------------------------------------------------------------------------
# /thinking — 1:1 inline ThinkingModal
# ---------------------------------------------------------------------------

def get_thinking_capability_info(sess: Any) -> Tuple[str, str, str, Any, List[str], str]:
    """Return (eff_prov, eff_mod, disp_mod, cap, levels, wire_note_plain)."""
    eff_prov, eff_mod, disp_mod = sess.resolve_effective_model()
    cap = get_model_capability(eff_mod, eff_prov)
    levels = cycle_order(cap.levels) if (cap and cap.thinking) else []
    if not levels:
        return eff_prov, eff_mod, disp_mod, cap, [], ""

    context = cap.context_limit if cap else 0
    style = cap.param_style if cap else ""
    if is_local_provider(eff_prov) and context > 0:
        max_b = budget_for(eff_prov, "max", context)
        wire = f"reasoning tokens capped at {max_b:,} (model context: {context:,})"
    elif style == "budget_tokens":
        wire = "sends: thinking.budget_tokens - standard Anthropic Claude ladder"
    elif style == "chat_template_kwargs":
        wire = "sends: thinking_budget - standard reasoning ladder"
    elif style == "reasoning_effort":
        field = effort_budget_field(eff_prov)
        if field == "__nested_reasoning__":
            wire = "sends: reasoning.effort + reasoning.max_tokens"
        elif field:
            wire = f"sends: reasoning_effort + {field}"
        else:
            wire = "sends: reasoning_effort (OpenAI format: low / medium / high)"
    else:
        wire = "this model reasons on its own; no level is sent"
    return eff_prov, eff_mod, disp_mod, cap, levels, wire


def build_thinking_picker_app(
    sess: Any,
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Tuple[Optional[Application], Dict[str, Any]]:
    """Create inline ThinkingModal picker, or (None, info) if model does not reason."""
    eff_prov, eff_mod, disp_mod, cap, levels, wire_note = get_thinking_capability_info(sess)
    if not levels:
        return None, {"disp_mod": disp_mod}

    search_buf = Buffer(multiline=False)
    current_norm = normalize_level(sess.thinking_level or (cap.default_level if cap else "")) or levels[0]
    if current_norm not in levels:
        current_norm = levels[0]

    state: Dict[str, Any] = {
        "sel": levels.index(current_norm) if current_norm in levels else 0,
        "levels": levels,
    }

    def _filtered() -> List[str]:
        term = search_buf.text.strip().lower()
        if not term:
            return levels
        return [lvl for lvl in levels if term in lvl]

    def _on_search_changed(_b) -> None:
        state["sel"] = 0

    search_buf.on_text_changed += _on_search_changed

    def _render_list():
        items = _filtered()
        if not items:
            return [("class:dim", "  nothing matches")]
        sel = max(0, min(len(items) - 1, int(state["sel"])))
        state["sel"] = sel
        style = cap.param_style if cap else ""
        context = cap.context_limit if cap else 0

        frags: List[Tuple[str, str]] = []
        for idx, name in enumerate(items):
            is_sel = idx == sel
            is_act = name == current_norm
            bullet = "• " if is_act else "  "
            n_cls = "class:sel-active" if is_sel and is_act else ("class:active" if is_act else ("class:sel-item" if is_sel else "class:item"))
            d_cls = "class:sel-dim" if is_sel else "class:dim"
            frags.append((n_cls, f"  {bullet}{name}"))

            budget = budget_for(eff_prov, name, context)
            if style == "reasoning_effort":
                effort = REASONING_EFFORT_MAP.get(name, name)
                extra = f"   effort: {effort}"
                if budget:
                    extra += f" ({budget:,} tokens)"
                frags.append((d_cls, extra))
            elif budget:
                frags.append((d_cls, f"   {budget:,} tokens"))
            if is_act:
                frags.append(("class:sel-active" if is_sel else "class:active", "   current"))
            if idx < len(items) - 1:
                frags.append(("", "\n"))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    def _up(ev) -> None:
        items = _filtered()
        if items:
            state["sel"] = (int(state["sel"]) - 1) % len(items)
            ev.app.invalidate()

    @kb.add("down")
    def _down(ev) -> None:
        items = _filtered()
        if items:
            state["sel"] = (int(state["sel"]) + 1) % len(items)
            ev.app.invalidate()

    @kb.add("c-t")
    def _next_lvl(ev) -> None:
        items = _filtered()
        if items:
            state["sel"] = (int(state["sel"]) + 1) % len(items)
            ev.app.invalidate()

    @kb.add("enter")
    def _enter(ev) -> None:
        items = _filtered()
        if items:
            sel = max(0, min(len(items) - 1, int(state["sel"])))
            ev.app.exit(result=items[sel])

    @kb.add("escape")
    @kb.add("c-c")
    def _cancel(ev) -> None:
        ev.app.exit(result=None)

    hdr_win = Window(
        content=FormattedTextControl([
            ("class:title", "  Thinking level"),
            ("class:dim", f"  ·  {disp_mod}"),
        ]),
        height=1,
        dont_extend_height=True,
    )
    search_win = Window(
        content=BufferControl(
            buffer=search_buf,
            input_processors=[
                BeforeInput([("class:prompt", "  › ")]),
                ConditionalProcessor(
                    AfterInput([("class:placeholder", "Type to filter levels, or pick one...")]),
                    Condition(lambda: not search_buf.text),
                ),
            ],
        ),
        height=1,
        dont_extend_height=True,
    )
    list_win = Window(
        content=FormattedTextControl(_render_list),
        height=Dimension(min=1, max=8),
        dont_extend_height=True,
    )
    wire_win = Window(
        content=FormattedTextControl([("class:dim", f"  {wire_note}")]),
        height=1,
        dont_extend_height=True,
    )
    hint_win = Window(
        content=FormattedTextControl([("class:dim", "  ↑↓ Navigate  ·  Enter Select  ·  Ctrl+T Next level  ·  Esc Cancel")]),
        height=1,
        dont_extend_height=True,
    )

    app = Application(
        layout=Layout(HSplit([hdr_win, search_win, list_win, Window(height=1, char=" "), wire_win, hint_win])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    return app, state


def pick_thinking_inline(
    sess: Any,
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Tuple[Optional[str], str]:
    """Run inline `/thinking` picker. Returns (chosen_level_or_none, non_reasoning_model_name_if_unsupported)."""
    app, info = build_thinking_picker_app(sess, pt_input=pt_input, pt_output=pt_output)
    if app is None:
        return None, str(info.get("disp_mod") or "This model")
    return app.run(), ""


# ---------------------------------------------------------------------------
# /mode — inline mode selector
# ---------------------------------------------------------------------------

_MODES_META = [
    ("auto", "mode-auto", "Autonomous read, edit, and command execution"),
    ("plan", "mode-plan", "Read-only exploration and architecture planning"),
    ("code", "mode-code", "Focused code edits and implementation"),
]


def pick_mode_inline(
    sess: Any,
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Optional[str]:
    """Run inline `/mode` selector."""
    names = [m[0] for m in _MODES_META]
    state = {"sel": names.index(sess.mode) if sess.mode in names else 0}

    def _render_list():
        frags: List[Tuple[str, str]] = []
        for idx, (m_name, m_cls, desc) in enumerate(_MODES_META):
            is_sel = idx == state["sel"]
            is_act = m_name == sess.mode
            bullet = "• " if is_act else "  "
            frags.append(("class:sel-active" if is_sel and is_act else (f"class:{m_cls}" if is_act else ("class:sel-item" if is_sel else "class:item")), f"  {bullet}{m_name:<8}"))
            frags.append(("class:sel-dim" if is_sel else "class:dim", desc))
            if is_act:
                frags.append(("class:sel-active" if is_sel else "class:active", "   current"))
            if idx < len(_MODES_META) - 1:
                frags.append(("", "\n"))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    def _up(ev) -> None:
        state["sel"] = (state["sel"] - 1) % len(_MODES_META)
        ev.app.invalidate()

    @kb.add("down")
    def _down(ev) -> None:
        state["sel"] = (state["sel"] + 1) % len(_MODES_META)
        ev.app.invalidate()

    @kb.add("enter")
    def _enter(ev) -> None:
        ev.app.exit(result=_MODES_META[state["sel"]][0])

    @kb.add("escape")
    @kb.add("c-c")
    def _cancel(ev) -> None:
        ev.app.exit(result=None)

    app = Application(
        layout=Layout(HSplit([
            Window(content=FormattedTextControl([("class:title", "  Agent mode")]), height=1, dont_extend_height=True),
            Window(content=FormattedTextControl(_render_list), height=len(_MODES_META), dont_extend_height=True),
            Window(height=1, char=" "),
            Window(content=FormattedTextControl([("class:dim", "  ↑↓ Navigate  ·  Enter Select  ·  Esc Cancel")]), height=1, dont_extend_height=True),
        ])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    return app.run()


# ---------------------------------------------------------------------------
# /add & /drop — 1:1 inline FilePickerModal & pinned file dropper
# ---------------------------------------------------------------------------

def pick_file_inline(
    sess: Any,
    workspace_files: List[str],
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Optional[str]:
    """Run inline searchable file picker matching TUI FilePickerModal."""
    search_buf = Buffer(multiline=False)
    state: Dict[str, Any] = {"sel": 0}

    def _filtered() -> List[str]:
        term = search_buf.text.strip().lower().replace("\\", "/")
        if not term:
            return workspace_files
        hits = [f for f in workspace_files if term in f.lower()]
        hits.sort(key=lambda p: (0 if term in os.path.basename(p).lower() else 1, len(p), p.lower()))
        return hits

    def _on_search_changed(_b) -> None:
        state["sel"] = 0

    search_buf.on_text_changed += _on_search_changed

    def _render_list():
        items = _filtered()
        if not items:
            return [("class:dim", "  No matching workspace files.")]
        sel = max(0, min(len(items) - 1, int(state["sel"])))
        state["sel"] = sel
        max_rows = 12
        start = max(0, min(len(items) - max_rows, sel - max_rows // 2)) if len(items) > max_rows else 0
        win = items[start : start + max_rows]

        frags: List[Tuple[str, str]] = []
        for i, rel in enumerate(win):
            real_i = start + i
            is_sel = real_i == sel
            is_pinned = rel in sess.pinned_files
            base = os.path.basename(rel)
            parent = os.path.dirname(rel).replace("\\", "/")
            f_hex = _safe_hex_color(color_for(rel))
            bg_prefix = "bg:#1c2430 " if is_sel else ""
            frags.append((f"{bg_prefix}fg:{f_hex} bold", f"  {base}"))
            if parent:
                frags.append(("class:sel-dim" if is_sel else "class:dim", f"  {parent}"))
            if is_pinned:
                frags.append(("class:sel-free" if is_sel else "class:free", "  pinned"))
            if i < len(win) - 1:
                frags.append(("", "\n"))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    def _up(ev) -> None:
        items = _filtered()
        if items:
            state["sel"] = (int(state["sel"]) - 1) % len(items)
            ev.app.invalidate()

    @kb.add("down")
    def _down(ev) -> None:
        items = _filtered()
        if items:
            state["sel"] = (int(state["sel"]) + 1) % len(items)
            ev.app.invalidate()

    @kb.add("enter")
    def _enter(ev) -> None:
        items = _filtered()
        if items:
            sel = max(0, min(len(items) - 1, int(state["sel"])))
            ev.app.exit(result=items[sel])

    @kb.add("escape")
    @kb.add("c-c")
    def _cancel(ev) -> None:
        ev.app.exit(result=None)

    app = Application(
        layout=Layout(HSplit([
            Window(content=FormattedTextControl([("class:title", "  Pin file to context")]), height=1, dont_extend_height=True),
            Window(
                content=BufferControl(
                    buffer=search_buf,
                    input_processors=[
                        BeforeInput([("class:prompt", "  › ")]),
                        ConditionalProcessor(
                            AfterInput([("class:placeholder", "Search files (e.g. app.py, models/)...")]),
                            Condition(lambda: not search_buf.text),
                        ),
                    ],
                ),
                height=1,
                dont_extend_height=True,
            ),
            Window(content=FormattedTextControl(_render_list), height=Dimension(min=1, max=12), dont_extend_height=True),
            Window(height=1, char=" "),
            Window(content=FormattedTextControl([("class:dim", "  ↑↓ Navigate  ·  Enter Pin file  ·  Type to filter  ·  Esc Cancel")]), height=1, dont_extend_height=True),
        ])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    return app.run()


def pick_drop_inline(
    sess: Any,
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Optional[str]:
    """Run inline picker for `/drop` to unpin one file or all pinned files."""
    if not sess.pinned_files:
        return None
    pinned_keys = list(sess.pinned_files.keys())
    options: List[Tuple[str, str]] = [("all", f"Drop all pinned files ({len(pinned_keys)})")]
    for rel in pinned_keys:
        options.append((rel, rel))
    state = {"sel": 0}

    def _render_list():
        frags: List[Tuple[str, str]] = []
        for idx, (val, label) in enumerate(options):
            is_sel = idx == state["sel"]
            if val == "all":
                frags.append(("class:sel-err" if is_sel else "class:err", f"  {label}"))
            else:
                f_hex = _safe_hex_color(color_for(val))
                bg_prefix = "bg:#1c2430 " if is_sel else ""
                kb_sz = max(0.1, len(sess.pinned_files[val].encode("utf-8", errors="replace")) / 1024.0)
                frags.append((f"{bg_prefix}fg:{f_hex} bold", f"  {label}"))
                frags.append(("class:sel-dim" if is_sel else "class:dim", f"  ({kb_sz:.1f} KB)"))
            if idx < len(options) - 1:
                frags.append(("", "\n"))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    def _up(ev) -> None:
        state["sel"] = (state["sel"] - 1) % len(options)
        ev.app.invalidate()

    @kb.add("down")
    def _down(ev) -> None:
        state["sel"] = (state["sel"] + 1) % len(options)
        ev.app.invalidate()

    @kb.add("enter")
    def _enter(ev) -> None:
        ev.app.exit(result=options[state["sel"]][0])

    @kb.add("escape")
    @kb.add("c-c")
    def _cancel(ev) -> None:
        ev.app.exit(result=None)

    app = Application(
        layout=Layout(HSplit([
            Window(content=FormattedTextControl([("class:title", f"  Pinned context files ({len(pinned_keys)})")]), height=1, dont_extend_height=True),
            Window(content=FormattedTextControl(_render_list), height=Dimension(min=1, max=10), dont_extend_height=True),
            Window(height=1, char=" "),
            Window(content=FormattedTextControl([("class:dim", "  ↑↓ Navigate  ·  Enter Unpin  ·  Esc Cancel")]), height=1, dont_extend_height=True),
        ])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    return app.run()


# ---------------------------------------------------------------------------
# /diff — 1:1 inline DiffModal
# ---------------------------------------------------------------------------

def view_diff_inline(
    sess: Any,
    target_file: str = "",
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> int:
    """Interactive inline diff viewer matching TUI DiffModal. Returns number of changed files."""
    entries: List[Dict[str, Any]] = []
    if target_file:
        try:
            full_p = sess.ctx.resolve_path(target_file)
        except Exception:
            full_p = os.path.abspath(os.path.join(sess.workdir, target_file))
        info = compute_single_file_diff(full_p, workdir=sess.workdir)
        if info.get("status") != "CLEAN":
            lines = list(info.get("diff_lines") or [])
            if not lines and os.path.isfile(full_p):
                curr = str(info.get("current_text") or "")
                lines = ["[New / Untracked file]"] + [f"+{ln}" for ln in curr.splitlines()[:200]]
            entries.append({
                "relpath": str(info.get("relpath") or target_file),
                "status": str(info.get("status") or "M"),
                "added": int(info.get("added") or 0),
                "deleted": int(info.get("deleted") or 0),
                "lines": lines,
            })
    else:
        for rel_p, status in list_safe_changed_files(sess.workdir):
            full_p = os.path.join(sess.workdir, rel_p)
            info = compute_single_file_diff(full_p, workdir=sess.workdir)
            lines = list(info.get("diff_lines") or [])
            if not lines and os.path.isfile(full_p):
                curr = str(info.get("current_text") or "")
                lines = ["[New / Untracked file]"] + [f"+{ln}" for ln in curr.splitlines()[:200]]
            entries.append({
                "relpath": rel_p,
                "status": status,
                "added": int(info.get("added") or 0),
                "deleted": int(info.get("deleted") or 0),
                "lines": lines,
            })

    if not entries:
        return 0

    state = {"sel": 0, "scroll": 0}

    def _render_files():
        max_rows = min(5, len(entries))
        sel = state["sel"]
        start = max(0, min(len(entries) - max_rows, sel - max_rows // 2)) if len(entries) > max_rows else 0
        win = entries[start : start + max_rows]
        frags: List[Tuple[str, str]] = []
        for i, ent in enumerate(win):
            real_i = start + i
            is_sel = real_i == sel
            st = ent["status"]
            if "M" in st:
                badge, b_cls = "M", "class:active"
            elif "A" in st or "?" in st:
                badge, b_cls = "+", "class:diff-add"
            elif "D" in st:
                badge, b_cls = "-", "class:diff-del"
            else:
                badge, b_cls = "•", "class:dim"
            rel = ent["relpath"]
            f_hex = _safe_hex_color(color_for(rel))
            bg_prefix = "bg:#1c2430 " if is_sel else ""
            frags.append((f"class:sel-bg {b_cls}" if is_sel else b_cls, f"  {badge} "))
            frags.append((f"{bg_prefix}fg:{f_hex} bold", rel))
            stats = f"  +{ent['added']} -{ent['deleted']}"
            frags.append(("class:sel-dim" if is_sel else "class:dim", stats))
            if i < len(win) - 1:
                frags.append(("", "\n"))
        return frags

    def _render_diff_hdr():
        ent = entries[state["sel"]]
        return [
            ("class:section", f"  ── {ent['relpath']} "),
            ("class:diff-add", f"+{ent['added']}"),
            ("class:dim", " "),
            ("class:diff-del", f"-{ent['deleted']}"),
            ("class:section", " ──"),
        ]

    def _render_diff_body():
        ent = entries[state["sel"]]
        lines: List[str] = ent["lines"]
        if not lines:
            return [("class:dim", "  (No textual diff available)")]
        max_lines = 12
        max_scroll = max(0, len(lines) - max_lines)
        state["scroll"] = max(0, min(max_scroll, state["scroll"]))
        win = lines[state["scroll"] : state["scroll"] + max_lines]
        frags: List[Tuple[str, str]] = []
        for i, ln in enumerate(win):
            if ln.startswith(("+++", "---", "diff --git")):
                cls = "class:diff-hdr"
            elif ln.startswith("@@"):
                cls = "class:diff-hunk"
            elif ln.startswith("+"):
                cls = "class:diff-add"
            elif ln.startswith("-"):
                cls = "class:diff-del"
            else:
                cls = "class:diff-ctx"
            frags.append((cls, f"  {ln[:110]}"))
            if i < len(win) - 1:
                frags.append(("", "\n"))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    def _up(ev) -> None:
        state["sel"] = (state["sel"] - 1) % len(entries)
        state["scroll"] = 0
        ev.app.invalidate()

    @kb.add("down")
    def _down(ev) -> None:
        state["sel"] = (state["sel"] + 1) % len(entries)
        state["scroll"] = 0
        ev.app.invalidate()

    @kb.add("pagedown")
    @kb.add("right")
    def _pgdn(ev) -> None:
        state["scroll"] += 6
        ev.app.invalidate()

    @kb.add("pageup")
    @kb.add("left")
    def _pgup(ev) -> None:
        state["scroll"] = max(0, state["scroll"] - 6)
        ev.app.invalidate()

    @kb.add("enter")
    @kb.add("escape")
    @kb.add("c-c")
    def _close(ev) -> None:
        ev.app.exit(result=len(entries))

    app = Application(
        layout=Layout(HSplit([
            Window(content=FormattedTextControl([("class:title", f"  Git Changes · {len(entries)} changed file(s)")]), height=1, dont_extend_height=True),
            Window(content=FormattedTextControl(_render_files), height=Dimension(min=1, max=5), dont_extend_height=True),
            Window(content=FormattedTextControl(_render_diff_hdr), height=1, dont_extend_height=True),
            Window(content=FormattedTextControl(_render_diff_body), height=Dimension(min=1, max=12), dont_extend_height=True),
            Window(height=1, char=" "),
            Window(content=FormattedTextControl([("class:dim", "  ↑↓ Switch file  ·  PgUp/PgDn Scroll diff  ·  Enter/Esc Close")]), height=1, dont_extend_height=True),
        ])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    app.run()
    return len(entries)


# ---------------------------------------------------------------------------
# /revert — 1:1 inline CheckpointsModal
# ---------------------------------------------------------------------------

def _clean_checkpoint_label(raw: str) -> str:
    txt = str(raw or "")
    txt = re.sub(r"<tool_response\b[^>]*>.*?(?:</tool_response>|$)", "", txt, flags=re.IGNORECASE | re.DOTALL)
    txt = re.sub(r"<tool_call\b[^>]*>.*?(?:</tool_call>|$)", "", txt, flags=re.IGNORECASE | re.DOTALL)
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = " ".join(txt.split()).strip()
    return txt or "Auto checkpoint"


def pick_checkpoint_inline(
    sess: Any,
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Optional[str]:
    """Run inline checkpoint picker matching TUI CheckpointsModal."""
    cps = sess.checkpoint_manager.list_checkpoints()
    if not cps:
        return None
    state = {"sel": 0}

    def _render_list():
        max_rows = 10
        sel = state["sel"]
        start = max(0, min(len(cps) - max_rows, sel - max_rows // 2)) if len(cps) > max_rows else 0
        win = cps[start : start + max_rows]
        frags: List[Tuple[str, str]] = []
        for i, cp in enumerate(win):
            real_i = start + i
            is_sel = real_i == sel
            is_latest = (cp.id == sess._last_checkpoint_id) or (real_i == 0 and not sess._last_checkpoint_id)
            ts_str = time.strftime("%H:%M:%S", time.localtime(cp.timestamp))
            lbl = _clean_checkpoint_label(getattr(cp, "prompt", "") or getattr(cp, "description", ""))
            if len(lbl) > 46:
                lbl = lbl[:43] + "..."
            frags.append(("class:sel-dim" if is_sel else "class:dim", f"  {ts_str}  "))
            frags.append(("class:sel-item" if is_sel else "class:item", lbl))
            stats = getattr(cp, "stats", None) or {}
            add_n = int(stats.get("added") or 0)
            rem_n = int(stats.get("removed") or 0)
            if add_n or rem_n:
                frags.append(("class:sel-free" if is_sel else "class:diff-add", f"  +{add_n}"))
                frags.append(("class:sel-err" if is_sel else "class:diff-del", f" -{rem_n}"))
            if is_latest:
                frags.append(("class:sel-active" if is_sel else "class:custom", "  latest"))
            if i < len(win) - 1:
                frags.append(("", "\n"))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    def _up(ev) -> None:
        state["sel"] = (state["sel"] - 1) % len(cps)
        ev.app.invalidate()

    @kb.add("down")
    def _down(ev) -> None:
        state["sel"] = (state["sel"] + 1) % len(cps)
        ev.app.invalidate()

    @kb.add("enter")
    def _enter(ev) -> None:
        ev.app.exit(result=cps[state["sel"]].id)

    @kb.add("escape")
    @kb.add("c-c")
    def _cancel(ev) -> None:
        ev.app.exit(result=None)

    app = Application(
        layout=Layout(HSplit([
            Window(content=FormattedTextControl([("class:title", f"  Revert to Checkpoint ({len(cps)} saved)")]), height=1, dont_extend_height=True),
            Window(content=FormattedTextControl(_render_list), height=Dimension(min=1, max=10), dont_extend_height=True),
            Window(height=1, char=" "),
            Window(content=FormattedTextControl([("class:dim", "  ↑↓ Navigate  ·  Enter Restore snapshot  ·  Esc Cancel")]), height=1, dont_extend_height=True),
        ])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    return app.run()


# ---------------------------------------------------------------------------
# /verify — 1:1 inline VerifyModal
# ---------------------------------------------------------------------------

def _display_verify_cmd(cmd: str) -> str:
    return "syntax-scan" if (cmd or "").strip() == "__syntax_scan__" else (cmd or "").strip()


def _raw_verify_cmd(cmd: str) -> str:
    return "__syntax_scan__" if (cmd or "").strip().lower() == "syntax-scan" else (cmd or "").strip()


def pick_verify_inline(
    sess: Any,
    initial_cmd: str = "",
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> Optional[str]:
    """Run inline preset/custom command picker matching TUI VerifyModal."""
    presets = detect_verify_commands(sess.workdir)
    default_cmd = initial_cmd.strip() or (presets[0]["command"] if presets else "")
    cmd_buf = Buffer(multiline=False)
    cmd_buf.text = _display_verify_cmd(default_cmd)
    cmd_buf.cursor_position = len(cmd_buf.text)
    state = {"sel": 0}

    def _render_presets():
        if not presets:
            return [("class:dim", "  No presets detected — type a custom command above.")]
        frags: List[Tuple[str, str]] = []
        for idx, p in enumerate(presets):
            is_sel = idx == state["sel"]
            lbl = str(p.get("label") or "")
            disp_c = _display_verify_cmd(str(p.get("command") or ""))
            frags.append(("class:sel-active" if is_sel else "class:item", f"  {lbl:<22}"))
            frags.append(("class:sel-dim" if is_sel else "class:dim", disp_c))
            if idx < len(presets) - 1:
                frags.append(("", "\n"))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    def _up(ev) -> None:
        if presets:
            state["sel"] = (state["sel"] - 1) % len(presets)
            cmd_buf.text = _display_verify_cmd(str(presets[state["sel"]].get("command") or ""))
            cmd_buf.cursor_position = len(cmd_buf.text)
            ev.app.invalidate()

    @kb.add("down")
    def _down(ev) -> None:
        if presets:
            state["sel"] = (state["sel"] + 1) % len(presets)
            cmd_buf.text = _display_verify_cmd(str(presets[state["sel"]].get("command") or ""))
            cmd_buf.cursor_position = len(cmd_buf.text)
            ev.app.invalidate()

    @kb.add("enter")
    def _enter(ev) -> None:
        chosen = _raw_verify_cmd(cmd_buf.text)
        ev.app.exit(result=chosen or None)

    @kb.add("escape")
    @kb.add("c-c")
    def _cancel(ev) -> None:
        ev.app.exit(result=None)

    app = Application(
        layout=Layout(HSplit([
            Window(content=FormattedTextControl([("class:title", "  Project Verification")]), height=1, dont_extend_height=True),
            Window(
                content=BufferControl(
                    buffer=cmd_buf,
                    input_processors=[
                        BeforeInput([("class:prompt", "  $ ")]),
                        ConditionalProcessor(
                            AfterInput([("class:placeholder", "Command to run (e.g. pytest -q)...")]),
                            Condition(lambda: not cmd_buf.text),
                        ),
                    ],
                ),
                height=1,
                dont_extend_height=True,
            ),
            Window(content=FormattedTextControl(_render_presets), height=Dimension(min=1, max=8), dont_extend_height=True),
            Window(height=1, char=" "),
            Window(content=FormattedTextControl([("class:dim", "  ↑↓ Preset  ·  Enter Run  ·  Type custom command  ·  Esc Cancel")]), height=1, dont_extend_height=True),
        ])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    return app.run()


def view_tools_inline(
    sess: Any,
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> bool:
    """Inspect & expand/collapse session tool and thinking blocks inline."""
    items = list(getattr(sess, "tool_log", None) or [])
    if not items:
        return False

    state: Dict[str, Any] = {"sel": len(items) - 1, "changed": False}

    def _render_list():
        max_rows = 8
        sel = max(0, min(len(items) - 1, int(state["sel"])))
        state["sel"] = sel
        start = max(0, min(len(items) - max_rows, sel - max_rows + 1)) if len(items) > max_rows else 0
        window = items[start : start + max_rows]

        frags: List[Tuple[str, str]] = []
        for idx, item in enumerate(window):
            real_idx = start + idx
            is_sel = real_idx == sel
            is_exp = bool(item.get("expanded"))
            if item.get("kind") == "thinking":
                glyph = "✻" if is_exp else "⌬"
                label = "Thinking"
            else:
                glyph = "○" if is_exp else "●"
                label = str(item.get("display_name") or item.get("name") or "Tool")
            summary = str(item.get("summary") or "")
            if item.get("kind") == "tool" and item.get("elapsed_s"):
                es = float(item["elapsed_s"])
                if es >= 0.05:
                    summary = f"{es:.1f}s  {summary}".strip()
            if not item.get("ok", True):
                summary = f"{summary} [failed]".strip()
            row_cls = "class:sel-active" if is_sel else "class:item"
            dim_cls = "class:sel-dim" if is_sel else "class:dim"
            frags.append((row_cls, f"  {glyph}  {label:<12}"))
            frags.append((dim_cls, f" {summary[:56]}"))
            if idx < len(window) - 1:
                frags.append(("", "\n"))
        return frags

    def _render_preview():
        sel = max(0, min(len(items) - 1, int(state["sel"])))
        item = items[sel]
        if not item.get("expanded"):
            return [("class:dim", "  Press Enter / Space to expand details")]
        body = str(item.get("body") or "").strip()
        if not body:
            return [("class:dim", "  (No additional details)")]
        lines = body.splitlines()[:12]
        frags: List[Tuple[str, str]] = []
        for idx, ln in enumerate(lines):
            frags.append(("class:dim", f"    {ln[:110]}"))
            if idx < len(lines) - 1:
                frags.append(("", "\n"))
        if len(body.splitlines()) > 12:
            frags.append(("", "\n"))
            frags.append(("class:dim", f"    … +{len(body.splitlines()) - 12} more lines (expanded in chat)"))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    def _up(ev) -> None:
        state["sel"] = (int(state["sel"]) - 1) % len(items)
        ev.app.invalidate()

    @kb.add("down")
    def _down(ev) -> None:
        state["sel"] = (int(state["sel"]) + 1) % len(items)
        ev.app.invalidate()

    @kb.add("enter")
    @kb.add(" ")
    def _toggle_one(ev) -> None:
        sel = max(0, min(len(items) - 1, int(state["sel"])))
        items[sel]["expanded"] = not bool(items[sel].get("expanded"))
        state["changed"] = True
        ev.app.invalidate()

    @kb.add("a")
    def _toggle_all(ev) -> None:
        any_exp = any(bool(it.get("expanded")) for it in items)
        target_exp = not any_exp
        for it in items:
            it["expanded"] = target_exp
        sess.tools_expanded = target_exp
        state["changed"] = True
        ev.app.invalidate()

    @kb.add("escape")
    @kb.add("c-c")
    @kb.add("q")
    def _close(ev) -> None:
        ev.app.exit(result=bool(state["changed"]))

    app = Application(
        layout=Layout(HSplit([
            Window(content=FormattedTextControl([("class:title", "  Session Tools & Thinking")]), height=1, dont_extend_height=True),
            Window(content=FormattedTextControl(_render_list), height=Dimension(min=1, max=8), dont_extend_height=True),
            Window(height=1, char=" "),
            Window(content=FormattedTextControl(_render_preview), height=Dimension(min=1, max=13), dont_extend_height=True),
            Window(height=1, char=" "),
            Window(
                content=FormattedTextControl([
                    ("class:dim", "  ↑↓ Navigate  ·  Enter/Space Expand/Collapse  ·  a Toggle All  ·  Esc Back to chat"),
                ]),
                height=1,
                dont_extend_height=True,
            ),
        ])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    return bool(app.run())


def view_help_inline(
    commands: List[Tuple[str, str]],
    *,
    pt_input: Any = None,
    pt_output: Any = None,
) -> None:
    """Render a self-erasing inline help card for agent commands & shortcuts."""
    kb = KeyBindings()

    @kb.add("enter")
    @kb.add("escape")
    @kb.add("c-c")
    @kb.add("q")
    def _close(ev) -> None:
        ev.app.exit(result=None)

    frags: List[Tuple[str, str]] = []
    for idx, (cname, cdesc) in enumerate(commands):
        frags.append(("class:prompt", f"  {cname:<13}"))
        frags.append(("class:section", cdesc))
        if idx < len(commands) - 1:
            frags.append(("", "\n"))

    app = Application(
        layout=Layout(HSplit([
            Window(content=FormattedTextControl([("class:title", "  Agent Commands & Shortcuts")]), height=1, dont_extend_height=True),
            Window(content=FormattedTextControl(frags), height=max(1, len(commands)), dont_extend_height=True),
            Window(height=1, char=" "),
            Window(
                content=FormattedTextControl([
                    ("class:dim", "  Shortcuts: Shift+Tab mode · Ctrl+T thinking · Alt+T expand/collapse tools · Ctrl+O tools · Ctrl+L clear · Esc interrupt"),
                ]),
                height=1,
                dont_extend_height=True,
            ),
            Window(
                content=FormattedTextControl([("class:dim", "  Enter / Esc Close")]),
                height=1,
                dont_extend_height=True,
            ),
        ])),
        key_bindings=kb,
        style=_PICKER_STYLE,
        full_screen=False,
        erase_when_done=True,
        input=pt_input,
        output=pt_output,
    )
    app.run()
