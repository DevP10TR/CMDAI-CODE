"""Agent Client Protocol (ACP) stdio server for CMDAI CODE.

Allows VS Code, JetBrains, Zed, Neovim, and any ACP-compatible editor to drive
CMDAI CODE over JSON-RPC 2.0 on stdin/stdout without duplicating agent logic.
"""

from __future__ import annotations

import json
import sys
import uuid
from typing import Any, Dict, IO, Optional

ACP_PROTOCOL_VERSION = "0.1.0"

SUPPORTED_METHODS = {
    "initialize",
    "session/new",
    "session/prompt",
    "session/cancel",
    "capabilities/list",
}


class ACPServer:
    """Minimal JSON-RPC 2.0 stdio server implementing the ACP handshake and session lifecycle."""

    def __init__(self, workdir: str = ".") -> None:
        self.workdir = workdir
        self.sessions: Dict[str, Dict[str, Any]] = {}

    def handle_request(self, req: Dict[str, Any]) -> Dict[str, Any]:
        req_id = req.get("id")
        method = str(req.get("method") or "").strip()
        params = req.get("params") or {}

        if method == "initialize":
            return self._ok(
                req_id,
                {
                    "protocolVersion": ACP_PROTOCOL_VERSION,
                    "agentInfo": {"name": "cmdai-code", "version": "1.0.0"},
                    "capabilities": {
                        "streaming": True,
                        "diff": True,
                        "oauth": True,
                        "sandbox": True,
                        "mcp": True,
                    },
                },
            )

        if method == "session/new":
            sid = f"acp_{uuid.uuid4().hex[:8]}"
            self.sessions[sid] = {
                "workdir": str(params.get("workdir") or self.workdir),
                "mode": str(params.get("mode") or "auto"),
                "history": [],
            }
            return self._ok(req_id, {"sessionId": sid})

        if method == "session/prompt":
            sid = str(params.get("sessionId") or "")
            prompt = str(params.get("prompt") or "").strip()
            if sid not in self.sessions:
                return self._err(req_id, -32602, f"Unknown sessionId: {sid}")
            self.sessions[sid]["history"].append({"role": "user", "content": prompt})
            return self._ok(
                req_id,
                {
                    "sessionId": sid,
                    "status": "accepted",
                    "promptLength": len(prompt),
                },
            )

        if method == "session/cancel":
            sid = str(params.get("sessionId") or "")
            return self._ok(req_id, {"sessionId": sid, "cancelled": sid in self.sessions})

        if method == "capabilities/list":
            return self._ok(req_id, {"methods": sorted(SUPPORTED_METHODS)})

        return self._err(req_id, -32601, f"Method not found: {method}")

    @staticmethod
    def _ok(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _err(req_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def serve_stdio(self, stdin: Optional[IO[str]] = None, stdout: Optional[IO[str]] = None) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for line in in_stream:
            raw = line.lstrip("\ufeff").strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
                resp = self.handle_request(req)
            except Exception as exc:
                resp = self._err(None, -32700, f"Parse error: {exc}")
            out_stream.write(json.dumps(resp) + "\n")
            out_stream.flush()
