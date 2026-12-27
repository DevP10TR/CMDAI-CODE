import http.server
import json
import os
import secrets
import socket
import socketserver
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .local_auth import (
    foreign_request_reason,
    is_loopback,
    new_token,
    token_from_headers,
    tokens_match,
)
from .model_directory import (
    get_structured_directory,
    record_recent_model,
    toggle_pin_model,
)
from .sessions import SessionManager, clean_title_from_prompt, format_relative_time
from .web_overview import (
    build_ast_overview,
    get_git_overview,
    get_settings_payload,
    list_workspace_files,
    read_workspace_file,
    transcribe_web_voice_wav,
    update_settings_payload,
)


class BackgroundHTTPServer:

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        app_ref: Optional[Any] = None,
        workdir: Optional[str] = None,
    ):
        self.host = host
        self.port = port
        self.app_ref = app_ref
        self.workdir = os.path.abspath(workdir or os.getcwd())
        self._server: Optional[socketserver.ThreadingTCPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.is_running = False

        # Every request needs one of these tokens. Until /tunnel, /live or
        # `cmdai code --serve` sets one, the server refuses everything.
        self._lock = threading.Lock()
        self._remote_token: str = ""
        self._remote_pin: str = ""
        self._remote_enabled: bool = False
        self._api_token: str = ""
        self._spectate_token: str = ""
        self._spectate_enabled: bool = False

    def start(self) -> bool:
        if self.is_running:
            return True

        handler_cls = self._create_handler()
        for candidate_port in (self.port, 0):
            try:
                socketserver.ThreadingTCPServer.allow_reuse_address = True
                self._server = socketserver.ThreadingTCPServer((self.host, candidate_port), handler_cls)
                self.port = int(self._server.server_address[1])
                self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
                self._thread.start()
                self.is_running = True
                return True
            except Exception:
                self._server = None
        self.is_running = False
        return False

    def stop(self) -> None:
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        self.is_running = False

    def enable_remote(self, pin: Optional[str] = None) -> Tuple[str, str]:
        with self._lock:
            token = secrets.token_urlsafe(18)
            pin_val = pin if pin is not None else f"{secrets.randbelow(1000000):06d}"
            self._remote_token = token
            self._remote_pin = pin_val
            self._remote_enabled = True
            return token, pin_val

    def enable_api(self, token: str = "") -> str:
        """Let `cmdai code --serve` clients in with this token; returns it."""
        with self._lock:
            self._api_token = token.strip() or new_token()
            return self._api_token

    def revoke_remote(self) -> None:
        with self._lock:
            self._remote_token = ""
            self._remote_pin = ""
            self._remote_enabled = False

    def is_remote_authorized(self, token_header: str) -> bool:
        with self._lock:
            if self._remote_enabled and tokens_match(token_header, self._remote_token):
                return True
            return tokens_match(token_header, self._api_token)

    def enable_spectate(self) -> str:
        with self._lock:
            token = secrets.token_urlsafe(18)
            self._spectate_token = token
            self._spectate_enabled = True
            return token

    def revoke_spectate(self) -> None:
        with self._lock:
            self._spectate_token = ""
            self._spectate_enabled = False

    def is_spectate_authorized(self, token_header: str) -> bool:
        with self._lock:
            if self._spectate_enabled and tokens_match(token_header, self._spectate_token):
                return True
        return self.is_remote_authorized(token_header)

    def _get_live_spectate_payload(self) -> Dict[str, Any]:
        base = self._get_state_payload()
        app = self.app_ref
        live_transcript: List[Dict[str, Any]] = []
        live_phase = "idle"
        live_detail = ""
        if app is not None:
            try:
                chat_scroll = app.query_one("#chat-scroll")
                children = list(getattr(chat_scroll, "children", []) or [])
            except Exception:
                children = []
            for child in children:
                cls_name = type(child).__name__
                if cls_name == "UserMessageCard":
                    u_item: Dict[str, Any] = {
                        "kind": "user",
                        "text": str(getattr(child, "prompt", "") or ""),
                        "time": str(getattr(child, "time_str", "") or ""),
                    }
                    raw_imgs = getattr(child, "images", None)
                    if raw_imgs:
                        try:
                            from .images import serialize_images_for_ui

                            ui_imgs = serialize_images_for_ui(raw_imgs, max_dim=480)
                            if ui_imgs:
                                u_item["images"] = ui_imgs
                        except Exception:
                            pass
                    live_transcript.append(u_item)
                elif cls_name == "AssistantTurnCard":
                    card_start_idx = len(live_transcript)
                    card_gen = bool(getattr(child, "is_generating", False))
                    seen_tb_ids = set()

                    def _emit_tb(tb_obj: Any) -> None:
                        nonlocal live_phase
                        if tb_obj is None or id(tb_obj) in seen_tb_ids:
                            return
                        seen_tb_ids.add(id(tb_obj))
                        th_txt = str(getattr(tb_obj, "thinking_text", "") or "").strip()
                        if th_txt:
                            live_transcript.append({"kind": "thinking", "text": th_txt})
                        if not getattr(tb_obj, "is_finished", True):
                            live_phase = "thinking"

                    tc = getattr(child, "thinking_container", None)
                    if tc is not None:
                        for tc_child in list(getattr(tc, "children", []) or []):
                            _emit_tb(tc_child)
                    _emit_tb(getattr(child, "thinking_block", None))

                    flow = getattr(child, "flow_container", None)
                    flow_items = list(getattr(flow, "children", []) or []) if flow is not None else []
                    if not flow_items and getattr(child, "_pending_mounts", None):
                        flow_items = list(getattr(child, "_pending_mounts", []) or [])
                    for fc in flow_items:
                        fc_cls = type(fc).__name__
                        if fc_cls == "ThinkingBlock":
                            _emit_tb(fc)
                        elif fc_cls == "ToolBlock" or hasattr(fc, "tool_name"):
                            is_run = bool(getattr(fc, "tool_running", False))
                            t_label = str(getattr(fc, "subagent_role", "") or getattr(fc, "tool_name", "tool") or "tool")
                            t_tgt = str(getattr(fc, "target", "") or "")
                            if is_run:
                                live_phase = "tool"
                                live_detail = f"{t_label} {t_tgt}".strip()
                            raw_res = getattr(fc, "result_data", None)
                            if isinstance(raw_res, dict):
                                res_d = dict(raw_res)
                            else:
                                res_d = {
                                    "success": not bool(getattr(fc, "has_error", False)),
                                    "content": str(getattr(fc, "details_text", "") or ""),
                                }
                            live_transcript.append({
                                "kind": "tool",
                                "tool": t_label,
                                "target": t_tgt,
                                "running": is_run,
                                "elapsed_text": str(getattr(fc, "elapsed_text", "") or ""),
                                "result": res_d,
                            })
                        else:
                            raw_md = str(getattr(fc, "_raw_markdown", "") or "").strip()
                            if raw_md:
                                live_transcript.append({"kind": "assistant", "text": raw_md, "streaming": False})

                    gen_tool = str(getattr(child, "generating_tool_name", "") or "").strip()
                    if gen_tool:
                        gen_tgt = str(getattr(child, "generating_tool_target", "") or "").strip()
                        live_phase = "tool"
                        live_detail = f"{gen_tool} {gen_tgt}".strip()
                        live_transcript.append({
                            "kind": "tool",
                            "tool": gen_tool,
                            "target": gen_tgt,
                            "running": True,
                            "elapsed_text": "",
                            "result": {},
                        })

                    raw_text = str(getattr(child, "raw_text", "") or "").strip()
                    if raw_text:
                        if (
                            live_transcript
                            and live_transcript[-1].get("kind") == "assistant"
                            and live_transcript[-1].get("text") == raw_text
                        ):
                            if card_gen:
                                live_transcript[-1]["streaming"] = True
                        else:
                            live_transcript.append({
                                "kind": "assistant",
                                "text": raw_text,
                                "streaming": card_gen,
                            })
                        if card_gen:
                            live_phase = "writing"

                    if card_gen:
                        if live_transcript and live_transcript[-1].get("kind") == "assistant":
                            live_transcript[-1]["streaming"] = True
                            if live_phase == "idle":
                                live_phase = "writing"
                        if len(live_transcript) == card_start_idx:
                            live_transcript.append({"kind": "loading", "text": "Thinking..."})
                            live_phase = "loading"

            if not live_transcript:
                try:
                    from .images import serialize_images_for_ui

                    raw_tr = [dict(x) for x in list(getattr(app, "_transcript", []) or []) if isinstance(x, dict)]
                    for item in raw_tr:
                        if item.get("kind") == "user" and item.get("images"):
                            item["images"] = serialize_images_for_ui(item.get("images"), max_dim=480)
                    live_transcript = raw_tr
                except Exception:
                    live_transcript = []
            else:
                try:
                    user_msg_imgs = [
                        m.get("images") or []
                        for m in (base.get("messages") or [])
                        if isinstance(m, dict) and m.get("role") == "user"
                    ]
                    u_ptr = 0
                    for item in live_transcript:
                        if isinstance(item, dict) and item.get("kind") == "user":
                            if not item.get("images") and u_ptr < len(user_msg_imgs) and user_msg_imgs[u_ptr]:
                                item["images"] = list(user_msg_imgs[u_ptr])
                            u_ptr += 1
                except Exception:
                    pass

        if bool(base.get("is_generating")) and live_phase == "idle":
            live_phase = "writing" if str(base.get("streaming_text") or "").strip() else "loading"

        return {
            **base,
            "ok": True,
            "spectate": True,
            "live_phase": live_phase,
            "live_detail": live_detail,
            "transcript": live_transcript,
        }

    def _get_state_payload(self) -> Dict[str, Any]:
        app = self.app_ref
        if app is None:
            return {
                "messages": [],
                "streaming_text": "",
                "is_generating": False,
                "model_id": "",
                "provider_id": "",
                "mode": "auto",
                "workdir": os.getcwd(),
                "session_id": "",
                "session_title": "CMDAI CODE",
            }

        raw_msgs = list(getattr(app, "messages", []) or [])
        ui_msgs: List[Dict[str, Any]] = []
        for m in raw_msgs:
            role = m.get("role", "")
            if role not in ("user", "assistant"):
                continue
            content = m.get("content", "")
            if isinstance(content, list):
                content = "\n".join(
                    str(part.get("text", "")) for part in content if isinstance(part, dict)
                )
            msg_obj: Dict[str, Any] = {
                "role": role,
                "content": str(content or ""),
                "thinking": str(m.get("thinking") or ""),
                "tools": m.get("tools") or [],
                "model": str(m.get("model") or getattr(app, "current_model_id", "")),
            }
            if role == "user" and m.get("images"):
                try:
                    from .images import serialize_images_for_ui

                    ui_imgs = serialize_images_for_ui(m.get("images"), max_dim=480)
                    if ui_imgs:
                        msg_obj["images"] = ui_imgs
                except Exception:
                    pass
            ui_msgs.append(msg_obj)

        title = "CMDAI CODE"
        for m in ui_msgs:
            if m["role"] == "user" and m["content"].strip():
                title = clean_title_from_prompt(m["content"]) or "CMDAI CODE"
                break

        mode = str(getattr(app, "agent_mode", None) or getattr(app, "mode", "auto") or "auto").lower()
        return {
            "messages": ui_msgs,
            "streaming_text": str(getattr(app, "_remote_stream_buffer", "") or ""),
            "is_generating": bool(getattr(app, "is_generating", False)),
            "model_id": str(getattr(app, "current_model_id", "") or ""),
            "provider_id": str(getattr(app, "current_provider", "") or ""),
            "mode": mode,
            "workdir": str(getattr(app, "workdir", os.getcwd()) or ""),
            "session_id": str(getattr(app, "current_session_id", "") or ""),
            "session_title": title,
        }

    def _get_sessions_payload(self) -> Dict[str, Any]:
        app = self.app_ref
        workdir = getattr(app, "workdir", os.getcwd()) if app else os.getcwd()
        sm: SessionManager = getattr(app, "session_manager", None) or SessionManager(project_dir=workdir)
        raw_list = sm.list_sessions(current_dir=workdir) or []
        out = []
        for item in raw_list[:60]:
            out.append({
                "id": item.get("id", ""),
                "title": item.get("title") or item.get("id", "Session"),
                "updated_rel": format_relative_time(item.get("updated_at") or item.get("timestamp")),
                "msg_count": int(item.get("msg_count") or item.get("message_count") or 0),
                "model": item.get("model") or "",
            })
        return {"sessions": out}

    def _call_app(self, fn_name: str, *args: Any) -> bool:
        app = self.app_ref
        if app is None:
            return False
        fn = getattr(app, fn_name, None)
        if not callable(fn):
            return False
        call_from_thread = getattr(app, "call_from_thread", None)
        if callable(call_from_thread):
            try:
                call_from_thread(fn, *args)
                return True
            except Exception:
                pass
        try:
            fn(*args)
            return True
        except Exception:
            return False

    def _create_handler(self):
        server_self = self

        class CMDAIHTTPHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _check_remote_auth(self) -> bool:
                if server_self.is_remote_authorized(token_from_headers(self.headers)):
                    return True
                self._send_json({"error": "Unauthorized"}, status=401)
                return False

            def _allow(self, path: str) -> bool:
                """Gate in front of every endpoint, so none can be left open."""
                reason = foreign_request_reason(self.headers, local_only=is_loopback(server_self.host))
                if reason:
                    self._send_json({"error": reason}, status=403)
                    return False
                if path.startswith("/api/live/"):
                    if server_self.is_spectate_authorized(token_from_headers(self.headers)):
                        return True
                    self._send_json({"error": "Unauthorized"}, status=401)
                    return False
                return self._check_remote_auth()

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)
                if not self._allow(path):
                    return

                if path in ("/", "/api/version"):
                    self._send_json({
                        "version": "1.2.0",
                        "status": "CMDAI CODE background server online",
                        "active_model": getattr(server_self.app_ref, "current_model_id", "none"),
                    })
                elif path == "/api/v1/health":
                    self._send_json({
                        "ok": True,
                        "service": "cmdai-code",
                        "workdir": server_self.workdir,
                        "headless": server_self.app_ref is None,
                    })
                elif path == "/api/v1/sessions":
                    if not self._check_remote_auth():
                        return
                    sm = SessionManager()
                    sessions = sm.list_sessions(current_dir=server_self.workdir)
                    self._send_json({"ok": True, "sessions": sessions})
                elif path == "/api/tags":
                    self._send_json({
                        "models": [
                            {
                                "name": getattr(server_self.app_ref, "current_model_id", "cmdai-code"),
                                "model": getattr(server_self.app_ref, "current_model_id", "cmdai-code"),
                                "modified_at": "2026-11-19T00:00:00Z",
                                "size": 7000000000,
                            }
                        ]
                    })
                elif path == "/api/remote/state":
                    if not self._check_remote_auth():
                        return
                    self._send_json(server_self._get_state_payload())
                elif path == "/api/remote/sessions":
                    if not self._check_remote_auth():
                        return
                    self._send_json(server_self._get_sessions_payload())
                elif path == "/api/remote/models":
                    if not self._check_remote_auth():
                        return
                    force = query.get("refresh", ["0"])[0] in ("1", "true")
                    app = server_self.app_ref
                    ap = getattr(app, "current_provider", "") if app else ""
                    am = getattr(app, "current_model_id", "") if app else ""
                    directory = get_structured_directory(
                        active_provider=ap,
                        active_model=am,
                        force_refresh=force,
                    )
                    self._send_json(directory)
                elif path == "/api/remote/ast":
                    if not self._check_remote_auth():
                        return
                    wd = getattr(server_self.app_ref, "workdir", os.getcwd()) if server_self.app_ref else os.getcwd()
                    self._send_json(build_ast_overview(wd))
                elif path == "/api/remote/git":
                    if not self._check_remote_auth():
                        return
                    wd = getattr(server_self.app_ref, "workdir", os.getcwd()) if server_self.app_ref else os.getcwd()
                    self._send_json(get_git_overview(wd))
                elif path == "/api/remote/files":
                    if not self._check_remote_auth():
                        return
                    wd = getattr(server_self.app_ref, "workdir", os.getcwd()) if server_self.app_ref else os.getcwd()
                    self._send_json({"files": list_workspace_files(wd)})
                elif path == "/api/remote/file":
                    if not self._check_remote_auth():
                        return
                    wd = getattr(server_self.app_ref, "workdir", os.getcwd()) if server_self.app_ref else os.getcwd()
                    rel = query.get("path", [""])[0]
                    self._send_json(read_workspace_file(wd, rel))
                elif path == "/api/remote/settings":
                    if not self._check_remote_auth():
                        return
                    self._send_json(get_settings_payload())
                elif path == "/api/live/state":
                    tok = self.headers.get("X-CMDAI-Token", "")
                    if not server_self.is_spectate_authorized(tok):
                        self._send_json({"error": "Unauthorized"}, status=401)
                        return
                    self._send_json(server_self._get_live_spectate_payload())
                elif path == "/api/live/events":
                    tok = self.headers.get("X-CMDAI-Token", "")
                    if not server_self.is_spectate_authorized(tok):
                        self._send_json({"error": "Unauthorized"}, status=401)
                        return
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache, no-transform")
                    self.send_header("X-Accel-Buffering", "no")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    last_raw = ""
                    last_ping = time.monotonic()
                    try:
                        while server_self.is_running and server_self.is_spectate_authorized(tok):
                            payload = server_self._get_live_spectate_payload()
                            raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                            if raw_json != last_raw:
                                last_raw = raw_json
                                self.wfile.write(f"data: {raw_json}\n\n".encode("utf-8"))
                                self.wfile.flush()
                                last_ping = time.monotonic()
                            elif time.monotonic() - last_ping >= 15.0:
                                self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                                last_ping = time.monotonic()
                            time.sleep(0.06)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                else:
                    self._send_json({"error": "Endpoint not found"}, status=404)

            def do_POST(self):
                parsed = urlparse(self.path)
                path = parsed.path
                if not self._allow(path):
                    return
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len).decode("utf-8", errors="replace") if content_len > 0 else "{}"
                try:
                    data = json.loads(body)
                except Exception:
                    data = {}

                if path in ("/api/chat", "/api/generate", "/v1/chat/completions"):
                    self._send_json({
                        "id": "chatcmpl-cmdai",
                        "object": "chat.completion",
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "CMDAI CODE background server response.",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                    })
                elif path == "/api/v1/run":
                    if not self._check_remote_auth():
                        return
                    prompt = str(data.get("prompt", "")).strip()
                    if not prompt:
                        self._send_json({"ok": False, "error": "Empty prompt"}, status=400)
                        return
                    from .headless import run_headless
                    req_workdir = str(data.get("workdir") or server_self.workdir)
                    stream_sse = bool(data.get("stream", False))
                    if stream_sse:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Connection", "close")
                        self.end_headers()

                        def _on_ev(ev: Dict[str, Any]) -> None:
                            try:
                                line = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                                self.wfile.write(line)
                                self.wfile.flush()
                            except Exception:
                                pass

                        res = run_headless(
                            prompt=prompt,
                            workdir=req_workdir,
                            provider=str(data.get("provider") or ""),
                            model=str(data.get("model") or ""),
                            continue_session=bool(data.get("continue_session", False)),
                            session_id=str(data.get("session_id") or ""),
                            title=str(data.get("title") or ""),
                            files=data.get("files") if isinstance(data.get("files"), list) else None,
                            max_turns=int(data.get("max_turns") or 0),
                            allowed_tools=data.get("allowed_tools") if isinstance(data.get("allowed_tools"), list) else None,
                            disallowed_tools=data.get("disallowed_tools") if isinstance(data.get("disallowed_tools"), list) else None,
                            max_budget_usd=float(data.get("max_budget_usd") or 0.0),
                            json_schema=data.get("json_schema") if isinstance(data.get("json_schema"), dict) else None,
                            on_event=_on_ev,
                        )
                        _on_ev({"type": "result", **res})
                    else:
                        res = run_headless(
                            prompt=prompt,
                            workdir=req_workdir,
                            provider=str(data.get("provider") or ""),
                            model=str(data.get("model") or ""),
                            continue_session=bool(data.get("continue_session", False)),
                            session_id=str(data.get("session_id") or ""),
                            title=str(data.get("title") or ""),
                            files=data.get("files") if isinstance(data.get("files"), list) else None,
                            max_turns=int(data.get("max_turns") or 0),
                            allowed_tools=data.get("allowed_tools") if isinstance(data.get("allowed_tools"), list) else None,
                            disallowed_tools=data.get("disallowed_tools") if isinstance(data.get("disallowed_tools"), list) else None,
                            max_budget_usd=float(data.get("max_budget_usd") or 0.0),
                            json_schema=data.get("json_schema") if isinstance(data.get("json_schema"), dict) else None,
                        )
                        self._send_json(res, status=200 if res.get("ok") else 500)
                elif path == "/api/remote/prompt":
                    if not self._check_remote_auth():
                        return
                    prompt = str(data.get("prompt", "")).strip()
                    if not prompt:
                        self._send_json({"ok": False, "error": "Empty prompt"}, status=400)
                        return
                    ok = server_self._call_app("submit_remote_prompt", prompt)
                    self._send_json({"ok": ok})
                elif path == "/api/remote/stop":
                    if not self._check_remote_auth():
                        return
                    ok = server_self._call_app("stop_remote_generation")
                    self._send_json({"ok": ok})
                elif path == "/api/remote/mode":
                    if not self._check_remote_auth():
                        return
                    mode = str(data.get("mode", "auto")).strip().lower()
                    ok = server_self._call_app("set_remote_mode", mode)
                    self._send_json({"ok": ok, "mode": mode})
                elif path == "/api/remote/models/select":
                    if not self._check_remote_auth():
                        return
                    pid = str(data.get("provider_id", "")).strip()
                    mid = str(data.get("model_id", "")).strip()
                    if not pid or not mid:
                        self._send_json({"ok": False, "error": "Missing provider_id or model_id"}, status=400)
                        return
                    record_recent_model(pid, mid)
                    ok = server_self._call_app("select_remote_model", pid, mid)
                    self._send_json({"ok": ok, "provider_id": pid, "model_id": mid})
                elif path == "/api/remote/models/pin":
                    if not self._check_remote_auth():
                        return
                    pid = str(data.get("provider_id", "")).strip()
                    mid = str(data.get("model_id", "")).strip()
                    pinned = toggle_pin_model(pid, mid)
                    self._send_json({"ok": True, "pinned": pinned})
                elif path == "/api/remote/sessions/select":
                    if not self._check_remote_auth():
                        return
                    sid = str(data.get("session_id", "")).strip()
                    ok = server_self._call_app("select_remote_session", sid)
                    self._send_json({"ok": ok, "session_id": sid})
                elif path == "/api/remote/sessions/new":
                    if not self._check_remote_auth():
                        return
                    ok = server_self._call_app("new_remote_session")
                    self._send_json({"ok": ok})
                elif path == "/api/remote/revoke":
                    if not self._check_remote_auth():
                        return
                    server_self.revoke_remote()
                    self._send_json({"ok": True})
                elif path == "/api/live/revoke":
                    tok = self.headers.get("X-CMDAI-Token", "")
                    if not server_self.is_spectate_authorized(tok):
                        self._send_json({"error": "Unauthorized"}, status=401)
                        return
                    server_self.revoke_spectate()
                    self._send_json({"ok": True})
                elif path == "/api/remote/settings":
                    if not self._check_remote_auth():
                        return
                    updated = update_settings_payload(data if isinstance(data, dict) else {})
                    self._send_json({"ok": True, "settings": updated})
                elif path == "/api/remote/voice/transcribe":
                    if not self._check_remote_auth():
                        return
                    wav_b64 = str(data.get("audio_wav_base64") or "")
                    res = transcribe_web_voice_wav(wav_b64)
                    self._send_json(res, status=200 if res.get("ok") else 400)
                else:
                    self._send_json({"error": "Endpoint not found"}, status=404)

            def _send_json(self, data: Dict[str, Any], status: int = 200):
                payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        return CMDAIHTTPHandler
