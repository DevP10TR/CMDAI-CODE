"""Out-of-process subagent worker + on-demand FileBackedSubagentStream.

Runs large/team subagent batches in a dedicated Python process so the main
Textual UI keeps 100% of its GIL and stays responsive even with 40+ active agents.
Per-agent stream events are appended to `<job_dir>/streams/<sid>.jsonl` and are
only loaded by the UI when the user clicks a specific agent.
"""

from __future__ import annotations

from bisect import bisect_right
import json
import os
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from .stream import StreamEvent


class FileBackedSubagentStream:
    """Duck-typed SubagentStream that tails `<sid>.jsonl` on-demand from disk."""

    def __init__(self, jsonl_path: str, agent_id: str = "") -> None:
        self.jsonl_path = str(jsonl_path or "")
        self.agent_id = str(agent_id or "")
        self._events: List[StreamEvent] = []
        self._seqs: List[int] = []
        self._file_offset: int = 0
        self._lock = threading.Lock()

    @property
    def events(self) -> List[StreamEvent]:
        with self._lock:
            return list(self._events)

    def poll_file(self) -> int:
        """Read any newly appended JSONL lines from disk. Safe to call off the UI thread."""
        with self._lock:
            before = len(self._events)
            self._poll_file()
            return len(self._events) - before

    def _poll_file(self) -> None:
        if not self.jsonl_path or not os.path.exists(self.jsonl_path):
            return
        try:
            with open(self.jsonl_path, "r", encoding="utf-8") as fh:
                fh.seek(self._file_offset)
                chunk = fh.read()
                self._file_offset = fh.tell()
        except Exception:
            return
        if not chunk:
            return
        for line in chunk.splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                raw = json.loads(s)
                if isinstance(raw, dict):
                    ev = StreamEvent.from_dict(raw)
                    self._events.append(ev)
                    self._seqs.append(int(ev.seq))
            except Exception:
                pass

    def since(self, seq: int = 0, *, poll: bool = True) -> List[StreamEvent]:
        with self._lock:
            if poll:
                self._poll_file()
            if seq <= 0:
                return list(self._events)
            idx = bisect_right(self._seqs, int(seq))
            return list(self._events[idx:])

    def snapshot(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._poll_file()
            return [e.to_dict() for e in self._events]

    def append(self, kind: str, **data: Any) -> StreamEvent:
        with self._lock:
            next_seq = (self._events[-1].seq + 1) if self._events else 1
            ev = StreamEvent(seq=next_seq, agent_id=self.agent_id, kind=str(kind or "event"), data=dict(data))
            self._events.append(ev)
            self._seqs.append(next_seq)
            return ev


def _is_transient_stream_failure(exc: Optional[Exception], txt: str, think: str) -> bool:
    if exc is not None:
        msg = f"{type(exc).__name__}: {exc}".lower()
        return any(
            tok in msg
            for tok in ("timeout", "timed out", "connection", "reset", "eof", "429", "500", "502", "503", "504", "rate limit", "overloaded")
        )
    t_str = (txt or "").strip()
    if not t_str and not (think or "").strip():
        return True
    low = t_str.lower()
    return any(p in low for p in ("http 429", "http 500", "http 502", "http 503", "http 504", "timed out", "connection error"))


def _call_with_retry(call_fn, is_aborted_fn, max_attempts: int = 5):
    import random

    last_exc = None
    last_res = ("", "")
    for attempt in range(max_attempts):
        if is_aborted_fn():
            return "", ""
        try:
            txt, think_res = call_fn()
            last_res = (txt, think_res)
            if not _is_transient_stream_failure(None, txt, think_res) or attempt >= max_attempts - 1:
                return txt, think_res
        except Exception as exc:
            last_exc = exc
            if not _is_transient_stream_failure(exc, "", "") or attempt >= max_attempts - 1:
                raise
        delay = min(16.0, float(2 ** attempt)) + random.uniform(0.0, 0.5)
        deadline = time.time() + delay
        while time.time() < deadline:
            if is_aborted_fn():
                return last_res
            time.sleep(min(0.15, max(0.0, deadline - time.time())))
    if last_exc is not None:
        raise last_exc
    return last_res


def _atomic_write_json(path: str, payload: Any) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt >= 4:
                raise
            time.sleep(0.02 * (attempt + 1))


def run_worker_job(job_dir: str) -> int:
    """Execute a subagent batch described in `<job_dir>/job.json`."""
    job_path = os.path.join(job_dir, "job.json")
    with open(job_path, "r", encoding="utf-8") as fh:
        job = json.load(fh)

    calls: List[Dict[str, Any]] = list(job.get("calls") or [])
    workdir = str(job.get("workdir") or os.getcwd())
    session_id = str(job.get("session_id") or "default")
    mode = str(job.get("mode") or "auto")
    sub_provider = str(job.get("provider") or "")
    sub_model = str(job.get("model") or "")
    gen_params: Dict[str, Any] = dict(job.get("gen_params") or {})
    max_turns = job.get("max_turns")

    streams_dir = os.path.join(job_dir, "streams")
    os.makedirs(streams_dir, exist_ok=True)
    status_path = os.path.join(job_dir, "status.json")
    cancel_path = os.path.join(job_dir, "cancel.json")
    result_path = os.path.join(job_dir, "result.json")

    from ...core.providers import stream_chat_completion
    from ...core.settings import SettingsManager
    from ..render import StreamingMarkupFilter, strip_internal_markup
    from ..runner import AgentRunner
    from ..tasks import BackgroundTaskManager
    from ..tools import AgentContext
    from .models import SubagentProgress
    from .stream import stream_from_task
    from .team_board import TeamBoardRegistry

    settings_mgr = SettingsManager()
    bg_mgr = BackgroundTaskManager.get_instance()
    api_key = str(job.get("api_key") or "") or (settings_mgr.get_api_key(sub_provider) if sub_provider else "")

    agent_states: Dict[str, Dict[str, Any]] = {}
    agent_streams: Dict[str, Any] = {}
    last_flushed_seq: Dict[str, int] = {}
    last_flushed_idx: Dict[str, int] = {}
    last_flushed_len: Dict[tuple, int] = {}
    file_seq_counter: Dict[str, int] = {}
    cancelled_seen: set[str] = set()
    state_lock = threading.Lock()
    last_status: List[str] = [""]
    stop_monitor = threading.Event()

    for c in calls:
        sid = str(c.get("_sid") or "")
        if sid:
            agent_states[sid] = {
                "role": str(c.get("role") or "Subagent"),
                "status": "running",
                "live_tool": "Thinking",
                "running": True,
                "elapsed": 0.0,
                "team": str(c.get("team") or ""),
            }
            bg_mgr.register_subagent(sid, role=agent_states[sid]["role"], task=str(c.get("goal") or ""), session_id=session_id)

    def _on_progress(prog: SubagentProgress) -> None:
        sid = str(getattr(prog, "subagent_id", "") or "")
        if not sid:
            return
        t_name = str(getattr(prog, "current_tool", "") or "").strip()
        p_st = str(getattr(prog, "status", "") or "running").lower()
        p_el = float(getattr(prog, "elapsed", 0.0) or 0.0)
        p_stream = getattr(prog, "stream", None)
        with state_lock:
            if p_stream is not None:
                agent_streams[sid] = p_stream
            st_ent = agent_states.get(sid)
            if st_ent is not None:
                if t_name:
                    st_ent["live_tool"] = t_name
                if p_el > 0:
                    st_ent["elapsed"] = p_el
                if p_st in ("completed", "failed", "cancelled", "finished"):
                    st_ent["status"] = p_st
                    st_ent["running"] = False

    def _flush_streams_and_status() -> None:
        # 1. Check cancel.json
        if os.path.exists(cancel_path):
            try:
                with open(cancel_path, "r", encoding="utf-8") as cfh:
                    cids = json.load(cfh)
                if isinstance(cids, list):
                    for cid in cids:
                        cs = str(cid or "").strip()
                        if cs and cs not in cancelled_seen:
                            cancelled_seen.add(cs)
                            bg_mgr.cancel_subagent(cs)
            except Exception:
                pass

        # 2. Flush incremental StreamEvents to streams/<sid>.jsonl
        with state_lock:
            streams_snap = list(agent_streams.items())
            agents_snap = {k: dict(v) for k, v in agent_states.items()}

        for sid, st_obj in streams_snap:
            try:
                start_idx = max(0, last_flushed_idx.get(sid, 0) - 1)
                with st_obj._lock:
                    all_evs = getattr(st_obj, "_events", []) or []
                    total_len = len(all_evs)
                    evs_snapshot = list(all_evs[start_idx:]) if start_idx < total_len else []
                prev_seq = last_flushed_seq.get(sid, 0)
                fseq = file_seq_counter.get(sid, 0)
                lines_to_write: List[str] = []
                for ev in evs_snapshot:
                    if ev.kind in ("text_delta", "thinking_delta") and isinstance(ev.data, dict) and "text" in ev.data:
                        full_txt = str(ev.data.get("text") or "")
                        prev_len = last_flushed_len.get((sid, ev.seq), 0)
                        if len(full_txt) > prev_len:
                            delta_txt = full_txt[prev_len:]
                            last_flushed_len[(sid, ev.seq)] = len(full_txt)
                            fseq += 1
                            lines_to_write.append(json.dumps({
                                "seq": fseq,
                                "agent_id": sid,
                                "kind": ev.kind,
                                "timestamp": ev.timestamp,
                                "data": {"text": delta_txt},
                            }, ensure_ascii=False))
                        if ev.seq > prev_seq:
                            prev_seq = ev.seq
                    elif ev.seq > prev_seq:
                        prev_seq = ev.seq
                        fseq += 1
                        d = ev.to_dict()
                        d["seq"] = fseq
                        lines_to_write.append(json.dumps(d, ensure_ascii=False))
                if lines_to_write:
                    fpath = os.path.join(streams_dir, f"{sid}.jsonl")
                    with open(fpath, "a", encoding="utf-8") as sfh:
                        sfh.write("\n".join(lines_to_write) + "\n")
                last_flushed_seq[sid] = prev_seq
                last_flushed_idx[sid] = total_len
                file_seq_counter[sid] = fseq
            except Exception:
                pass

        # 3. Write lightweight status.json (agents + team chats)
        teams_snap: Dict[str, Any] = {}
        try:
            for b in TeamBoardRegistry.get_instance().list_session_boards(session_id):
                dm_pairs = b.list_dm_pairs()
                dm_threads = {
                    f"{p['a'].lower()}|{p['b'].lower()}": b.list_dm_messages(p["a"], p["b"])
                    for p in dm_pairs
                }
                teams_snap[b.team_name] = {
                    "team_name": b.team_name,
                    "created_at": float(b.created_at),
                    "general_messages": b.list_general_messages(),
                    "dm_pairs": dm_pairs,
                    "dm_threads": dm_threads,
                    "members": b.list_members(),
                }
        except Exception:
            pass

        try:
            status = {"agents": agents_snap, "teams": teams_snap}
            encoded = json.dumps(status, ensure_ascii=False, sort_keys=True, default=str)
            if encoded != last_status[0]:
                _atomic_write_json(status_path, status)
                last_status[0] = encoded
        except Exception:
            pass

    def _monitor_loop() -> None:
        while not stop_monitor.is_set():
            _flush_streams_and_status()
            stop_monitor.wait(0.15)

    mon_thread = threading.Thread(target=_monitor_loop, daemon=True)
    mon_thread.start()

    def _model_call(history: List[Dict[str, Any]], task: Any = None) -> str:
        task_sid = str((getattr(task, "context", {}) or {}).get("subagent_id", "") if task and isinstance(getattr(task, "context", None), dict) else "")
        sub_stream = stream_from_task(task, task_sid)
        if task_sid and sub_stream is not None:
            with state_lock:
                agent_streams[task_sid] = sub_stream
        is_aborted = lambda: bool(getattr(task, "abort_requested", False)) or (bool(task_sid) and bg_mgr.is_subagent_cancelled(task_sid))
        if is_aborted():
            return ""
        if not sub_provider or not sub_model:
            return "Subagent failed: no Coder model is configured."

        sub_params = dict(gen_params)
        wd_target = (
            (getattr(task, "context", {}) or {}).get("workdir")
            if task and isinstance(getattr(task, "context", None), dict)
            else workdir
        )
        sub_params["workdir"] = os.path.abspath(wd_target or workdir)
        sub_params["is_subagent"] = True
        role = str(getattr(task, "role", "") or "Subagent") if task else "Subagent"
        goal = str(getattr(task, "goal", "") or "") if task else ""
        sys_prompt = str(getattr(task, "system_prompt", "") or "") if task else ""

        sub_chunks: List[str] = []
        pending_delta_chunks: List[str] = []
        think_chunks: List[str] = []
        think_open = [False]
        last_tok_t = [0.0]
        last_flush_t = [0.0]
        sub_filter = StreamingMarkupFilter(keep_thinking=True)

        def _end_think() -> None:
            if think_open[0]:
                think_open[0] = False
                if sub_stream is not None:
                    try:
                        sub_stream.append("thinking_end")
                    except Exception:
                        pass

        def _on_thinking(chunk: str) -> None:
            if is_aborted() or not chunk:
                return
            think_open[0] = True
            think_chunks.append(chunk)
            if sub_stream is not None:
                try:
                    sub_stream.append("thinking_delta", text=chunk)
                except Exception:
                    pass
            now_t = time.time()
            if now_t - last_tok_t[0] >= 0.3:
                last_tok_t[0] = now_t
                _on_progress(SubagentProgress(
                    role=role, status="running", current_tool="Thinking", tool_arg="…",
                    goal=goal, system_prompt=sys_prompt, stream=sub_stream, subagent_id=task_sid,
                ))

        def _on_token(chunk: str) -> None:
            if is_aborted():
                return
            _end_think()
            sub_chunks.append(chunk)
            pending_delta_chunks.append(chunk)
            now_t = time.time()
            if now_t - last_flush_t[0] >= 0.04:
                last_flush_t[0] = now_t
                delta = "".join(pending_delta_chunks)
                pending_delta_chunks.clear()
                clean_d = sub_filter.feed(delta)
                if clean_d and sub_stream is not None:
                    try:
                        sub_stream.append("text_delta", text=clean_d)
                    except Exception:
                        pass

        def _on_server_tool(name: str, phase: str, detail: str) -> None:
            if is_aborted():
                return
            _end_think()
            is_done = str(phase or "").lower() in ("end", "done", "finish", "finished", "result", "error")
            if sub_stream is not None:
                try:
                    if is_done:
                        sub_stream.append("tool_result", tool=name, target=detail, result={"output": detail, "success": phase != "error"}, ok=(phase != "error"))
                    else:
                        sub_stream.append("tool_start", tool=name, target=detail)
                except Exception:
                    pass

        sub_params = dict(gen_params or {})
        sub_params.setdefault("stream_timeout", (15.0, 90.0))
        txt, think_res = _call_with_retry(
            lambda: stream_chat_completion(
                provider_id=sub_provider,
                model_id=sub_model,
                messages=history,
                api_key=api_key,
                generation_params=sub_params,
                is_aborted=is_aborted,
                on_token=_on_token,
                on_thinking=_on_thinking,
                on_tool=_on_server_tool,
            ),
            is_aborted,
        )
        _end_think()
        rem = "".join(pending_delta_chunks)
        pending_delta_chunks.clear()
        clean_rem = (sub_filter.feed(rem) + sub_filter.flush()).strip()
        if clean_rem and sub_stream is not None:
            try:
                sub_stream.append("text_delta", text=clean_rem)
            except Exception:
                pass
        if think_res and task is not None:
            setattr(task, "thinking", strip_internal_markup(think_res))
        return txt or ""

    try:
        ctx = AgentContext(workdir=workdir)
        ctx.mode = mode
        ctx.session_id = session_id
        runner = AgentRunner(ctx)
        res_b = runner.execute_subagents(
            calls,
            on_progress=_on_progress,
            is_local=False,
            model_call=_model_call,
            max_turns=max_turns,
        )
    except Exception as exc:
        res_b = {"success": False, "error": str(exc), "subagents": []}
    finally:
        stop_monitor.set()
        mon_thread.join(timeout=2.0)
        _flush_streams_and_status()

    _atomic_write_json(result_path, res_b)
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(2)
    raise SystemExit(run_worker_job(sys.argv[1]))
