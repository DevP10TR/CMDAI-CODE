"""Agent Client Protocol: an editor drives CMDAI CODE over JSON-RPC on stdin and stdout.

https://agentclientprotocol.com. The editor starts `cmdai code acp`, and each of
its sessions is a conversation that ends together with this process.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from typing import IO, Any, Callable, Dict, List, Optional, Tuple

from ..service.conversations import APPROVAL, ConversationManager, ServiceError

PROTOCOL_VERSION = 1
_KINDS = {"read": "read", "ls": "read", "glob": "search", "search": "search", "code_search": "search", "write": "edit",
          "edit": "edit", "multi_edit": "edit", "command": "execute", "web": "fetch"}


def _prompt_text(blocks: Any) -> str:
    parts: List[str] = []
    for block in blocks if isinstance(blocks, list) else []:
        kind = block.get("type") if isinstance(block, dict) else ""
        if kind == "text":
            parts.append(str(block.get("text") or ""))
        elif kind == "resource_link":
            parts.append(str(block.get("uri") or ""))
        elif kind == "resource":
            inner = block.get("resource") or {}
            parts.append(f"<file uri=\"{inner.get('uri', '')}\">\n{inner.get('text', '')}\n</file>")
    return "\n\n".join(p for p in parts if p.strip())


class ACPServer:
    def __init__(self, workdir: str = ".", completion_fn: Optional[Callable[..., Tuple[str, str]]] = None) -> None:
        self.workdir = os.path.abspath(workdir)
        self.folders: List[str] = []
        self._temp = tempfile.TemporaryDirectory(prefix="cmdai-acp-", ignore_cleanup_errors=True)
        self.manager = ConversationManager(self._temp.name, self._settings, completion_fn, max_running=8)
        self._write_lock = threading.Lock()
        self._out: IO[str] = sys.stdout
        self._asked: Dict[int, Callable[[Dict[str, Any]], None]] = {}
        self._next = 0

    def _settings(self) -> Dict[str, Any]:
        from ..service.server import _mcp_names

        return {"folders": self.folders, "mcp": _mcp_names(), "browser": True, "subagents": True}

    def _send(self, message: Dict[str, Any]) -> None:
        with self._write_lock:
            self._out.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            self._out.flush()

    def handle(self, message: Dict[str, Any]) -> None:
        if "method" not in message:
            answer = self._asked.pop(message.get("id"), None) if isinstance(message.get("id"), int) else None
            if answer:
                answer(message.get("result") or {})
            return
        method, params, number = message["method"], message.get("params") or {}, message.get("id")
        try:
            if method == "session/prompt":
                cid = str(params.get("sessionId") or "")
                after = self.manager.get(cid).seq
                run = self.manager.send(cid, _prompt_text(params.get("prompt")))
                threading.Thread(target=self._follow, args=(number, cid, after, run), daemon=True).start()
                return
            result = self._call(method, params)
        except ServiceError as exc:
            if number is not None:
                self._send({"id": number, "error": {"code": -32602, "message": str(exc)}})
            return
        if number is None:
            return
        if result is None:
            self._send({"id": number, "error": {"code": -32601, "message": f"Method not found: {method}"}})
        else:
            self._send({"id": number, "result": result})

    def _call(self, method: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if method == "initialize":
            from .. import __version__

            return {
                "protocolVersion": PROTOCOL_VERSION,
                "agentCapabilities": {"loadSession": False, "promptCapabilities": {"embeddedContext": True}},
                "agentInfo": {"name": "cmdai-code", "title": "CMDAI CODE", "version": __version__},
                "authMethods": [],
            }
        if method == "session/new":
            folder = os.path.realpath(str(params.get("cwd") or self.workdir))
            if folder not in self.folders:
                self.folders.append(folder)
            conv = self.manager.create(folder)
            modes = [{"id": m, "name": m.capitalize()} for m in ("auto", "plan", "code")]
            return {"sessionId": conv.id, "modes": {"currentModeId": conv.mode, "availableModes": modes}}
        if method == "session/set_mode":
            self.manager.update(str(params.get("sessionId") or ""), {"mode": str(params.get("modeId") or "")})
            return {}
        if method == "session/cancel":
            self.manager.stop(str(params.get("sessionId") or ""))
            return {}
        return None

    def _update(self, cid: str, kind: str, **data: Any) -> None:
        self._send({"method": "session/update", "params": {"sessionId": cid, "update": {"sessionUpdate": kind, **data}}})

    def _say(self, cid: str, text: str) -> None:
        self._update(cid, "agent_message_chunk", content={"type": "text", "text": text})

    def _follow(self, number: Any, cid: str, after: int, run: int) -> None:
        """Pass everything that happens in one run to the editor, then answer its request."""
        tool = ""
        while True:
            for event in self.manager.events(cid, after):
                after, kind = event["seq"], event["type"]
                if event["run"] < run:
                    continue
                if kind == "message":
                    self._say(cid, event["text"] + "\n\n")
                elif kind == "tool_start":
                    tool = f"tool-{after}"
                    self._update(cid, "tool_call", toolCallId=tool, title=event["tool"], status="in_progress",
                                 kind=_KINDS.get(event["tool"], "other"))
                elif kind == "tool":
                    result = event["result"] if isinstance(event["result"], dict) else {}
                    good = bool(result.get("success", result.get("ok", True)))
                    text = str(result.get("error") or result.get("stdout") or result.get("content") or "")
                    fields = {"toolCallId": tool or f"tool-{after}", "status": "completed" if good else "failed",
                              "content": [{"type": "content", "content": {"type": "text", "text": text}}] if text else []}
                    if tool:
                        self._update(cid, "tool_call_update", **fields)
                    else:
                        # Quick tools end before their start was read.
                        self._update(cid, "tool_call", title=event["tool"], kind=_KINDS.get(event["tool"], "other"), **fields)
                    tool = ""
                elif kind == "question":
                    self._ask(cid, event)
                elif kind == "result":
                    if event["status"] == "failed":
                        self._send({"id": number, "error": {"code": -32603, "message": str(event.get("error") or "Failed")}})
                    else:
                        self._send({"id": number, "result": {"stopReason": "cancelled" if event["status"] == "stopped" else "end_turn"}})
                    return
            time.sleep(0.03)

    def _ask(self, cid: str, question: Dict[str, Any]) -> None:
        options = question["options"]
        if not options:
            # The protocol only has choices. The question is shown, and the agent decides.
            self._say(cid, question["text"] + "\n\n")
            self.manager.answer(cid, question["id"], "")
            return
        kinds = ["allow_once", "allow_always", "reject_once"] if options == APPROVAL else ["allow_once"] * len(options)

        def chosen(result: Dict[str, Any]) -> None:
            outcome = result.get("outcome") or {}
            index = str(outcome.get("optionId") or "")
            answer = options[int(index)] if index.isdecimal() and int(index) < len(options) else ""
            try:
                self.manager.answer(cid, question["id"], answer)
            except ServiceError:
                pass  # stopped in the meantime

        with self._write_lock:
            self._next += 1
            number = self._next
            self._asked[number] = chosen
        self._send({"id": number, "method": "session/request_permission", "params": {
            "sessionId": cid,
            "toolCall": {"toolCallId": f"ask-{question['id']}", "title": f"{question['text']} {question['detail']}".strip()},
            "options": [{"optionId": str(i), "name": o, "kind": k} for i, (o, k) in enumerate(zip(options, kinds))],
        }})

    def serve_stdio(self, stdin: Optional[IO[str]] = None, stdout: Optional[IO[str]] = None) -> None:
        self._out = stdout or sys.stdout
        previous, sys.stdout = sys.stdout, sys.stderr  # a stray print would break the protocol
        try:
            for line in stdin or sys.stdin:
                raw = line.lstrip("\ufeff").strip()
                if not raw:
                    continue
                try:
                    message = json.loads(raw)
                    if not isinstance(message, dict):
                        raise ValueError("not an object")
                except ValueError as exc:
                    self._send({"id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}})
                    continue
                self.handle(message)
        finally:
            sys.stdout = previous
            self.manager.close()
            self._temp.cleanup()
