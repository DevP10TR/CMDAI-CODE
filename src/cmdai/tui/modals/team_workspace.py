"""Fullscreen borderless Editor-style Team Workspace modal for collaborative subagent teams."""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

try:
    from ...agent.subagents.team_board import TeamBoard, TeamBoardRegistry
except ImportError:
    _src_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    if _src_root in sys.path:
        sys.path.remove(_src_root)
    sys.path.insert(0, _src_root)
    from cmdai.agent.subagents.team_board import TeamBoard, TeamBoardRegistry


def serialize_team_state(
    team_name: str,
    board: Optional[TeamBoard],
    member_blocks: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """Serialize lightweight team channels, DMs, and member statuses (zero stream replay)."""
    members: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for blk in (member_blocks or []):
        role = str(getattr(blk, "subagent_role", "") or "Subagent")
        seen.add(role.lower())
        members.append({
            "role": role,
            "running": bool(getattr(blk, "tool_running", False)),
            "live_tool": str(getattr(blk, "subagent_live_tool", "") or "").strip(),
            "block": blk,
        })
    if board is not None:
        for m in board.list_members():
            r = str(m.get("role") or "Subagent")
            if r.lower() in seen:
                continue
            st = str(m.get("state") or "active")
            members.append({
                "role": r,
                "running": st == "active",
                "live_tool": st.capitalize(),
                "block": None,
            })

    dm_pairs = board.list_dm_pairs() if board else []
    dm_threads: Dict[str, List[Dict[str, Any]]] = {}
    if board:
        for p in dm_pairs:
            k = f"{p['a'].lower()}|{p['b'].lower()}"
            dm_threads[k] = board.list_dm_messages(p["a"], p["b"])

    return {
        "team_name": team_name,
        "created_at": float(board.created_at) if board else time.time(),
        "general_messages": board.list_general_messages() if board else [],
        "dm_pairs": dm_pairs,
        "dm_threads": dm_threads,
        "members": members,
    }


TEAM_WORKSPACE_CSS = """
TeamWorkspaceModal {
    align: center middle;
    background: #000000;
    color: #e6edf3;
    padding: 0;
    margin: 0;
}

#team-ws-root {
    width: 100%;
    height: 100%;
    background: #000000;
    border: none;
    padding: 0;
    margin: 0;
}

#team-ws-topbar {
    height: 1;
    width: 100%;
    background: #05070a;
    color: #e6edf3;
    padding: 0 2;
    border-bottom: solid #1f242c;
}

#team-ws-title {
    width: 1fr;
    color: #e6edf3;
}

#team-ws-close-hint {
    width: auto;
    color: #6e7681;
}

#team-ws-body {
    width: 100%;
    height: 1fr;
    background: #000000;
}

#team-ws-sidebar {
    width: 24;
    min-width: 20;
    max-width: 28;
    height: 100%;
    background: #05070a;
    border-right: solid #1f242c;
    padding: 1 0 0 0;
}

#team-ws-nav {
    width: 100%;
    height: 1fr;
    background: #05070a;
    border: none;
    padding: 0 0 0 1;
    scrollbar-size-vertical: 0;
}

#team-ws-nav > .option-list--option-highlighted {
    background: #161b22;
    color: #e6edf3;
}

#team-ws-main {
    width: 1fr;
    height: 100%;
    background: #000000;
    padding: 0;
    margin: 0;
}

#team-ws-pane-header {
    height: 1;
    width: 100%;
    color: #8b949e;
    padding: 0 2;
    margin: 1 0 1 0;
}

#team-ws-content-scroll {
    width: 100%;
    height: 1fr;
    background: #000000;
    padding: 0 2;
    scrollbar-size-vertical: 0;
}

#team-ws-content {
    width: 100%;
    height: auto;
    color: #e6edf3;
}

#team-ws-jump-bar {
    width: 100%;
    height: 1;
    background: #000000;
    align: center middle;
    display: none;
}

#team-ws-jump-btn {
    width: auto;
    height: 1;
    padding: 0 2;
    background: #161b22;
    color: #58a6ff;
    text-style: bold;
}

#team-ws-jump-btn:hover {
    background: #1f6feb;
    color: #ffffff;
}

#team-ws-statusbar {
    height: 1;
    width: 100%;
    background: #05070a;
    color: #6e7681;
    padding: 0 2;
    border-top: solid #1f242c;
}

TeamPickerModal {
    align: center middle;
    background: rgba(0, 0, 0, 0.75);
}

#team-picker-box {
    width: 52;
    max-width: 85%;
    height: auto;
    max-height: 70%;
    background: #0d1117;
    border: round #30363d;
    padding: 1 2;
}

#team-picker-title {
    color: #e6edf3;
    text-style: bold;
    margin-bottom: 1;
}

#team-picker-list {
    width: 100%;
    height: auto;
    max-height: 16;
    background: #0d1117;
    border: none;
    scrollbar-size-vertical: 0;
}

#team-picker-list > .option-list--option-highlighted {
    background: #161b22;
    color: #e6edf3;
}
"""


class TeamPickerModal(ModalScreen[Optional[str]]):
    """Quick Ctrl+S team switcher list modal."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(self, team_choices: List[Tuple[str, int]], current_team: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._choices = team_choices
        self._current_team = current_team

    def compose(self) -> ComposeResult:
        with Vertical(id="team-picker-box"):
            yield Static("Switch Team  (Enter to select · esc to close)", id="team-picker-title")
            yield OptionList(id="team-picker-list")

    def on_mount(self) -> None:
        ol = self.query_one("#team-picker-list", OptionList)
        hl = 0
        for idx, (t_name, active_cnt) in enumerate(self._choices):
            suffix = f"  ({active_cnt} active)" if active_cnt > 0 else "  (done)"
            ol.add_option(Option(f"◈  {t_name}{suffix}", id=t_name))
            if t_name.lower() == self._current_team.lower():
                hl = idx
        if self._choices:
            ol.highlighted = hl
        ol.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option and event.option.id:
            self.dismiss(str(event.option.id))

    def action_cancel(self) -> None:
        self.dismiss(None)


class TeamWorkspaceModal(ModalScreen[None]):
    """Borderless Editor-style Team Chats (#general + DMs) with fullscreen SubagentChatModal launch per agent."""

    CSS = TEAM_WORKSPACE_CSS

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Close", show=False),
        Binding("enter", "open_selected", "Open", show=False),
        Binding("ctrl+s", "switch_team", "Switch Team", show=False),
        Binding("k", "stop_selected_agent", "Stop Agent", show=False),
        Binding("pageup", "scroll_pane_up", "Page Up", show=False),
        Binding("pagedown", "scroll_pane_down", "Page Down", show=False),
        Binding("home", "scroll_pane_home", "Top", show=False),
        Binding("end", "scroll_pane_end", "Bottom", show=False),
    ]

    def __init__(
        self,
        team_name: str,
        session_id: str = "default",
        member_blocks: Optional[List[Any]] = None,
        board: Optional[TeamBoard] = None,
        state_file: str = "",
        teams_blocks: Optional[Dict[str, List[Any]]] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.team_name = str(team_name or "Team").strip()
        self.session_id = str(session_id or "default").strip()
        self.member_blocks: List[Any] = list(member_blocks or [])
        self._teams_blocks: Dict[str, List[Any]] = dict(teams_blocks or {})
        if self.team_name and self.member_blocks and self.team_name not in self._teams_blocks:
            self._teams_blocks[self.team_name] = list(self.member_blocks)
        self._board: Optional[TeamBoard] = board
        self._state_file: str = str(state_file or "").strip()
        self._nav_items: List[Dict[str, Any]] = []
        self._selected_key: str = "channel:all"
        self._active_chat_key: str = "channel:all"
        self._refresh_timer: Any = None
        self._last_nav_sig: Any = None
        self._last_content_sig: Any = None
        self._available_teams: Dict[str, Dict[str, Any]] = {}
        self._last_switch_seq: int = -1
        self._follow_bottom: bool = True

    def _get_board(self) -> Optional[TeamBoard]:
        if self._board is not None:
            return self._board
        if self._state_file:
            return None
        self._board = TeamBoardRegistry.get_instance().get(self.session_id, self.team_name)
        return self._board

    def _load_state(self) -> Dict[str, Any]:
        if self._state_file and os.path.exists(self._state_file):
            try:
                st = os.stat(self._state_file)
                sig = (st.st_mtime_ns, st.st_size)
                if getattr(self, "_cached_state_file_sig", None) == sig and getattr(self, "_cached_state_file_data", None) is not None:
                    data = self._cached_state_file_data
                else:
                    with open(self._state_file, "r", encoding="utf-8") as fh:
                        data = json.load(fh)
                    self._cached_state_file_sig = sig
                    self._cached_state_file_data = data
                if isinstance(data, dict):
                    teams_map = data.get("teams")
                    if isinstance(teams_map, dict) and teams_map:
                        self._available_teams = teams_map
                        if self.team_name in teams_map:
                            return teams_map[self.team_name]
                        first_key = next(iter(teams_map))
                        self.team_name = first_key
                        return teams_map[first_key]
                    if data.get("team_name"):
                        self.team_name = str(data["team_name"])
                    return data
            except Exception:
                pass

        # In-memory live state from TeamBoardRegistry + TeamStateStore + teams_blocks
        if self._board is None:
            subproc_teams: Dict[str, Dict[str, Any]] = {}
            store = getattr(getattr(self, "app", None), "_team_state_store", None)
            store_jobs = store.snapshot().jobs if store is not None else {}
            seen_job_dirs: set[str] = set()
            for m_list in ([self.member_blocks] + list(self._teams_blocks.values())):
                for mb in (m_list or []):
                    jd = str(getattr(mb, "job_dir", "") or "").strip()
                    if jd and jd not in seen_job_dirs:
                        seen_job_dirs.add(jd)
                        sdata = store_jobs.get(jd)
                        if sdata is None:
                            sp = os.path.join(jd, "status.json")
                            if os.path.exists(sp):
                                try:
                                    st_s = os.stat(sp)
                                    s_sig = (st_s.st_mtime_ns, st_s.st_size)
                                    sp_cache = getattr(self, "_status_file_cache", None)
                                    if sp_cache is None:
                                        sp_cache = {}
                                        self._status_file_cache = sp_cache
                                    cached_ent = sp_cache.get(sp)
                                    if cached_ent and cached_ent[0] == s_sig:
                                        sdata = cached_ent[1]
                                    else:
                                        with open(sp, "r", encoding="utf-8") as sfh:
                                            sdata = json.load(sfh)
                                        sp_cache[sp] = (s_sig, sdata)
                                except Exception:
                                    pass
                        if isinstance(sdata, dict) and isinstance(sdata.get("teams"), dict):
                            subproc_teams.update(sdata["teams"])

            reg = TeamBoardRegistry.get_instance()
            all_boards = reg.list_session_boards(self.session_id)
            if all_boards or subproc_teams or len(self._teams_blocks) > 1 or self.team_name == "All Teams":
                teams_map: Dict[str, Dict[str, Any]] = {}
                all_gen: List[Dict[str, Any]] = []
                all_dm_pairs: Dict[str, Dict[str, Any]] = {}
                all_dm_threads: Dict[str, List[Dict[str, Any]]] = {}
                all_members: List[Dict[str, Any]] = []
                min_created = min((float(b.created_at) for b in all_boards), default=time.time())
                for b in all_boards:
                    m_blocks = self._teams_blocks.get(
                        b.team_name,
                        self.member_blocks if b.team_name == self.team_name else [],
                    )
                    t_payload = serialize_team_state(b.team_name, b, m_blocks)
                    teams_map[b.team_name] = t_payload
                for tnm, sp_team in subproc_teams.items():
                    m_blocks = self._teams_blocks.get(
                        tnm,
                        self.member_blocks if tnm == self.team_name else [],
                    )
                    blk_by_r = {str(getattr(mb, "subagent_role", "") or "").lower(): mb for mb in m_blocks}
                    merged_members = []
                    for sm in (sp_team.get("members") or []):
                        r_nm = str(sm.get("role") or "Subagent")
                        mb = blk_by_r.get(r_nm.lower())
                        merged_members.append({
                            "role": r_nm,
                            "running": bool(getattr(mb, "tool_running", sm.get("state") == "active")) if mb is not None else (sm.get("state") == "active"),
                            "live_tool": str(getattr(mb, "subagent_live_tool", "") or sm.get("state") or "active") if mb is not None else str(sm.get("state") or "active").capitalize(),
                            "block": mb,
                        })
                    for mb in m_blocks:
                        r_nm = str(getattr(mb, "subagent_role", "") or "Subagent")
                        if not any(mm["role"].lower() == r_nm.lower() for mm in merged_members):
                            merged_members.append({
                                "role": r_nm,
                                "running": bool(getattr(mb, "tool_running", False)),
                                "live_tool": str(getattr(mb, "subagent_live_tool", "") or "").strip(),
                                "block": mb,
                            })
                    teams_map[tnm] = {
                        "team_name": tnm,
                        "created_at": float(sp_team.get("created_at") or min_created),
                        "general_messages": list(sp_team.get("general_messages") or []),
                        "dm_pairs": list(sp_team.get("dm_pairs") or []),
                        "dm_threads": dict(sp_team.get("dm_threads") or {}),
                        "members": merged_members,
                    }
                for tnm, m_blocks in self._teams_blocks.items():
                    if tnm not in teams_map:
                        teams_map[tnm] = serialize_team_state(tnm, None, m_blocks)
                if self.team_name == "All Teams":
                    for tnm, t_payload in teams_map.items():
                        for gm in t_payload.get("general_messages") or []:
                            entry = dict(gm)
                            entry["from"] = f"[{tnm}] {gm.get('from', '')}"
                            all_gen.append(entry)
                        for p in t_payload.get("dm_pairs") or []:
                            k = f"{p['a'].lower()}|{p['b'].lower()}"
                            all_dm_pairs[k] = p
                        for dk, dmsgs in (t_payload.get("dm_threads") or {}).items():
                            all_dm_threads[dk] = dmsgs
                        for mem in t_payload.get("members") or []:
                            mc = dict(mem)
                            mc["role"] = f"{mem.get('role', 'Subagent')} ({tnm})"
                            all_members.append(mc)
                    all_gen.sort(key=lambda x: float(x.get("timestamp") or 0.0))
                if len(teams_map) > 1 or self.team_name == "All Teams":
                    teams_map["All Teams"] = {
                        "team_name": "All Teams",
                        "created_at": min_created,
                        "general_messages": all_gen,
                        "dm_pairs": list(all_dm_pairs.values()),
                        "dm_threads": all_dm_threads,
                        "members": all_members,
                    }
                if teams_map:
                    self._available_teams = teams_map
                    if self.team_name in teams_map:
                        return teams_map[self.team_name]
                    first_k = next(iter(teams_map))
                    self.team_name = first_k
                    return teams_map[first_k]
        return serialize_team_state(self.team_name, self._get_board(), self.member_blocks)

    def action_switch_team(self) -> None:
        """Open Ctrl+S team picker modal to switch between active teams in the same window."""
        if not self._available_teams:
            return
        choices: List[Tuple[str, int]] = []
        for t_nm, t_payload in self._available_teams.items():
            mems = t_payload.get("members") or []
            act = sum(1 for m in mems if m.get("running"))
            choices.append((t_nm, act))
        if not choices:
            return

        def _on_picked(chosen: Optional[str]) -> None:
            if chosen and chosen in self._available_teams and chosen != self.team_name:
                self.team_name = chosen
                self._selected_key = "channel:all"
                self._active_chat_key = "channel:all"
                self._last_nav_sig = None
                self._last_content_sig = None
                self._refresh_view(force=True)

        self.app.push_screen(TeamPickerModal(choices, current_team=self.team_name), callback=_on_picked)

    def compose(self) -> ComposeResult:
        with Vertical(id="team-ws-root"):
            with Horizontal(id="team-ws-topbar"):
                yield Static(f"◈  Team: {self.team_name}", id="team-ws-title")
                yield Static("Ctrl+S Switch team · esc Close", id="team-ws-close-hint")
            with Horizontal(id="team-ws-body"):
                with Vertical(id="team-ws-sidebar"):
                    yield OptionList(id="team-ws-nav")
                with Vertical(id="team-ws-main"):
                    yield Static("◈  General", id="team-ws-pane-header")
                    with VerticalScroll(id="team-ws-content-scroll"):
                        yield Static("", id="team-ws-content")
                    with Horizontal(id="team-ws-jump-bar"):
                        yield Static("more below ↓", id="team-ws-jump-btn")
            yield Static(
                "↑↓ Navigate  ·  Enter Open agent  ·  Ctrl+S Switch team  ·  Ctrl+T Teams  ·  Esc Close",
                id="team-ws-statusbar",
            )

    def on_mount(self) -> None:
        self._refresh_view(force=True)
        self._refresh_timer = self.set_interval(0.5, self._refresh_view)
        try:
            self.query_one("#team-ws-nav", OptionList).focus()
        except Exception:
            pass

    def on_unmount(self) -> None:
        if self._refresh_timer is not None:
            try:
                self._refresh_timer.stop()
            except Exception:
                pass
            self._refresh_timer = None

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)

    def _fmt_ts(self, ts: float, base: float) -> str:
        delta = max(0, int(ts - base))
        return f"{delta // 60:02d}:{delta % 60:02d}"

    def _build_nav_items(self, state: Dict[str, Any]) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        gen_msgs = state.get("general_messages") or []
        items.append({
            "key": "channel:all",
            "kind": "channel",
            "label": f"◈  General ({len(gen_msgs)})" if gen_msgs else "◈  General",
            "disabled": False,
        })

        dm_pairs = state.get("dm_pairs") or []
        if dm_pairs:
            items.append({"key": "sep:dm", "kind": "spacer", "label": "", "disabled": True})
            items.append({"key": "hdr:dm", "kind": "header", "label": "DIRECT MESSAGES", "disabled": True})
            for p in dm_pairs:
                items.append({
                    "key": f"dm:{p['a'].lower()}|{p['b'].lower()}",
                    "kind": "dm",
                    "a": p["a"],
                    "b": p["b"],
                    "label": f"{p['label']} ({p['count']})",
                    "disabled": False,
                })

        items.append({"key": "sep:agents", "kind": "spacer", "label": "", "disabled": True})
        items.append({"key": "hdr:agents", "kind": "header", "label": "AGENTS", "disabled": True})
        blk_by_role = {
            str(getattr(b, "subagent_role", "") or "").lower(): b
            for b in self._teams_blocks.get(self.team_name, self.member_blocks)
        }
        for m in (state.get("members") or []):
            role = str(m.get("role") or "Subagent")
            running = bool(m.get("running", False))
            live_act = str(m.get("live_tool") or "").strip()
            sym = "⌬" if running else "●"
            status_str = live_act if running and live_act else ("Thinking" if running else "Done")
            blk = m.get("block") or blk_by_role.get(role.lower())
            items.append({
                "key": f"agent:{role.lower()}",
                "kind": "agent",
                "role": role,
                "member": m,
                "block": blk,
                "label": f"{sym} {role}\n  ↳ {status_str}",
                "disabled": False,
            })
        return items

    def _refresh_view(self, force: bool = False) -> None:
        state = self._load_state()
        members = state.get("members") or []
        active_cnt = sum(1 for m in members if m.get("running"))
        elapsed = max(0.0, time.time() - float(state.get("created_at") or time.time()))
        try:
            self.query_one("#team-ws-title", Static).update(
                f"◈  Team: {self.team_name}   ·   {active_cnt} active   ·   {elapsed:.1f}s"
            )
        except Exception:
            pass

        items = self._build_nav_items(state)
        nav_sig = [(it["key"], it["label"]) for it in items]
        if force or nav_sig != self._last_nav_sig:
            prev_sig = self._last_nav_sig or []
            self._last_nav_sig = nav_sig
            self._nav_items = items
            try:
                ol = self.query_one("#team-ws-nav", OptionList)
                same_keys = (
                    not force
                    and len(prev_sig) == len(nav_sig)
                    and [k for k, _ in prev_sig] == [k for k, _ in nav_sig]
                )
                if same_keys:
                    for (prev_k, prev_lbl), it in zip(prev_sig, items):
                        if it["kind"] != "header" and it["label"] != prev_lbl:
                            ol.replace_option_prompt(it["key"], it["label"])
                else:
                    ol.clear_options()
                    hl_idx = 0
                    for idx, it in enumerate(items):
                        if it["kind"] == "spacer":
                            ol.add_option(Option("", disabled=True))
                        elif it["kind"] == "header":
                            ol.add_option(Option(Text(it["label"], style="bold #6e7681"), disabled=True))
                        else:
                            ol.add_option(Option(it["label"], id=it["key"]))
                        if it["key"] == self._selected_key:
                            hl_idx = idx
                    ol.highlighted = hl_idx
            except Exception:
                pass
        else:
            self._nav_items = items

        self._render_selected_pane(state=state, force=force)

    def _render_selected_pane(self, state: Optional[Dict[str, Any]] = None, force: bool = False) -> None:
        if state is None:
            state = self._load_state()
        base_ts = float(state.get("created_at") or time.time())
        chat_item = next((it for it in self._nav_items if it["key"] == self._active_chat_key), None)
        if chat_item is None or chat_item.get("kind") not in ("channel", "dm"):
            chat_item = next((it for it in self._nav_items if it.get("kind") == "channel"), None)
            if chat_item is not None:
                self._active_chat_key = chat_item["key"]

        header_txt = f"◈  General  ·  {self.team_name}"
        body = Text()

        if chat_item is None or chat_item["kind"] == "channel":
            header_txt = f"◈  General  ·  {self.team_name}"
            msgs = state.get("general_messages") or []
            mode_kind = "channel"
        elif chat_item["kind"] == "dm":
            a_role, b_role = chat_item["a"], chat_item["b"]
            header_txt = f"DM  ·  {a_role} ↔ {b_role}"
            dm_key = f"{a_role.lower()}|{b_role.lower()}"
            msgs = (state.get("dm_threads") or {}).get(dm_key) or []
            mode_kind = "dm"
        else:
            msgs = []
            mode_kind = "channel"

        last_m = msgs[-1] if msgs else None
        sig = (
            header_txt,
            mode_kind,
            len(msgs),
            float(last_m.get("timestamp") or 0.0) if isinstance(last_m, dict) else 0.0,
            str(last_m.get("content") or "")[:64] if isinstance(last_m, dict) else "",
        )
        if not force and sig == self._last_content_sig:
            return
        self._last_content_sig = sig

        if mode_kind == "channel":
            if not msgs:
                body.append(
                    'No group messages yet. Subagents can post here with team_message to="all".\n\n'
                    'Tip: Click or press Enter on any agent in the left sidebar to open their fullscreen view.',
                    style="#6e7681",
                )
            else:
                for m in msgs:
                    ts = self._fmt_ts(float(m.get("timestamp") or base_ts), base_ts)
                    body.append(f"{m['from']}", style="bold #58a6ff")
                    body.append(f"  {ts}\n", style="#6e7681")
                    body.append(f"{m['content']}\n\n", style="#e6edf3")
        elif mode_kind == "dm":
            if not msgs:
                body.append("No direct messages yet.", style="#6e7681")
            else:
                for m in msgs:
                    ts = self._fmt_ts(float(m.get("timestamp") or base_ts), base_ts)
                    body.append(f"{m['from']} → {m['to']}", style="bold #d29922")
                    body.append(f"  {ts}\n", style="#6e7681")
                    body.append(f"{m['content']}\n\n", style="#e6edf3")

        try:
            self.query_one("#team-ws-pane-header", Static).update(header_txt)
            self.query_one("#team-ws-content", Static).update(body)
            if self._follow_bottom:
                self.call_after_refresh(self._scroll_to_bottom)
            else:
                self._update_jump_bar()
        except Exception:
            pass

    def _scroll_to_bottom(self) -> None:
        try:
            sc = self.query_one("#team-ws-content-scroll", VerticalScroll)
            sc.scroll_end(animate=False)
            self._follow_bottom = True
            self._update_jump_bar()
        except Exception:
            pass

    def _update_jump_bar(self) -> None:
        try:
            sc = self.query_one("#team-ws-content-scroll", VerticalScroll)
            bar = self.query_one("#team-ws-jump-bar", Horizontal)
            max_y = float(getattr(sc, "max_scroll_y", 0.0) or 0.0)
            sy = float(getattr(sc, "scroll_y", 0.0) or 0.0)
            at_bottom = max_y <= 1.0 or sy >= (max_y - 1.5)
            bar.styles.display = "none" if (self._follow_bottom or at_bottom) else "block"
        except Exception:
            pass

    def action_scroll_pane_up(self) -> None:
        try:
            sc = self.query_one("#team-ws-content-scroll", VerticalScroll)
            self._follow_bottom = False
            sc.scroll_page_up(animate=False)
            self.call_after_refresh(self._update_jump_bar)
        except Exception:
            pass

    def action_scroll_pane_down(self) -> None:
        try:
            sc = self.query_one("#team-ws-content-scroll", VerticalScroll)
            sc.scroll_page_down(animate=False)
            max_y = float(getattr(sc, "max_scroll_y", 0.0) or 0.0)
            if float(getattr(sc, "scroll_y", 0.0) or 0.0) >= (max_y - 1.5):
                self._follow_bottom = True
            self.call_after_refresh(self._update_jump_bar)
        except Exception:
            pass

    def action_scroll_pane_home(self) -> None:
        try:
            sc = self.query_one("#team-ws-content-scroll", VerticalScroll)
            self._follow_bottom = False
            sc.scroll_home(animate=False)
            self.call_after_refresh(self._update_jump_bar)
        except Exception:
            pass

    def action_scroll_pane_end(self) -> None:
        self._scroll_to_bottom()

    def on_mouse_scroll_up(self, event: Any) -> None:
        try:
            if getattr(event, "widget", None) is not self.query_one("#team-ws-nav", OptionList):
                self._follow_bottom = False
                self.call_after_refresh(self._update_jump_bar)
        except Exception:
            pass

    def on_mouse_scroll_down(self, event: Any) -> None:
        try:
            sc = self.query_one("#team-ws-content-scroll", VerticalScroll)
            max_y = float(getattr(sc, "max_scroll_y", 0.0) or 0.0)
            if float(getattr(sc, "scroll_y", 0.0) or 0.0) >= (max_y - 2.0):
                self._follow_bottom = True
            self.call_after_refresh(self._update_jump_bar)
        except Exception:
            pass

    def on_click(self, event: Any) -> None:
        if getattr(getattr(event, "widget", None), "id", "") == "team-ws-jump-btn":
            self._scroll_to_bottom()
            event.stop()

    def action_stop_selected_agent(self) -> None:
        """Stop the currently selected running subagent (k key)."""
        selected = next((it for it in self._nav_items if it["key"] == self._selected_key), None)
        if not selected or selected.get("kind") != "agent":
            return
        role = str(selected.get("role") or "")
        blk = selected.get("block")
        if blk is None:
            for b in self._teams_blocks.get(self.team_name, self.member_blocks):
                if str(getattr(b, "subagent_role", "") or "").lower() == role.lower():
                    blk = b
                    break
        sid = str(getattr(blk, "subagent_id", "") or "") if blk is not None else ""
        if sid:
            try:
                from ...agent.tasks import BackgroundTaskManager
                BackgroundTaskManager.get_instance().cancel_subagent(sid)
            except Exception:
                pass
            jd = str(getattr(blk, "job_dir", "") or "").strip()
            if jd:
                c_path = os.path.join(jd, "cancel.json")
                def _write_cancel(path_c=c_path, sub_id=sid) -> None:
                    try:
                        existing_c: List[str] = []
                        if os.path.exists(path_c):
                            with open(path_c, "r", encoding="utf-8") as cfh:
                                existing_c = list(json.load(cfh) or [])
                        if sub_id not in existing_c:
                            existing_c.append(sub_id)
                        tmp_c = path_c + ".tmp"
                        with open(tmp_c, "w", encoding="utf-8") as cfh:
                            json.dump(existing_c, cfh)
                        os.replace(tmp_c, path_c)
                    except Exception:
                        pass
                import threading as _th
                _th.Thread(target=_write_cancel, daemon=True).start()
        if blk is not None:
            blk.tool_running = False
            blk.subagent_status = "cancelled"
            blk.subagent_live_tool = "Cancelled"
        self._refresh_view(force=True)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option and event.option.id:
            key = str(event.option.id)
            self._selected_key = key
            if key.startswith(("channel:", "dm:")):
                self._active_chat_key = key
                self._follow_bottom = True
                self._render_selected_pane(force=True)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option and event.option.id:
            key = str(event.option.id)
            self._selected_key = key
            if key.startswith(("channel:", "dm:")):
                self._active_chat_key = key
                self._follow_bottom = True
                self._render_selected_pane(force=True)
            else:
                self.action_open_selected()

    def action_open_selected(self) -> None:
        """Open the real fullscreen SubagentChatModal restricted to this team's members."""
        selected = next((it for it in self._nav_items if it["key"] == self._selected_key), None)
        if not selected or selected.get("kind") != "agent":
            return
        blk = selected.get("block")
        if blk is None:
            return
        team_siblings = [
            it.get("block")
            for it in self._nav_items
            if it.get("kind") == "agent" and it.get("block") is not None
        ]
        if not team_siblings:
            team_siblings = list(self._teams_blocks.get(self.team_name, self.member_blocks) or [blk])
        app = getattr(self, "app", None)
        if app is not None and hasattr(app, "_open_subagent_chat"):
            app._open_subagent_chat(blk, siblings_override=team_siblings)


class TeamWorkspaceApp(App[None]):
    """Standalone Textual app for previewing TeamWorkspaceModal (--demo)."""

    CSS = "Screen { background: #000000; padding: 0; margin: 0; width: 100%; height: 100%; }"

    def __init__(self, team_name: str, state_file: str) -> None:
        super().__init__()
        self._team_name = team_name
        self._state_file = state_file

    def on_mount(self) -> None:
        self.push_screen(
            TeamWorkspaceModal(team_name=self._team_name, state_file=self._state_file),
            callback=lambda _res: self.exit(),
        )


def _build_demo_state() -> Dict[str, Any]:
    now = time.time()
    return {
        "team_name": "Kamera",
        "created_at": now - 42.0,
        "general_messages": [
            {"id": 1, "from": "Lider", "to": "all", "content": "Kontrakt typów i konfiguracji gotowy w src/core.js.", "timestamp": now - 35.0},
            {"id": 2, "from": "Czulosc", "to": "all", "content": "Zaktualizowałem updateCamera() z wygładzaniem yaw/pitch.", "timestamp": now - 12.0},
        ],
        "dm_pairs": [
            {"a": "Czulosc", "b": "Lider", "label": "Czulosc ↔ Lider", "count": 2},
        ],
        "dm_threads": {
            "czulosc|lider": [
                {"id": 3, "from": "Czulosc", "to": "Lider", "content": "Czy przy celowaniu mnożnik 0.62 ma też wygładzać pitch?", "timestamp": now - 25.0},
                {"id": 4, "from": "Lider", "to": "Czulosc", "content": "Tak, obie osie wygładzaj 0.55/0.45.", "timestamp": now - 20.0},
            ],
        },
        "members": [
            {"role": "Lider", "running": True, "live_tool": "Reading"},
            {"role": "Czulosc", "running": False, "live_tool": "Done"},
            {"role": "PointerLock", "running": True, "live_tool": "Editing"},
        ],
    }


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("--demo", "--mock"):
        import tempfile as _tf
        _demo_path = os.path.join(_tf.gettempdir(), "cmdai_team_demo.json")
        with open(_demo_path, "w", encoding="utf-8") as _fh:
            json.dump(_build_demo_state(), _fh, ensure_ascii=False)
        TeamWorkspaceApp(team_name="Kamera", state_file=_demo_path).run()
    else:
        _state_path = sys.argv[1] if len(sys.argv) > 1 else ""
        _t_name = sys.argv[2] if len(sys.argv) > 2 else "Team"
        TeamWorkspaceApp(team_name=_t_name, state_file=_state_path).run()
