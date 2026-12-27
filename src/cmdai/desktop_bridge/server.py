"""Cross-platform FastAPI bridge for CMDAI CODE Desktop (Rust + Python).

This module lives in ``src/cmdai/desktop_bridge/`` and is marked immutable
against CLI GitHub updates in ``desktop/desktop_sync_manifest.json``. It
dynamically imports the shared Python core (``agent``, ``core``, ``indexer``,
``mcp``, ``editor.core``) so CLI updates land seamlessly in Desktop without
altering the desktop shell or UI.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import difflib
import json
import os
import platform
import queue as std_queue
import shutil
import subprocess
import tempfile
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_THIS_FILE = Path(__file__).resolve()
_APP_ROOT = _THIS_FILE.parents[3]
_SRC_DIR = _APP_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import uvicorn

from cmdai.desktop_bridge.automations_api import register_automations, start_when_due
from cmdai.desktop_bridge.cli_parity import register_cli_parity
from cmdai.core.local_auth import (
    BRIDGE_TOKEN_ENV,
    foreign_request_reason,
    new_token,
    token_from_headers,
    tokens_match,
)
from cmdai.core.capabilities import (
    clean_model_name,
    cycle_order,
    forget_uncached_capabilities,
    get_model_capability,
    normalize_level,
    note_reasoning_observed,
)
from cmdai.core.checkpoints import CheckpointManager
from cmdai.core.model_paths import list_gguf_files
from cmdai.core.path_utils import is_within, normalize_separators
from cmdai.core.providers import PROVIDERS_CATALOG, load_custom_providers
from cmdai.core.pty_terminal import get_pty_terminal
from cmdai.core.sessions import SessionManager, clean_title_from_prompt, format_relative_time
from cmdai.core.settings import SettingsManager
from cmdai.indexer.ast_indexer import extract_symbols_from_code
from cmdai.indexer.repo_map import build_repo_graph
from cmdai.mcp.client import MCPClient

try:
    from cmdai.editor.core.diagnostics import linter, scan_project
    from cmdai.editor.core.format import format_source, formatter_available
except ModuleNotFoundError:
    import types

    _ed_pkg = types.ModuleType("cmdai.editor")
    _ed_pkg.__path__ = [str(_SRC_DIR / "cmdai" / "editor")]
    sys.modules["cmdai.editor"] = _ed_pkg
    from cmdai.editor.core.diagnostics import linter, scan_project
    from cmdai.editor.core.format import format_source, formatter_available


def _rust_binary_path(app_root: Path) -> Optional[Path]:
    exe_name = "cmdai-desktop.exe" if os.name == "nt" else "cmdai-desktop"
    candidates = [
        app_root / "desktop" / "target" / "release" / exe_name,
        app_root / "desktop" / "target" / "debug" / exe_name,
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _run_rust_cli(app_root: Path, args: List[str], timeout: int = 30) -> Optional[Dict[str, Any]]:
    bin_path = _rust_binary_path(app_root)
    if not bin_path:
        return None
    try:
        proc = subprocess.run(
            [str(bin_path)] + args,
            cwd=str(app_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return json.loads(proc.stdout.strip())
    except Exception:
        return None
    return None


def _python_fallback_platform(app_root: Path) -> Dict[str, Any]:
    sys_name = platform.system().lower()
    os_norm = "windows" if "windows" in sys_name else ("linux" if "linux" in sys_name else sys_name)
    shell = "powershell.exe" if os_norm == "windows" else os.environ.get("SHELL", "bash")
    return {
        "os": os_norm,
        "arch": platform.machine().lower() or "x86_64",
        "shell": shell,
        "shell_flag": "-NoProfile -Command" if os_norm == "windows" else "-lc",
        "app_root": str(app_root).replace("\\", "/"),
        "python_bin": sys.executable,
        "desktop_exe": str(_rust_binary_path(app_root) or "python-fallback"),
        "cross_platform": ["windows", "linux", "macos"],
        "rust_active": _rust_binary_path(app_root) is not None,
    }


def _resolve_git_root(workdir: Path, app_root: Optional[Path] = None) -> Optional[Path]:
    home_dir = Path.home().resolve()
    if (workdir / ".git").exists():
        return workdir
    for parent in workdir.parents:
        try:
            rp = parent.resolve()
            if rp == home_dir or rp.parent == rp:
                continue
        except Exception:
            pass
        if (parent / ".git").exists():
            return parent
    return None


def _human_git_status(code: str) -> str:
    c = (code or "").strip()
    mapping = {
        "??": "new",
        "M": "mod",
        "MM": "mod",
        "AM": "mod",
        "A": "add",
        "D": "del",
        "R": "ren",
        "C": "copy",
        "UU": "conflict",
    }
    return mapping.get(c, c or "mod")


def _git_status_summary(workdir: Path, app_root: Optional[Path] = None) -> Dict[str, Any]:
    git_target = _resolve_git_root(workdir, app_root)
    if not git_target:
        return {"is_repo": False, "branch": "no-git", "commit": "", "changed": [], "branches": []}
    out: Dict[str, Any] = {"is_repo": True, "branch": "main", "commit": "", "changed": [], "branches": ["main"]}
    try:
        br = subprocess.run(
            ["git", "-c", "safe.directory=*", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(git_target),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if br.returncode == 0 and br.stdout.strip():
            out["branch"] = br.stdout.strip()
        br_all = subprocess.run(
            ["git", "-c", "safe.directory=*", "branch", "--format=%(refname:short)"],
            cwd=str(git_target),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if br_all.returncode == 0 and br_all.stdout:
            branches = [b.strip() for b in br_all.stdout.splitlines() if b.strip()]
            if out["branch"] and out["branch"] not in branches:
                branches.insert(0, out["branch"])
            if branches:
                out["branches"] = branches
        cm = subprocess.run(
            ["git", "-c", "safe.directory=*", "rev-parse", "--short", "HEAD"],
            cwd=str(git_target),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if cm.returncode == 0 and cm.stdout.strip():
            val = cm.stdout.strip()
            out["commit"] = "" if val == "HEAD" else val
        st = subprocess.run(
            ["git", "-c", "safe.directory=*", "status", "--porcelain"],
            cwd=str(git_target),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if st.returncode == 0 and st.stdout:
            changed = []
            for raw in st.stdout.splitlines():
                if len(raw) >= 4:
                    code = _human_git_status(raw[:2])
                    path = raw[3:].strip().strip('"').replace("\\", "/")
                    changed.append({"status": code, "path": path})
            out["changed"] = changed[:100]
    except Exception:
        pass
    return out


def _mask_key(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "•" * len(s)
    return f"{s[:4]}••••{s[-4:]}"


def _probe_local_api_models(base_url: str, api_key: str = "") -> List[str]:
    """Quick non-blocking check (<0.12s) for models served by a local OpenAI-compatible server."""
    if not base_url or not _is_local_api_reachable(base_url, timeout=0.08):
        return []
    import urllib.request

    url = base_url.rstrip("/") + "/models"
    req = urllib.request.Request(url, method="GET")
    if api_key.strip():
        req.add_header("Authorization", f"Bearer {api_key.strip()}")
    try:
        with urllib.request.urlopen(req, timeout=0.25) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            data = payload.get("data") or payload.get("models") or []
            out: List[str] = []
            for item in data:
                mid = item.get("id") or item.get("name") or item.get("model") if isinstance(item, dict) else str(item)
                if mid and mid not in out:
                    out.append(str(mid))
            return out
    except Exception:
        return []


def _is_local_api_reachable(base_url: str, timeout: float = 0.2) -> bool:
    if not base_url:
        return False
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _normalize_mode(raw: Optional[str]) -> str:
    m = str(raw or "code").strip().lower()
    if m in ("auto", "code", "plan"):
        return m
    if m == "turbo":
        return "auto"
    return "code"


_PROVIDERS_CACHE: Dict[str, Any] = {"ts": 0.0, "sig": "", "payload": None}


def _invalidate_providers_cache() -> None:
    _PROVIDERS_CACHE["ts"] = 0.0
    _PROVIDERS_CACHE["payload"] = None


def _build_providers_payload(settings_mgr: SettingsManager, force_refresh: bool = False) -> Dict[str, Any]:
    cfg = settings_mgr.config or {}
    sig = json.dumps(
        {
            "dp": cfg.get("default_provider"),
            "dm": cfg.get("default_model"),
            "ak": settings_mgr.configured_key_ids(),
            "cm": cfg.get("custom_models"),
            "cp": cfg.get("custom_providers"),
            "md": (cfg.get("agent") or {}).get("mode"),
            "rl": (cfg.get("generation") or {}).get("reasoning_level"),
        },
        sort_keys=True,
        default=str,
    )
    now = time.monotonic()
    if (
        not force_refresh
        and _PROVIDERS_CACHE["payload"] is not None
        and _PROVIDERS_CACHE["sig"] == sig
        and (now - float(_PROVIDERS_CACHE["ts"])) < 25.0
    ):
        return _PROVIDERS_CACHE["payload"]

    custom_models = cfg.get("custom_models") or {}
    load_custom_providers()

    gguf_paths = list_gguf_files()
    gguf_files = [Path(p).name for p in gguf_paths]
    gguf_by_name = {Path(p).name: str(p) for p in gguf_paths}
    providers_list: List[Dict[str, Any]] = []
    cfg_active_provider = str(cfg.get("default_provider") or "openrouter")
    cfg_active_model = str(cfg.get("default_model") or "")

    for pid, pinfo in PROVIDERS_CATALOG.items():
        key_val = settings_mgr.get_api_key(pid)
        raw_models: List[str] = []
        if pid == "local_gguf":
            raw_models = list(gguf_files) or ["(No .gguf weights found in models/)"]
        elif pid in ("localllmapi", "ollama", "lmstudio"):
            live_models = _probe_local_api_models(pinfo.base_url, key_val)
            for lm in live_models:
                if lm not in raw_models:
                    raw_models.append(lm)
            if pid == cfg_active_provider and cfg_active_model and cfg_active_model not in raw_models:
                raw_models.append(cfg_active_model)
            if pid == "localllmapi" and not raw_models and gguf_files:
                raw_models = list(gguf_files)
        else:
            try:
                from cmdai.core.model_catalog import models_for_provider
                cat_models = models_for_provider(pid) or []
                for cm in cat_models[:80]:
                    mid_c = str(cm.get("id") or "").strip() if isinstance(cm, dict) else str(cm).strip()
                    if mid_c and mid_c not in raw_models:
                        raw_models.append(mid_c)
            except Exception:
                pass
            if not raw_models and pid in ("opencode", "opencode_zen"):
                raw_models = list(pinfo.default_models or [])
            if pid == cfg_active_provider and cfg_active_model and cfg_active_model not in raw_models:
                raw_models.insert(0, cfg_active_model)
        extra = custom_models.get(pid) or []
        if isinstance(extra, list):
            for m in extra:
                if m and m not in raw_models:
                    raw_models.append(m)

        models_meta: List[Dict[str, Any]] = []
        for mid in raw_models:
            if mid.startswith("("):
                models_meta.append(
                    {
                        "id": mid,
                        "name": mid,
                        "raw_name": mid,
                        "thinking": False,
                        "vision": False,
                        "levels": [],
                        "default_level": "off",
                        "param_style": "none",
                        "max_budget": 0,
                        "context_limit": 0,
                        "source": "placeholder",
                        "is_placeholder": True,
                    }
                )
                continue
            try:
                m_path = gguf_by_name.get(mid, "")
                cap = get_model_capability(
                    mid,
                    pid,
                    api_key=key_val,
                    model_path=m_path,
                    timeout=0.35,
                )
                has_thinking = bool(cap.thinking)
                detected_levels = cycle_order(cap.levels) if has_thinking else []
                models_meta.append(
                    {
                        "id": mid,
                        "name": clean_model_name(mid),
                        "raw_name": mid,
                        "thinking": has_thinking,
                        "vision": bool(cap.vision),
                        "levels": detected_levels,
                        "default_level": cap.default_level or ("medium" if has_thinking else "off"),
                        "param_style": cap.param_style,
                        "max_budget": int(cap.max_budget or 0),
                        "context_limit": int(cap.context_limit or 0),
                        "source": cap.source,
                        "is_placeholder": False,
                    }
                )
            except Exception:
                models_meta.append(
                    {
                        "id": mid,
                        "name": clean_model_name(mid),
                        "raw_name": mid,
                        "thinking": False,
                        "vision": False,
                        "levels": [],
                        "default_level": "off",
                        "param_style": "none",
                        "max_budget": 0,
                        "context_limit": 0,
                        "source": "fallback",
                        "is_placeholder": False,
                    }
                )

        providers_list.append(
            {
                "id": pid,
                "name": pinfo.name,
                "provider_type": pinfo.provider_type,
                "base_url": pinfo.base_url,
                "key_url": pinfo.key_url,
                "has_key": bool(key_val.strip()),
                "masked_key": _mask_key(key_val),
                "models": models_meta,
            }
        )

    active_provider = str(cfg.get("default_provider") or "openrouter")
    active_model = str(cfg.get("default_model") or "")
    if not active_model:
        for p in providers_list:
            if p["id"] == active_provider and p["models"]:
                active_model = p["models"][0]["id"]
                break
    if not active_model:
        active_model = "deepseek/deepseek-r1:free"

    payload = {
        "active_provider": active_provider,
        "active_model": active_model,
        "mode": _normalize_mode((cfg.get("agent") or {}).get("mode")),
        "reasoning_level": normalize_level((cfg.get("generation") or {}).get("reasoning_level") or "medium") or "medium",
        "providers": providers_list,
    }
    _PROVIDERS_CACHE["ts"] = time.monotonic()
    _PROVIDERS_CACHE["sig"] = sig
    _PROVIDERS_CACHE["payload"] = payload
    return payload


def _safe_resolve(workdir: Path, rel_path: str) -> Path:
    clean = normalize_separators(rel_path).lstrip("/\\")
    target = (workdir / clean).resolve()
    root_res = workdir.resolve()
    if not is_within(str(root_res), str(target)):
        raise HTTPException(status_code=403, detail="Path outside workspace root")
    return target


def _compute_hunks(old_text: str, new_text: str, rel_path: str) -> Dict[str, Any]:
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    sm = difflib.SequenceMatcher(None, old_lines, new_lines)
    hunks: List[Dict[str, Any]] = []
    added_total = 0
    removed_total = 0

    for idx, (tag, i1, i2, j1, j2) in enumerate(sm.get_opcodes()):
        if tag == "equal":
            continue
        ctx_before_start = max(0, i1 - 2)
        ctx_after_end = min(len(old_lines), i2 + 2)
        rows: List[Dict[str, Any]] = []
        for k in range(ctx_before_start, i1):
            rows.append(
                {
                    "type": "context",
                    "old_line": k + 1,
                    "new_line": j1 - (i1 - k) + 1,
                    "old_text": old_lines[k],
                    "new_text": old_lines[k],
                }
            )
        removed_chunk = old_lines[i1:i2]
        added_chunk = new_lines[j1:j2]
        removed_total += len(removed_chunk)
        added_total += len(added_chunk)
        max_len = max(len(removed_chunk), len(added_chunk))
        for k in range(max_len):
            o_line = (i1 + k + 1) if k < len(removed_chunk) else None
            n_line = (j1 + k + 1) if k < len(added_chunk) else None
            o_txt = removed_chunk[k] if k < len(removed_chunk) else None
            n_txt = added_chunk[k] if k < len(added_chunk) else None
            row_type = "modify" if (o_txt is not None and n_txt is not None) else ("remove" if o_txt is not None else "add")
            rows.append(
                {
                    "type": row_type,
                    "old_line": o_line,
                    "new_line": n_line,
                    "old_text": o_txt,
                    "new_text": n_txt,
                }
            )
        for k in range(i2, ctx_after_end):
            rows.append(
                {
                    "type": "context",
                    "old_line": k + 1,
                    "new_line": j2 + (k - i2) + 1,
                    "old_text": old_lines[k],
                    "new_text": old_lines[k],
                }
            )
        hunks.append(
            {
                "id": f"hunk_{idx}",
                "tag": tag,
                "old_start": i1 + 1,
                "old_count": i2 - i1,
                "new_start": j1 + 1,
                "new_count": j2 - j1,
                "new_lines": added_chunk,
                "rows": rows,
            }
        )

    unified = "".join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            lineterm="\n",
        )
    )
    return {
        "path": rel_path,
        "added": added_total,
        "removed": removed_total,
        "hunks": hunks,
        "unified": unified,
    }


_INTERNAL_TREE_SKIP_NAMES = {
    ".git", ".cmdai_code_project", ".cmdaicode", ".cmdai", "__pycache__", "node_modules", ".venv", "venv",
    "target", ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build", "models",
    "cache", "logs", "cmdai_code.egg-info",
}


def _is_internal_tree_path(rel_path: str) -> bool:
    norm = (rel_path or "").replace("\\", "/").strip("/")
    if not norm:
        return False
    parts = norm.split("/")
    if any(
        p in _INTERNAL_TREE_SKIP_NAMES
        or p.startswith("node_modules")
        or p.endswith(".egg-info")
        or p.endswith(".npm-backup")
        for p in parts
    ):
        return True
    if norm == "app" or norm.startswith("app/sessions") or norm == "desktop/target" or norm.startswith("desktop/target/"):
        return True
    return False


def _filter_tree_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    entries = [e for e in (data.get("entries") or []) if not _is_internal_tree_path(e.get("path", ""))]
    return {
        **data,
        "count": len(entries),
        "entries": entries,
    }


def _python_tree_fallback(workdir: Path, limit: int = 1200) -> Dict[str, Any]:
    entries: List[Dict[str, Any]] = []

    def _walk(cur: Path, depth: int) -> None:
        if len(entries) >= limit or depth > 6:
            return
        try:
            items = sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for p in items:
            if len(entries) >= limit:
                break
            if p.is_dir():
                if (
                    p.name in _INTERNAL_TREE_SKIP_NAMES
                    or p.name.startswith("node_modules")
                    or p.name.endswith(".egg-info")
                    or p.name.endswith(".npm-backup")
                ):
                    continue
                rel = str(p.relative_to(workdir)).replace("\\", "/")
                if _is_internal_tree_path(rel):
                    continue
                entries.append({"path": rel, "name": p.name, "kind": "dir", "size": 0, "lang": "dir", "depth": depth})
                _walk(p, depth + 1)
            elif p.is_file():
                rel = str(p.relative_to(workdir)).replace("\\", "/")
                if _is_internal_tree_path(rel):
                    continue
                ext = p.suffix.lower()
                lang = {
                    ".py": "python", ".rs": "rust", ".js": "javascript", ".ts": "typescript",
                    ".json": "json", ".md": "markdown", ".html": "html", ".css": "css",
                    ".toml": "toml", ".sh": "shell", ".bat": "script",
                }.get(ext, "text")
                entries.append(
                    {
                        "path": rel,
                        "name": p.name,
                        "kind": "file",
                        "size": p.stat().st_size,
                        "lang": lang,
                        "depth": depth,
                    }
                )

    _walk(workdir, 0)
    return {"workdir": str(workdir).replace("\\", "/"), "count": len(entries), "entries": entries}


class ModelSettingsReq(BaseModel):
    provider: str
    model: str
    mode: Optional[str] = None
    reasoning_level: Optional[str] = None
    api_key: Optional[str] = None


class SaveFileReq(BaseModel):
    path: str
    content: str


class FormatFileReq(BaseModel):
    path: str
    content: str


class DiffPreviewReq(BaseModel):
    path: str
    old_content: str
    new_content: str


class ApplyHunkReq(BaseModel):
    path: str
    old_start: int
    old_count: int
    new_lines: List[str]


class TerminalRunReq(BaseModel):
    command: str
    cwd: Optional[str] = None


class AgentStreamReq(BaseModel):
    prompt: str
    session_id: Optional[str] = None
    workdir: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    mode: str = "auto"
    thinking_level: str = "medium"
    pinned_files: List[str] = Field(default_factory=list)
    images: List[Any] = Field(default_factory=list)
    use_live: bool = True


class SyncRunReq(BaseModel):
    dry_run: bool = False


class GitCheckoutReq(BaseModel):
    branch: str


class WorkspaceSwitchReq(BaseModel):
    workdir: str
    create_if_missing: bool = False


class CustomProviderReq(BaseModel):
    name: str
    base_url: str
    api_key: str = ""
    models: str = ""
    provider_id: str = ""


class CheckpointCreateReq(BaseModel):
    prompt: str = "Manual Desktop Snapshot"


class CheckpointRestoreReq(BaseModel):
    checkpoint_id: str


class AgentChangeRevertReq(BaseModel):
    path: str = ""
    turn_id: str = ""
    paths: Optional[List[str]] = None


class AgentChangesApplyReq(BaseModel):
    paths: Optional[List[str]] = None
    turn_id: str = ""
    checkpoint_id: str


class McpAddReq(BaseModel):
    name: str
    command: str
    args: str = ""


class CliTransferReq(BaseModel):
    cli_root: str = ""
    paths: Optional[List[str]] = None


class WorkspaceRemoveReq(BaseModel):
    path: str


class RulesSaveReq(BaseModel):
    content: str = ""
    path: Optional[str] = None


DEFAULT_VISIBLE_MODELS = [
    "localllmapi:gemma-4-12B-it-Q4_K_M.gguf",
    "openrouter:deepseek/deepseek-r1:free",
    "openrouter:anthropic/claude-3.7-sonnet",
    "openrouter:google/gemini-2.5-pro-preview",
    "openai:gpt-4o",
    "openai:o3-mini",
    "deepseek:deepseek-reasoner",
]


class GeneralSettingsReq(BaseModel):
    mode: Optional[str] = None
    reasoning_level: Optional[str] = None
    temperature: Optional[float] = None
    top_p: Optional[float] = None
    repetition_penalty: Optional[float] = None
    max_tokens: Optional[int] = None
    max_steps: Optional[int] = None
    agent_enabled: Optional[bool] = None
    subagent_provider: Optional[str] = None
    subagent_model: Optional[str] = None
    auto_repo_map: Optional[bool] = None
    auto_approve_readonly: Optional[bool] = None
    browser_enabled: Optional[bool] = None
    perm_read: Optional[str] = None
    perm_write: Optional[str] = None
    perm_edit: Optional[str] = None
    perm_command: Optional[str] = None
    font_size: Optional[int] = None
    tab_size: Optional[int] = None
    format_on_save: Optional[bool] = None
    shell: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    confirm_exit: Optional[bool] = None
    auto_copy_selection: Optional[bool] = None
    enable_thinking_animation: Optional[bool] = None
    hide_context_on_type: Optional[bool] = None
    enable_teams: Optional[bool] = None
    enable_worktree: Optional[bool] = None
    auto_compact_threshold: Optional[int] = None
    trim_history: Optional[bool] = None
    check_on_start: Optional[bool] = None
    auto_update: Optional[bool] = None
    interval_hours: Optional[int] = None
    cli_repo_path: Optional[str] = None
    server_enabled: Optional[bool] = None
    server_host: Optional[str] = None
    server_port: Optional[int] = None
    active_loader: Optional[str] = None
    visible_models: Optional[List[str]] = None
    theme: Optional[str] = None


def _extract_general_settings(settings_mgr: SettingsManager, resolved_root: Path) -> Dict[str, Any]:
    cfg = settings_mgr.config or {}
    agent_cfg = cfg.get("agent") or {}
    gen_cfg = cfg.get("generation") or {}
    perm_cfg = cfg.get("permissions") or {}
    ed_cfg = cfg.get("editor") or {}
    term_cfg = cfg.get("terminal") or {}
    set_cfg = cfg.get("settings") or {}
    srv_cfg = cfg.get("server") or {}
    upd_cfg = cfg.get("updates") or {}
    plat = _python_fallback_platform(resolved_root)
    theme_raw = str(set_cfg.get("theme") or "light").strip().lower()
    if theme_raw not in ("light", "dark"):
        theme_raw = "light"
    vis_raw = set_cfg.get("visible_models")
    if isinstance(vis_raw, list):
        vis_models = [str(v).strip() for v in vis_raw if str(v).strip()]
    else:
        vis_models = list(DEFAULT_VISIBLE_MODELS)
    cmd_perm_raw = perm_cfg.get("command")
    cmd_perm = cmd_perm_raw.get("*", "ask") if isinstance(cmd_perm_raw, dict) else str(cmd_perm_raw or "ask")
    default_cli_path = str(set_cfg.get("cli_repo_path") or (resolved_root.parent / "CMDAI CODE")).replace("\\", "/")
    return {
        "mode": _normalize_mode(agent_cfg.get("mode")),
        "reasoning_level": str(gen_cfg.get("reasoning_level") or "medium"),
        "temperature": float(gen_cfg.get("temperature") if gen_cfg.get("temperature") is not None else 0.2),
        "top_p": float(gen_cfg.get("top_p") if gen_cfg.get("top_p") is not None else 0.95),
        "repetition_penalty": float(gen_cfg.get("repetition_penalty") if gen_cfg.get("repetition_penalty") is not None else 1.1),
        "max_tokens": int(gen_cfg.get("max_tokens") or 0),
        "max_steps": int(agent_cfg.get("max_steps") or agent_cfg.get("max_iterations") or 25),
        "agent_enabled": bool(agent_cfg.get("enabled", True)),
        "subagent_provider": str(cfg.get("subagent_provider") or ""),
        "subagent_model": str(cfg.get("subagent_model") or ""),
        "auto_repo_map": bool(agent_cfg.get("auto_repo_map", True)),
        "auto_approve_readonly": bool(agent_cfg.get("auto_approve_readonly", True)),
        "browser_enabled": bool((cfg.get("browser") or {}).get("enabled", False)),
        "perm_read": str(perm_cfg.get("read") or "allow"),
        "perm_write": str(perm_cfg.get("write") or "ask"),
        "perm_edit": str(perm_cfg.get("edit") or "ask"),
        "perm_command": str(cmd_perm or "ask"),
        "font_size": int(ed_cfg.get("font_size") or 13),
        "tab_size": int(ed_cfg.get("tab_size") or 4),
        "format_on_save": bool(ed_cfg.get("format_on_save", True)),
        "shell": str(term_cfg.get("shell") or plat.get("shell") or "powershell"),
        "confirm_exit": bool(set_cfg.get("confirm_exit", False)),
        "auto_copy_selection": bool(set_cfg.get("auto_copy_selection", True)),
        "enable_thinking_animation": bool(set_cfg.get("enable_thinking_animation", True)),
        "hide_context_on_type": bool(set_cfg.get("hide_context_on_type", True)),
        "enable_teams": bool(set_cfg.get("enable_teams", True)),
        "enable_worktree": bool(set_cfg.get("enable_worktree", False)),
        "auto_compact_threshold": int((cfg.get("session") or {}).get("auto_compact_threshold") or 97),
        "trim_history": bool((cfg.get("session") or {}).get("trim_history", True)),
        # Updates are checked on every start; only auto_update is configurable.
        "auto_update": bool(upd_cfg.get("auto_update", False)),
        "cli_repo_path": default_cli_path,
        "server_enabled": bool(srv_cfg.get("enabled", True)),
        "server_host": str(srv_cfg.get("host") or "127.0.0.1"),
        "server_port": int(srv_cfg.get("port") or 8080),
        "active_loader": str(cfg.get("active_loader") or "cpu").lower(),
        "theme": theme_raw,
        "visible_models": vis_models,
    }


def _load_merged_settings(workdir: Path, resolved_root: Path) -> SettingsManager:
    """Load global Desktop config while inheriting custom providers from CLI/project configs."""
    mgr = SettingsManager(str(resolved_root))
    mgr.migrate_api_keys()
    cfg = mgr.config
    res_norm = resolved_root.resolve()
    candidates = [workdir, resolved_root.parent / "CMDAI CODE"]
    for src_root in candidates:
        try:
            if not src_root or src_root.resolve() == res_norm:
                continue
            cfg_file = src_root / "config.json"
            if not cfg_file.is_file():
                continue
            other = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
            if not isinstance(other, dict):
                continue
            for section in ("custom_models", "custom_providers", "provider_urls"):
                other_sec = other.get(section)
                if not isinstance(other_sec, dict):
                    continue
                dst_sec = cfg.setdefault(section, {})
                for k, v in other_sec.items():
                    if k not in dst_sec or not dst_sec[k]:
                        dst_sec[k] = v
            if not cfg.get("default_model") and other.get("default_model"):
                cfg["default_model"] = other["default_model"]
            if not cfg.get("default_provider") and other.get("default_provider"):
                cfg["default_provider"] = other["default_provider"]
        except Exception:
            continue
    return mgr


def create_app(
    app_root: Optional[Path] = None,
    workdir: Optional[Path] = None,
    *,
    auth_token: str,
) -> FastAPI:
    """Build the backend. Every request must carry `auth_token`."""
    if not auth_token:
        raise ValueError("The web UI backend needs an access token.")
    resolved_root = (app_root or _APP_ROOT).resolve()
    resolved_workdir = (workdir or resolved_root).resolve()

    app = FastAPI(title="CMDAI CODE Desktop Bridge", version="1.0.0")

    @app.middleware("http")
    async def _no_cache_ui(request, call_next):
        response = await call_next(request)
        p = request.url.path
        if p == "/" or p.endswith((".js", ".css", ".html")):
            response.headers["Cache-Control"] = "no-store, must-revalidate"
        return response

    # Added last, so it runs before everything else. This backend edits files
    # and runs commands, so no path is exempt, the static files included.
    @app.middleware("http")
    async def _require_token(request, call_next):
        reason = foreign_request_reason(request.headers)
        if reason:
            return JSONResponse({"error": reason}, status_code=403)
        if not tokens_match(token_from_headers(request.headers), auth_token):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return await call_next(request)

    state: Dict[str, Any] = {
        "app_root": resolved_root,
        "workdir": resolved_workdir,
        "known_workspaces": [resolved_workdir, resolved_root, resolved_root.parent / "CMDAI CODE"],
        "subagents": [],
        "pending_approvals": {},
        # Per-turn file changes awaiting user approval (Web UI review panel).
        "turn_changes": [],
        "turn_changes_turn_id": "",
        "turn_change_preimages": {},
        "share_procs": [],
        "hf_download": {"running": False, "repo_id": "", "filename": "", "pct": 0.0, "status": "idle", "error": "", "path": ""},
    }

    def _norm_ws_path(p_val: Any) -> str:
        s = str(p_val or "").strip()
        if not s:
            return ""
        s_slash = s.replace("\\", "/")
        if s_slash.startswith("//?/UNC/"):
            s_slash = "//" + s_slash[8:]
        elif s_slash.startswith("//?/"):
            s_slash = s_slash[4:]
        if len(s_slash) > 3:
            s_slash = s_slash.rstrip("/")
        return s_slash

    def _is_temp_ws_path(norm_path: str) -> bool:
        low = norm_path.lower()
        name_low = Path(norm_path).name.lower()
        return (
            "/appdata/local/temp/" in low
            or "/pytest-of-" in low
            or "/tmp/" in low
            or name_low.startswith("pytest-")
            or (name_low.startswith("tmp") and "/temp/" in low)
        )

    # Projects the user added or took off the list in the web UI, kept between restarts.
    # In its own folder: every JSON file directly in ~/.cmdai is read as a conversation.
    projects_file = Path.home() / ".cmdai" / "web" / "projects.json"

    def _load_project_list() -> Dict[str, List[str]]:
        try:
            data = json.loads(projects_file.read_text(encoding="utf-8"))
            return {k: [str(p) for p in data.get(k) or []] for k in ("added", "hidden")}
        except (OSError, ValueError, AttributeError, TypeError):
            return {"added": [], "hidden": []}

    def _mark_project(path: Path, key: str) -> None:
        """Move a project to the "added" or "hidden" list."""
        norm = _norm_ws_path(path)
        if _is_temp_ws_path(norm) or path.name == "withoutprojectweb" or "/worktrees/" in norm:
            return
        data = _load_project_list()
        updated = {k: [p for p in v if p.lower() != norm.lower()] for k, v in data.items()}
        updated[key].append(norm)
        if updated == data:
            return
        projects_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = projects_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(updated, indent=2), encoding="utf-8")
        tmp.replace(projects_file)

    def _known_project(path: Optional[str]) -> Path:
        """The active project, or another one from the project list."""
        wd: Path = state["workdir"]
        if not path:
            return wd
        target = Path(path).expanduser().resolve()
        raw_sessions = SessionManager(project_dir=str(wd)).list_sessions(str(wd))
        known = {w["path"].lower() for w in _discover_workspaces(wd, raw_sessions)}
        if _norm_ws_path(target).lower() not in known:
            raise HTTPException(status_code=404, detail="Unknown project")
        return target

    def _format_sessions_summary(raw_sessions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for s in raw_sessions:
            title = str(s.get("title") or "Untitled Session")
            if title == "Inspect repomap.py":
                continue
            dir_raw = _norm_ws_path(s.get("directory"))
            if dir_raw and _is_temp_ws_path(dir_raw):
                continue
            dir_name = str(s.get("dir_name") or (Path(dir_raw).name if dir_raw else ""))
            out.append(
                {
                    "id": s.get("id", ""),
                    "title": title,
                    "updated_at": s.get("relative_time") or format_relative_time(s.get("updated_ts") or s.get("updated_at")),
                    "model_id": s.get("model_id", ""),
                    "provider_id": s.get("provider_id", ""),
                    "mode": _normalize_mode(s.get("mode")),
                    "msg_count": int(s.get("message_count", s.get("msg_count", 0))),
                    "dir_name": dir_name,
                    "directory": dir_raw,
                }
            )
        return out

    def _discover_workspaces(wd: Path, raw_sessions: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        saved = _load_project_list()
        hidden = {p.lower() for p in saved["hidden"]}
        candidates_raw: List[Path] = list(state.get("known_workspaces") or [])
        candidates_raw.extend(Path(p) for p in saved["added"])
        candidates_raw.extend([wd, resolved_root, resolved_root.parent / "CMDAI CODE"])
        if raw_sessions:
            for s in raw_sessions:
                if str(s.get("title") or "") == "Inspect repomap.py":
                    continue
                d = _norm_ws_path(s.get("directory"))
                if d and not _is_temp_ws_path(d):
                    candidates_raw.append(Path(d))
        try:
            for child in sorted(resolved_root.parent.iterdir(), key=lambda x: x.name.lower()):
                if child.is_dir() and (
                    (child / ".git").exists()
                    or (child / "pyproject.toml").exists()
                    or (child / "package.json").exists()
                    or (child / "Cargo.toml").exists()
                ):
                    candidates_raw.append(child)
        except Exception:
            pass
        out: List[Dict[str, Any]] = []
        seen = set()
        wd_norm = _norm_ws_path(wd.resolve())
        for p in candidates_raw:
            try:
                p_clean = Path(_norm_ws_path(p) or str(p))
                rp = p_clean.resolve()
                rp_norm = _norm_ws_path(rp)
                if not rp_norm or _is_temp_ws_path(rp_norm):
                    continue
                key = rp_norm.lower()
                if key in hidden and key != wd_norm.lower():
                    continue
                if rp.is_dir() and key not in seen:
                    seen.add(key)
                    out.append(
                        {
                            "name": rp.name or rp_norm,
                            "path": rp_norm,
                            "active": key == wd_norm.lower(),
                        }
                    )
            except Exception:
                pass
        return out

    @app.get("/api/health")
    def health() -> Dict[str, Any]:
        return {
            "ok": True,
            "app": "CMDAI CODE Desktop",
            "rust_binary": _rust_binary_path(resolved_root) is not None,
            "workdir": str(state["workdir"]),
        }

    @app.get("/assets/banner.png")
    def get_banner():
        banner = resolved_root / "assets" / "banner.png"
        if not banner.is_file():
            raise HTTPException(status_code=404, detail="banner.png not found")
        return FileResponse(str(banner), media_type="image/png")

    @app.get("/api/bootstrap")
    def bootstrap() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        settings_mgr = _load_merged_settings(wd, resolved_root)
        plat = _run_rust_cli(resolved_root, ["--platform-info"]) or _python_fallback_platform(resolved_root)
        plat["rust_active"] = _rust_binary_path(resolved_root) is not None
        git_info = _git_status_summary(wd, resolved_root)
        providers_payload = _build_providers_payload(settings_mgr)

        sm = SessionManager(project_dir=str(wd))
        raw_sessions = sm.list_sessions(str(wd))[:60]
        sessions = _format_sessions_summary(raw_sessions)
        workspaces = _discover_workspaces(wd, raw_sessions)

        mcp_client = MCPClient()
        mcp_servers_raw = mcp_client.load_config(str(resolved_root)) or {}
        mcp_servers = [
            {
                "name": name,
                "type": entry.get("type") or ("http" if entry.get("url") else "stdio"),
                "target": entry.get("url") or f"{entry.get('command', '')} {' '.join(entry.get('args', []))}".strip(),
                "enabled": bool(entry.get("enabled", True)),
            }
            for name, entry in mcp_servers_raw.items()
        ]

        cp_mgr = CheckpointManager(str(wd))
        checkpoints = [
            {
                "id": c.id,
                "prompt": c.prompt,
                "timestamp": format_relative_time(c.timestamp),
                "files_changed": c.files_changed,
                "stats": c.stats,
                "is_active": c.is_active,
            }
            for c in cp_mgr.list_checkpoints()[:20]
        ]

        return {
            "app_name": "CMDAI CODE",
            "subtitle": "Rust + Python Desktop Studio",
            "workdir": str(wd).replace("\\", "/"),
            "platform": plat,
            "git": git_info,
            "models_state": providers_payload,
            "sessions": sessions,
            "workspaces": workspaces,
            "hidden_workspaces": _load_project_list()["hidden"],
            "mcp_servers": mcp_servers,
            "checkpoints": checkpoints,
            "subagents": state["subagents"],
            "sync_summary": {},
            "general_settings": _extract_general_settings(settings_mgr, resolved_root),
            "formatter_available": formatter_available(),
        }

    @app.get("/api/capabilities")
    def get_capabilities_endpoint(model: str = Query(...), provider: str = Query("")) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        api_key = mgr.get_api_key(provider)
        cap = get_model_capability(model, provider, api_key=api_key, timeout=0.6)
        has_t = bool(cap.thinking)
        return {
            "model": model,
            "provider": provider,
            "name": clean_model_name(model),
            "thinking": has_t,
            "vision": bool(cap.vision),
            "levels": cycle_order(cap.levels) if has_t else [],
            "default_level": cap.default_level or ("medium" if has_t else "off"),
            "param_style": cap.param_style,
            "max_budget": int(cap.max_budget or 0),
            "context_limit": int(cap.context_limit or 0),
            "source": cap.source,
        }

    @app.get("/api/providers/{provider_id}/models")
    def fetch_provider_models_live(provider_id: str) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        cfg = mgr.config or {}
        api_key = mgr.get_api_key(provider_id)
        custom_models = (cfg.get("custom_models") or {}).get(provider_id) or []
        from cmdai.core.providers import fetch_remote_models

        fetched = fetch_remote_models(provider_id, api_key) or []
        seen = set()
        models_meta: List[Dict[str, Any]] = []
        raw_ids: List[str] = []
        for item in fetched:
            mid = str(item.get("id") or "").strip() if isinstance(item, dict) else str(item).strip()
            if mid and mid not in seen:
                seen.add(mid)
                raw_ids.append(mid)
        for cm in custom_models:
            if cm and cm not in seen:
                seen.add(cm)
                raw_ids.append(cm)

        if provider_id == "openrouter":
            # One download up front; the per-model lookups below then read it from memory.
            from cmdai.core.capabilities import openrouter_catalog

            try:
                openrouter_catalog(api_key, timeout=8.0)
            except Exception:
                pass  # Offline: names alone decide, as before.

        for mid in raw_ids[:1000]:
            try:
                cap = get_model_capability(mid, provider_id, api_key=api_key, timeout=0.35)
                has_t = bool(cap.thinking)
                models_meta.append(
                    {
                        "id": mid,
                        "name": clean_model_name(mid),
                        "raw_name": mid,
                        "thinking": has_t,
                        "vision": bool(cap.vision),
                        "levels": cycle_order(cap.levels) if has_t else [],
                        "default_level": cap.default_level or ("medium" if has_t else "off"),
                        "param_style": cap.param_style,
                        "max_budget": int(cap.max_budget or 0),
                        "context_limit": int(cap.context_limit or 0),
                        "source": cap.source,
                        "is_placeholder": False,
                    }
                )
            except Exception:
                models_meta.append(
                    {
                        "id": mid,
                        "name": clean_model_name(mid),
                        "raw_name": mid,
                        "thinking": False,
                        "vision": False,
                        "levels": [],
                        "default_level": "off",
                        "param_style": "none",
                        "max_budget": 0,
                        "context_limit": 0,
                        "source": "remote",
                        "is_placeholder": False,
                    }
                )
        return {"ok": True, "provider": provider_id, "models": models_meta}

    @app.get("/api/agent/changes")
    def agent_changes_endpoint() -> Dict[str, Any]:
        """File changes produced by the agent in the current turn, pending review."""
        return {
            "ok": True,
            "turn_id": state["turn_changes_turn_id"],
            "changes": [
                {
                    "path": c.get("path", ""),
                    "action": c.get("action", "modified"),
                    "added": int(c.get("added") or 0),
                    "removed": int(c.get("removed") or 0),
                }
                for c in state["turn_changes"]
            ],
        }

    @app.post("/api/agent/changes/apply")
    def agent_changes_apply(req: AgentChangesApplyReq) -> Dict[str, Any]:
        """Accept the reviewed changes: clear them from the pending list."""
        wanted = [str(p or "").replace("\\", "/") for p in (req.paths or []) if str(p or "").strip()]
        if wanted:
            keep = [c for c in state["turn_changes"] if str(c.get("path") or "") not in wanted]
        else:
            keep = []
            wanted = [str(c.get("path") or "") for c in state["turn_changes"]]
        state["turn_changes"] = keep
        for p in wanted:
            state["turn_change_preimages"].pop(p, None)
        return {"ok": True, "approved": wanted, "remaining": len(state["turn_changes"])}

    @app.post("/api/agent/changes/revert")
    def agent_changes_revert(req: AgentChangeRevertReq) -> Dict[str, Any]:
        """Undo reviewed changes: delete created files, restore pre-images."""
        wd: Path = state["workdir"]
        wanted = list(req.paths or [])
        single = str(req.path or "").strip().replace("\\", "/")
        if single:
            wanted.append(single)
        if not wanted:
            wanted = [str(c.get("path") or "") for c in state["turn_changes"]]
        reverted: List[str] = []
        failed: List[str] = []
        for raw_rel in wanted:
            rel = str(raw_rel or "").strip().replace("\\", "/").lstrip("./")
            if not rel:
                continue
            abs_p = (wd / rel)
            try:
                pre = state["turn_change_preimages"].get(rel)
                if pre is None:
                    entry = next((c for c in state["turn_changes"] if c.get("path") == rel), None)
                    if entry is None:
                        failed.append(rel)
                        continue
                    if entry.get("action") == "created":
                        pre = {"existed": False, "content": ""}
                    else:
                        failed.append(rel)
                        continue
                if pre.get("existed"):
                    abs_p.parent.mkdir(parents=True, exist_ok=True)
                    abs_p.write_text(str(pre.get("content") or ""), encoding="utf-8")
                elif abs_p.is_file():
                    abs_p.unlink()
                    cur = abs_p.parent
                    wd_abs = wd.resolve()
                    while True:
                        try:
                            cur_res = cur.resolve()
                        except Exception:
                            break
                        if cur_res == wd_abs or wd_abs not in cur_res.parents:
                            break
                        try:
                            if any(cur_res.iterdir()):
                                break
                            cur_res.rmdir()
                        except Exception:
                            break
                        cur = cur_res.parent
                reverted.append(rel)
            except Exception:
                failed.append(rel)
        state["turn_changes"] = [c for c in state["turn_changes"] if str(c.get("path") or "") not in reverted]
        for p in reverted:
            state["turn_change_preimages"].pop(p, None)
        return {"ok": not failed, "reverted": reverted, "failed": failed, "remaining": len(state["turn_changes"])}

    @app.post("/api/agent/respond")
    def agent_respond_approval(payload: Dict[str, Any]) -> Dict[str, Any]:
        req_id = str(payload.get("id") or "").strip()
        decision = payload.get("decision")
        entry = state["pending_approvals"].get(req_id)
        if not entry:
            return {"ok": False, "detail": "Approval request expired or not found"}
        entry["decision"] = decision
        entry["event"].set()
        return {"ok": True}

    @app.get("/api/sessions")
    def list_sessions_endpoint() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        sm = SessionManager(project_dir=str(wd))
        return {"sessions": _format_sessions_summary(sm.list_sessions(str(wd))[:40])}

    def _normalize_session_images(loaded: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from cmdai.core.images import serialize_images_for_ui

            for ev in loaded.get("transcript") or []:
                if isinstance(ev, dict) and ev.get("kind") == "user" and ev.get("images"):
                    ev["images"] = serialize_images_for_ui(ev.get("images"), max_dim=640)
            for msg in loaded.get("messages") or []:
                if isinstance(msg, dict) and msg.get("role") == "user" and msg.get("images"):
                    msg["images"] = serialize_images_for_ui(msg.get("images"), max_dim=640)
        except Exception:
            pass
        return loaded

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        sm = SessionManager(project_dir=str(wd))
        loaded = sm.load_session(session_id)
        if not loaded:
            raise HTTPException(status_code=404, detail="Session not found")
        if not loaded.get("transcript") and loaded.get("messages"):
            try:
                from cmdai.core.sessions import transcript_from_messages
                loaded["transcript"] = transcript_from_messages(loaded["messages"])
            except Exception:
                loaded["transcript"] = []
        return _normalize_session_images(loaded)

    def _build_bridge_live_payload(wd: Path) -> Dict[str, Any]:
        sm = SessionManager(project_dir=str(wd))
        sessions = sm.list_sessions(str(wd)) or []
        loaded = sm.load_session(str(sessions[0].get("id"))) if sessions else None
        if not isinstance(loaded, dict):
            loaded = {}
        transcript = loaded.get("transcript") or []
        messages = loaded.get("messages") or []
        if not transcript and messages:
            try:
                from cmdai.core.sessions import transcript_from_messages
                transcript = transcript_from_messages(messages)
            except Exception:
                transcript = []
        norm_holder = _normalize_session_images({"transcript": transcript, "messages": messages})
        return {
            "ok": True,
            "spectate": True,
            "session_id": str(loaded.get("id") or (sessions[0].get("id") if sessions else "")),
            "session_title": str(loaded.get("title") or "CMDAI CODE Live Session"),
            "model_id": str(loaded.get("model_id") or loaded.get("model") or ""),
            "mode": str(loaded.get("agent_mode") or "auto"),
            "is_generating": False,
            "transcript": norm_holder.get("transcript") or [],
            "messages": norm_holder.get("messages") or [],
            "streaming_text": "",
        }

    @app.get("/api/live/state")
    def get_live_state() -> Dict[str, Any]:
        return _build_bridge_live_payload(state["workdir"])

    @app.get("/api/live/events")
    async def stream_live_events(request: Request) -> StreamingResponse:
        async def _gen():
            last_raw = ""
            last_ping = time.monotonic()
            while True:
                if await request.is_disconnected():
                    break
                payload = _build_bridge_live_payload(state["workdir"])
                raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                if raw_json != last_raw:
                    last_raw = raw_json
                    yield f"data: {raw_json}\n\n"
                    last_ping = time.monotonic()
                elif time.monotonic() - last_ping >= 15.0:
                    yield ": ping\n\n"
                    last_ping = time.monotonic()
                await asyncio.sleep(0.5)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    @app.delete("/api/sessions/{session_id}")
    def delete_session(session_id: str) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        sm = SessionManager(project_dir=str(wd))
        deleted = sm.delete_session(session_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Session not found")
        return {"ok": True, "deleted": session_id}

    @app.post("/api/sessions/{session_id}/summarize")
    def summarize_session(session_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """Replace the history the model sees with a summary, like /summarize in the CLI.

        The visible transcript stays. When the model fails, nothing is changed.
        """
        from cmdai.agent.runner import refresh_session_repo_map
        from cmdai.core.custom_extensions import run_pre_compact_hooks
        from cmdai.core.providers import stream_chat_completion
        from cmdai.core.resource_limits import (
            build_summarization_payload,
            detect_conversation_language,
            format_compacted_handoff,
            get_dynamic_context_limit,
            is_summarization_error_text,
        )

        wd: Path = state["workdir"]
        sm = SessionManager(project_dir=str(wd))
        loaded = sm.load_session(session_id)
        if not loaded:
            raise HTTPException(status_code=404, detail="Session not found")
        messages = list(loaded.get("messages") or [])
        if len(messages) < 3:
            raise HTTPException(status_code=400, detail="This conversation is still too short to summarize")
        mgr = _load_merged_settings(wd, resolved_root)
        cfg = mgr.config or {}
        provider = str(body.get("provider") or loaded.get("provider_id") or cfg.get("default_provider") or "")
        model = str(body.get("model") or loaded.get("model_id") or cfg.get("default_model") or "")
        if provider in ("local_gguf", "orchestrator"):
            raise HTTPException(status_code=400, detail="Pick a single API model to summarize, or run /summarize in the CLI")
        hook_note = run_pre_compact_hooks(str(wd), message_count=len(messages))
        source = messages + ([{"role": "system", "content": f"[PRE-COMPACT HOOK]\n{hook_note}"}] if hook_note else [])
        todos = list(loaded.get("todo_list") or [])
        try:
            limit = int(get_dynamic_context_limit(model_id=model, provider_id=provider, workdir=str(wd)) or 0)
        except Exception:
            limit = 0
        payload = build_summarization_payload(
            source,
            max_budget_tokens=min(12000, max(2500, (limit or 32768) // 6)),
            todo_list=todos,
            focus=str(body.get("focus") or ""),
        )
        try:
            text, _ = stream_chat_completion(
                provider_id=provider,
                model_id=model,
                messages=payload,
                api_key=mgr.get_api_key(provider),
                generation_params={"temperature": 0.3, "max_tokens": 1024, "reasoning_level": "off"},
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"The model couldn't summarize: {exc}")
        if is_summarization_error_text(text):
            raise HTTPException(status_code=502, detail=f"The model couldn't summarize: {str(text or 'empty answer').strip()[:160]}")
        lang = detect_conversation_language(messages)
        summary = format_compacted_handoff(text, lang=lang, todo_list=todos).strip()
        goal = messages[0].get("content") or ""
        if isinstance(goal, list):
            goal = " ".join(str(p.get("text") or "") for p in goal if isinstance(p, dict))
        intro = "Poprzednie ustalenia i cel projektu:" if lang == "pl" else "Earlier decisions and the project goal:"
        transcript = list(loaded.get("transcript") or [])
        transcript.append({"kind": "tool", "tool": "summarizing", "target": "", "result": {"success": True, "summary": summary, "content": summary}})
        sm.save_session(
            session_id=session_id,
            messages=[{"role": "user", "content": f"{intro}\n{str(goal)[:300]}"}, {"role": "assistant", "content": summary}],
            model_id=str(loaded.get("model_id") or model),
            provider_id=str(loaded.get("provider_id") or provider),
            title=str(loaded.get("title") or "Conversation"),
            agent_mode=str(loaded.get("agent_mode") or "code"),
            transcript=transcript,
        )
        refresh_session_repo_map(session_id)
        return {"ok": True, "summary": summary}

    @app.post("/api/sessions/{session_id}/truncate")
    def truncate_session_turn(session_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        turn_index = int(body.get("turn_index", 0))
        wd: Path = state["workdir"]
        sm = SessionManager(project_dir=str(wd))
        loaded = sm.load_session(session_id)
        if not loaded:
            raise HTTPException(status_code=404, detail="Session not found")

        transcript = list(loaded.get("transcript") or [])
        messages = list(loaded.get("messages") or [])
        restored_prompt = ""

        # Truncate transcript at the turn_index-th user entry
        u_idx = 0
        t_cut = len(transcript)
        for i, ev in enumerate(transcript):
            if isinstance(ev, dict) and ev.get("kind") == "user":
                if u_idx == turn_index:
                    restored_prompt = str(ev.get("prompt") or ev.get("content") or ev.get("text") or "").strip()
                    t_cut = i
                    break
                u_idx += 1
        new_transcript = transcript[:t_cut]

        # Truncate messages at the turn_index-th real user prompt
        m_u_idx = 0
        m_cut = len(messages)
        for i, m in enumerate(messages):
            if isinstance(m, dict) and m.get("role") == "user":
                c = str(m.get("content") or "")
                if c.lstrip().startswith("<tool_result"):
                    continue
                if m_u_idx == turn_index:
                    if not restored_prompt:
                        restored_prompt = c.strip()
                    m_cut = i
                    break
                m_u_idx += 1
        new_messages = messages[:m_cut]

        sm.save_session(
            messages=new_messages,
            session_id=session_id,
            title=str(loaded.get("title") or "Conversation"),
            model_id=str(loaded.get("model_id") or ""),
            provider_id=str(loaded.get("provider_id") or ""),
            agent_mode=str(loaded.get("agent_mode") or "code"),
            transcript=new_transcript,
            bump_timestamp=False,
        )

        rt = state.get("runtimes", {}).get(session_id)
        if rt is not None:
            rt.messages = list(new_messages)
            rt.transcript = list(new_transcript)

        return {"ok": True, "prompt": restored_prompt, "remaining_messages": len(new_messages)}

    @app.get("/api/git/info")
    def git_info() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        return _git_status_summary(wd, resolved_root)

    @app.post("/api/git/checkout")
    def git_checkout(req: GitCheckoutReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        git_target = _resolve_git_root(wd, resolved_root)
        if not git_target:
            raise HTTPException(status_code=400, detail="No Git repository detected in workspace")
        branch = req.branch.strip()
        if not branch:
            raise HTTPException(status_code=400, detail="Branch name is required")
        proc = subprocess.run(
            ["git", "-c", "safe.directory=*", "checkout", branch],
            cwd=str(git_target),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "Failed to checkout branch").strip()
            raise HTTPException(status_code=400, detail=err)
        return {"ok": True, "git": _git_status_summary(wd, resolved_root)}

    @app.post("/api/git/init")
    def git_init() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        if not (wd / ".git").exists():
            proc = subprocess.run(["git", "init"], cwd=str(wd), capture_output=True, text=True, timeout=10)
            if proc.returncode != 0:
                raise HTTPException(status_code=400, detail=(proc.stderr or proc.stdout or "git init failed").strip())
            subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/main"], cwd=str(wd), capture_output=True, text=True, timeout=5)
        return {"ok": True, "git": _git_status_summary(wd, resolved_root)}

    @app.post("/api/git/create_branch")
    def git_create_branch(req: GitCheckoutReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        git_target = _resolve_git_root(wd, resolved_root)
        if not git_target:
            raise HTTPException(status_code=400, detail="No Git repository detected in workspace")
        branch = req.branch.strip()
        if not branch:
            raise HTTPException(status_code=400, detail="Branch name is required")
        proc = subprocess.run(
            ["git", "-c", "safe.directory=*", "checkout", "-b", branch],
            cwd=str(git_target),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "Failed to create branch").strip()
            raise HTTPException(status_code=400, detail=err)
        return {"ok": True, "git": _git_status_summary(wd, resolved_root)}

    @app.get("/api/git/diff")
    def git_diff(file_path: str = Query("")) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        summary = _git_status_summary(wd, resolved_root)
        git_target = _resolve_git_root(wd, resolved_root)
        if not git_target:
            return {"ok": True, **summary, "diff": ""}
        cmd = ["git", "-c", "safe.directory=*", "diff"]
        clean_fp = file_path.strip().replace("\\", "/")
        if clean_fp:
            cmd.extend(["--", clean_fp])
        proc = subprocess.run(
            cmd,
            cwd=str(git_target),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        diff_txt = proc.stdout or ""
        if not diff_txt.strip():
            cached_cmd = ["git", "-c", "safe.directory=*", "diff", "--cached"]
            if clean_fp:
                cached_cmd.extend(["--", clean_fp])
            proc2 = subprocess.run(
                cached_cmd,
                cwd=str(git_target),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            diff_txt = proc2.stdout or ""
        return {"ok": True, **summary, "diff": diff_txt[:120000]}

    @app.post("/api/git/stage")
    def git_stage(payload: Dict[str, Any]) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        git_target = _resolve_git_root(wd, resolved_root)
        if not git_target:
            raise HTTPException(status_code=400, detail="No Git repository in workspace")
        fp = str((payload or {}).get("file_path") or "").strip().replace("\\", "/")
        cmd = ["git", "-c", "safe.directory=*", "add", "--", fp] if fp else ["git", "-c", "safe.directory=*", "add", "-A"]
        proc = subprocess.run(cmd, cwd=str(git_target), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        if proc.returncode != 0:
            raise HTTPException(status_code=400, detail=(proc.stderr or proc.stdout or "git add failed").strip())
        return {"ok": True, **_git_status_summary(wd, resolved_root)}

    @app.post("/api/git/discard")
    def git_discard(payload: Dict[str, Any]) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        git_target = _resolve_git_root(wd, resolved_root)
        if not git_target:
            raise HTTPException(status_code=400, detail="No Git repository in workspace")
        fp = str((payload or {}).get("file_path") or "").strip().replace("\\", "/")
        if not fp:
            raise HTTPException(status_code=400, detail="Specify file_path to discard")
        target_abs = (git_target / fp).resolve()
        if not str(target_abs).startswith(str(git_target.resolve())):
            raise HTTPException(status_code=400, detail="Path outside repository")
        # Check if tracked by git
        chk = subprocess.run(
            ["git", "-c", "safe.directory=*", "ls-files", "--error-unmatch", "--", fp],
            cwd=str(git_target), capture_output=True, text=True, timeout=10,
        )
        if chk.returncode == 0:
            subprocess.run(["git", "-c", "safe.directory=*", "reset", "HEAD", "--", fp], cwd=str(git_target), capture_output=True, timeout=10)
            proc = subprocess.run(
                ["git", "-c", "safe.directory=*", "checkout", "--", fp],
                cwd=str(git_target), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
            )
            if proc.returncode != 0:
                raise HTTPException(status_code=400, detail=(proc.stderr or proc.stdout or "git checkout failed").strip())
        else:
            if target_abs.is_file():
                target_abs.unlink()
        return {"ok": True, **_git_status_summary(wd, resolved_root)}

    @app.post("/api/git/commit")
    def git_commit(payload: Dict[str, Any]) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        git_target = _resolve_git_root(wd, resolved_root)
        if not git_target:
            raise HTTPException(status_code=400, detail="No Git repository in workspace")
        msg = str((payload or {}).get("message") or "").strip()
        if not msg:
            raise HTTPException(status_code=400, detail="Commit message is required")
        stage_all = bool((payload or {}).get("stage_all", True))
        if stage_all:
            subprocess.run(["git", "-c", "safe.directory=*", "add", "-A"], cwd=str(git_target), capture_output=True, timeout=15)
        proc = subprocess.run(
            ["git", "-c", "safe.directory=*", "commit", "-m", msg],
            cwd=str(git_target), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
        if proc.returncode != 0:
            raise HTTPException(status_code=400, detail=(proc.stderr or proc.stdout or "git commit failed").strip())
        return {"ok": True, "output": (proc.stdout or "").strip(), **_git_status_summary(wd, resolved_root)}

    @app.get("/api/workspace/info")
    def workspace_info() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        sm = SessionManager(project_dir=str(wd))
        raw_sessions = sm.list_sessions(str(wd))[:60]
        candidates = _discover_workspaces(wd, raw_sessions)
        return {
            "workdir": str(wd).replace("\\", "/"),
            "name": wd.name or str(wd),
            "workspaces": candidates,
        }

    @app.post("/api/workspace/switch")
    def workspace_switch(req: WorkspaceSwitchReq) -> Dict[str, Any]:
        if str(req.workdir or "").strip() == "__withoutprojectweb__":
            target = (Path(__file__).resolve().parents[3] / "withoutprojectweb").resolve()
            target.mkdir(parents=True, exist_ok=True)
        else:
            target = Path(req.workdir).expanduser().resolve()
        if not target.exists() and req.create_if_missing:
            try:
                target.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Could not create directory {req.workdir}: {exc}")
        if not target.is_dir():
            raise HTTPException(status_code=400, detail=f"Directory not found: {req.workdir}")
        state["workdir"] = target
        _mark_project(target, "added")
        known = list(state.get("known_workspaces") or [])
        if target not in known:
            known.append(target)
            state["known_workspaces"] = known
        return {
            "ok": True,
            "workdir": str(target).replace("\\", "/"),
            "name": target.name or str(target),
            "git": _git_status_summary(target, resolved_root),
            "workspaces": _discover_workspaces(target),
        }

    @app.post("/api/workspace/remove")
    def workspace_remove(req: WorkspaceRemoveReq) -> Dict[str, Any]:
        """Take a project off the list. Its files and conversations stay."""
        target = _known_project(req.path)
        if target == Path(state["workdir"]).resolve():
            raise HTTPException(status_code=400, detail="This project is open. Open another one first.")
        _mark_project(target, "hidden")
        return {"ok": True}

    @app.get("/api/projects")
    def list_projects() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        raw_sessions = SessionManager(project_dir=str(wd)).list_sessions(str(wd))
        stats: Dict[str, Dict[str, Any]] = {}
        for s in raw_sessions:
            entry = stats.setdefault(_norm_ws_path(s.get("directory")).lower(), {"count": 0, "ts": 0.0, "last": ""})
            entry["count"] += 1
            ts = float(s.get("last_written_ts") or s.get("updated_ts") or 0)
            if ts > entry["ts"]:
                entry.update(ts=ts, last=str(s.get("relative_time") or ""))
        projects = [
            {**w, **stats.get(w["path"].lower(), {"count": 0, "ts": 0.0, "last": ""})}
            for w in _discover_workspaces(wd, raw_sessions)
        ]
        projects.sort(key=lambda w: (not w["active"], -w["ts"], w["name"].lower()))
        return {"ok": True, "projects": projects}

    @app.get("/api/fs/dirs")
    def list_folders(path: str = "") -> Dict[str, Any]:
        """Folder names for the project picker. Never lists files."""
        if path == "/" and os.name == "nt":
            drives = [f"{d}:/" for d in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{d}:/")]
            return {"ok": True, "path": "/", "parent": None, "dirs": [{"name": d, "path": d} for d in drives]}
        target = Path(path).expanduser() if path else Path(state["workdir"]).parent
        if not target.is_absolute() or not target.is_dir():
            raise HTTPException(status_code=404, detail="Folder not found")
        target = target.resolve()
        dirs = []
        try:
            with os.scandir(target) as it:
                for e in it:
                    try:
                        if e.is_dir() and not e.name.startswith((".", "$")):
                            dirs.append({"name": e.name, "path": _norm_ws_path(e.path)})
                    except OSError:
                        continue
        except OSError:
            raise HTTPException(status_code=403, detail="This folder can't be opened")
        dirs.sort(key=lambda d: d["name"].lower())
        at_root = target.parent == target
        parent = ("/" if os.name == "nt" else None) if at_root else _norm_ws_path(target.parent)
        return {"ok": True, "path": _norm_ws_path(target), "parent": parent, "dirs": dirs}

    @app.post("/api/fs/ask")
    def ask_for_folder(start: str = Body(default="", embed=True)) -> Dict[str, Any]:
        """The folder window of the File Explorer, on the computer CMDAI CODE runs on."""
        from cmdai.core.folder_window import ask_folder

        folder = ask_folder(start)
        if folder is None:
            raise HTTPException(status_code=400, detail="The File Explorer window can't be opened on this computer")
        return {"folder": _norm_ws_path(folder) if folder else ""}

    @app.post("/api/fs/create")
    def create_folder(path: str = Body(embed=True)) -> Dict[str, Any]:
        target = Path(path).expanduser()
        if not target.is_absolute():
            raise HTTPException(status_code=400, detail="Choose where to create the folder")
        try:
            target.mkdir(exist_ok=True)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"Couldn't create the folder: {exc.strerror}")
        return {"folder": _norm_ws_path(target)}

    @app.get("/api/project/details")
    def project_details(path: Optional[str] = None) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        target = Path(path).expanduser().resolve() if path else wd
        if not target.is_dir():
            target = wd

        customizations: List[Dict[str, str]] = []
        skills: List[Dict[str, str]] = []

        def _first_desc(md_path: Path, default_desc: str) -> str:
            try:
                for line in md_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    s = line.strip().lstrip("#").strip()
                    if s and not s.startswith("---"):
                        return s[:160]
            except Exception:
                pass
            return default_desc

        seen_skill_names: set[str] = set()
        for base_cfg_dir in (".cmdaicode", ".cmdai"):
            skills_dir = target / base_cfg_dir / "skills"
            if skills_dir.is_dir():
                try:
                    for item in sorted(skills_dir.iterdir(), key=lambda p: p.name.lower()):
                        if item.is_dir() and (item / "SKILL.md").is_file() and item.name not in seen_skill_names:
                            seen_skill_names.add(item.name)
                            sm = item / "SKILL.md"
                            skills.append({
                                "name": item.name,
                                "scope": "Workspace",
                                "path": str(sm.relative_to(target)).replace("\\", "/"),
                                "desc": _first_desc(sm, "Workspace skill"),
                            })
                        elif item.is_file() and item.suffix.lower() == ".md" and item.stem not in seen_skill_names:
                            seen_skill_names.add(item.stem)
                            skills.append({
                                "name": item.stem,
                                "scope": "Workspace",
                                "path": str(item.relative_to(target)).replace("\\", "/"),
                                "desc": _first_desc(item, "Workspace skill"),
                            })
                except Exception:
                    pass

        seen_cust_paths: set[str] = set()
        for base_cfg_dir in (".cmdaicode", ".cmdai"):
            for sub_name, label in (("rules", "Rule"), ("commands", "Command")):
                sub_dir = target / base_cfg_dir / sub_name
                if sub_dir.is_dir():
                    try:
                        for f in sorted(sub_dir.glob("*.md"), key=lambda p: p.name.lower()):
                            cust_key = f"{sub_name}/{f.stem}"
                            if cust_key in seen_cust_paths:
                                continue
                            seen_cust_paths.add(cust_key)
                            customizations.append({
                                "name": f.stem,
                                "kind": label,
                                "path": str(f.relative_to(target)).replace("\\", "/"),
                                "desc": _first_desc(f, f"{label} file"),
                            })
                    except Exception:
                        pass

        for root_file in ("AGENTS.md", "CLAUDE.md", ".cursorrules", ".cmdaicode/memory.md", ".cmdai/memory.md"):
            rf = target / root_file
            if rf.is_file():
                customizations.append({
                    "name": rf.name,
                    "kind": "Rules",
                    "path": root_file,
                    "desc": _first_desc(rf, "Project instruction file"),
                })

        key = _norm_ws_path(target).lower()
        raw_sessions = [
            s for s in SessionManager(project_dir=str(wd)).list_sessions(str(wd))
            if _norm_ws_path(s.get("directory")).lower() == key
        ]
        return {
            "ok": True,
            "path": _norm_ws_path(target),
            "name": target.name or str(target),
            "sessions": _format_sessions_summary(raw_sessions[:100]),
            "folders": [{"name": target.name or str(target), "path": _norm_ws_path(target)}],
            "customizations": customizations,
            "skills": skills,
        }

    @app.get("/api/settings/general")
    def get_general_settings() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        return {
            "ok": True,
            "general_settings": _extract_general_settings(mgr, resolved_root),
            "models_state": _build_providers_payload(mgr),
        }

    @app.post("/api/settings/general")
    def save_general_settings(req: GeneralSettingsReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        if req.mode is not None:
            mgr.config.setdefault("agent", {})["mode"] = req.mode
        if req.max_steps is not None:
            steps_val = max(1, min(100, int(req.max_steps)))
            mgr.config.setdefault("agent", {})["max_steps"] = steps_val
            mgr.config.setdefault("agent", {})["max_iterations"] = steps_val
        if req.subagent_provider is not None:
            mgr.config["subagent_provider"] = req.subagent_provider.strip()
        if req.subagent_model is not None:
            mgr.config["subagent_model"] = req.subagent_model.strip()
        if req.agent_enabled is not None:
            mgr.config.setdefault("agent", {})["enabled"] = bool(req.agent_enabled)
        if req.max_tokens is not None:
            mgr.config.setdefault("generation", {})["max_tokens"] = max(0, int(req.max_tokens))
        if req.auto_repo_map is not None:
            mgr.config.setdefault("agent", {})["auto_repo_map"] = bool(req.auto_repo_map)
        if req.auto_approve_readonly is not None:
            mgr.config.setdefault("agent", {})["auto_approve_readonly"] = bool(req.auto_approve_readonly)
        if req.browser_enabled is not None:
            mgr.config.setdefault("browser", {})["enabled"] = bool(req.browser_enabled)
        if req.reasoning_level is not None:
            mgr.config.setdefault("generation", {})["reasoning_level"] = req.reasoning_level
        if req.temperature is not None:
            mgr.config.setdefault("generation", {})["temperature"] = max(0.0, min(2.0, float(req.temperature)))
        if req.top_p is not None:
            mgr.config.setdefault("generation", {})["top_p"] = max(0.1, min(1.0, float(req.top_p)))
        if req.repetition_penalty is not None:
            mgr.config.setdefault("generation", {})["repetition_penalty"] = max(1.0, min(2.0, float(req.repetition_penalty)))
        perms = mgr.config.setdefault("permissions", {})
        if req.perm_read in ("allow", "ask", "deny"):
            perms["read"] = req.perm_read
            perms["search"] = req.perm_read
            perms["glob"] = req.perm_read
        if req.perm_write in ("allow", "ask", "deny"):
            perms["write"] = req.perm_write
        if req.perm_edit in ("allow", "ask", "deny"):
            perms["edit"] = req.perm_edit
        if req.perm_command in ("allow", "ask", "deny"):
            if isinstance(perms.get("command"), dict):
                perms["command"]["*"] = req.perm_command
            else:
                perms["command"] = {"*": req.perm_command}
        if req.font_size is not None:
            mgr.config.setdefault("editor", {})["font_size"] = max(10, min(24, int(req.font_size)))
        if req.tab_size is not None:
            mgr.config.setdefault("editor", {})["tab_size"] = max(2, min(8, int(req.tab_size)))
        if req.format_on_save is not None:
            mgr.config.setdefault("editor", {})["format_on_save"] = bool(req.format_on_save)
        if req.shell is not None and req.shell.strip():
            mgr.config.setdefault("terminal", {})["shell"] = req.shell.strip()
        # Saving a key or URL names the provider it belongs to; that must not
        # also make it the active one.
        editing_credentials = req.api_key is not None or req.base_url is not None
        if req.provider and (req.model or not editing_credentials):
            mgr.config["default_provider"] = req.provider
            mgr.config.setdefault("settings", {})["default_provider"] = req.provider
        if req.model:
            mgr.config["default_model"] = req.model
        if req.api_key is not None and req.provider and req.api_key.strip():
            mgr.set_api_key(req.provider, req.api_key.strip())
        if req.base_url is not None and req.provider:
            mgr.set_provider_base_url(req.provider, req.base_url)
        if req.confirm_exit is not None:
            mgr.config.setdefault("settings", {})["confirm_exit"] = bool(req.confirm_exit)
        if req.auto_copy_selection is not None:
            mgr.config.setdefault("settings", {})["auto_copy_selection"] = bool(req.auto_copy_selection)
        if req.enable_thinking_animation is not None:
            mgr.config.setdefault("settings", {})["enable_thinking_animation"] = bool(req.enable_thinking_animation)
        if req.hide_context_on_type is not None:
            mgr.config.setdefault("settings", {})["hide_context_on_type"] = bool(req.hide_context_on_type)
        if req.enable_teams is not None:
            mgr.config.setdefault("settings", {})["enable_teams"] = bool(req.enable_teams)
        if req.enable_worktree is not None:
            mgr.config.setdefault("settings", {})["enable_worktree"] = bool(req.enable_worktree)
        if req.auto_compact_threshold is not None:
            mgr.config.setdefault("session", {})["auto_compact_threshold"] = max(50, min(99, int(req.auto_compact_threshold)))
        if req.trim_history is not None:
            mgr.config.setdefault("session", {})["trim_history"] = bool(req.trim_history)
        if req.cli_repo_path is not None:
            mgr.config.setdefault("settings", {})["cli_repo_path"] = req.cli_repo_path.strip()
        if req.check_on_start is not None:
            mgr.config.setdefault("updates", {})["check_on_start"] = bool(req.check_on_start)
        if req.auto_update is not None:
            mgr.config.setdefault("updates", {})["auto_update"] = bool(req.auto_update)
        if req.interval_hours is not None:
            mgr.config.setdefault("updates", {})["interval_hours"] = max(1, min(720, int(req.interval_hours)))
        if req.server_enabled is not None:
            mgr.config.setdefault("server", {})["enabled"] = bool(req.server_enabled)
        if req.server_host is not None and req.server_host.strip():
            mgr.config.setdefault("server", {})["host"] = req.server_host.strip()
        if req.server_port is not None:
            mgr.config.setdefault("server", {})["port"] = max(1024, min(65535, int(req.server_port)))
        if req.active_loader is not None and req.active_loader.strip().lower() in ("cpu", "cuda", "vulkan"):
            mgr.config["active_loader"] = req.active_loader.strip().lower()
        if req.theme is not None and req.theme.strip().lower() in ("light", "dark"):
            mgr.config.setdefault("settings", {})["theme"] = req.theme.strip().lower()
        if req.visible_models is not None:
            mgr.config.setdefault("settings", {})["visible_models"] = [
                str(v).strip() for v in req.visible_models if str(v).strip()
            ]
        mgr.save_config()
        _invalidate_providers_cache()
        return {
            "ok": True,
            "general_settings": _extract_general_settings(mgr, resolved_root),
            "models_state": _build_providers_payload(mgr, force_refresh=True),
        }

    @app.post("/api/settings/model")
    def update_model_settings(req: ModelSettingsReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        mgr.config["default_provider"] = req.provider
        mgr.config["default_model"] = req.model
        mgr.config.setdefault("settings", {})["default_provider"] = req.provider
        if req.mode:
            mgr.config.setdefault("agent", {})["mode"] = req.mode
        if req.reasoning_level:
            mgr.config.setdefault("generation", {})["reasoning_level"] = req.reasoning_level
        new_key = (req.api_key or "").strip()
        if new_key:
            mgr.set_api_key(req.provider, new_key)
        mgr.save_config()
        if not new_key:
            # Picking a model changes no list. Asking every provider again took seconds.
            return {"ok": True}
        _invalidate_providers_cache()
        return {"ok": True, "models_state": _build_providers_payload(mgr, force_refresh=True)}

    @app.get("/api/rules")
    def get_rules_studio(path: Optional[str] = None) -> Dict[str, Any]:
        from cmdai.agent.runner import inspect_project_rules

        wd = _known_project(path)
        return {"ok": True, **inspect_project_rules(str(wd))}

    @app.post("/api/rules")
    def save_rules_studio(req: RulesSaveReq) -> Dict[str, Any]:
        from cmdai.agent.runner import inspect_project_rules

        wd = _known_project(req.path)
        target = wd / "AGENTS.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        normalized = str(req.content or "").replace("\r\n", "\n")
        target.write_text(normalized, encoding="utf-8")
        return {
            "ok": True,
            **inspect_project_rules(str(wd)),
        }

    @app.get("/api/editor/tree")
    def editor_tree(limit: int = 1200) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        data = _run_rust_cli(resolved_root, ["--tree", str(wd), "--limit", str(limit)])
        if data is None:
            data = _python_tree_fallback(wd, limit=limit)
        return _filter_tree_payload(data)

    @app.get("/api/image")
    def chat_image(path: str = Query(...)) -> FileResponse:
        """A picture for the chat: from the project or a screenshot the agent took."""
        types = {
            ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
            ".webp": "image/webp", ".bmp": "image/bmp", ".svg": "image/svg+xml",
        }
        wd: Path = state["workdir"]
        target = (wd / path).resolve()  # an absolute path stays as it is
        temp = Path(tempfile.gettempdir())
        roots = (wd, Path.home() / ".cmdai" / "screenshots", temp / "cmdai_browser_shots", temp / "cmdai_screenshots")
        if not any(is_within(str(root.resolve()), str(target)) for root in roots):
            raise HTTPException(status_code=403, detail="Only images from the project can be shown")
        if target.suffix.lower() not in types or not target.is_file():
            raise HTTPException(status_code=404, detail="Image not found")
        return FileResponse(
            str(target),
            media_type=types[target.suffix.lower()],
            headers={
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
                # An SVG opened on its own must not run scripts.
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
            },
        )

    @app.get("/api/editor/file")
    def editor_read_file(path: str = Query(...)) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        target = _safe_resolve(wd, path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"File not found: {path}")
        rel = str(target.relative_to(wd)).replace("\\", "/")
        binary_exts = {
            ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp",
            ".exe", ".dll", ".so", ".dylib", ".gguf", ".bin", ".zip", ".tar", ".gz", ".7z", ".pdf", ".woff", ".woff2",
        }
        if target.suffix.lower() in binary_exts:
            return {
                "path": rel,
                "name": target.name,
                "content": f"[Binary file: {target.name} ({target.stat().st_size:,} bytes) — preview not editable]",
                "is_binary": True,
                "lines": 0,
                "size": target.stat().st_size,
                "diagnostics": [],
                "symbols": [],
                "diff": {"path": rel, "added": 0, "removed": 0, "hunks": [], "unified": ""},
            }
        content = target.read_text(encoding="utf-8", errors="replace")

        diags_raw = linter.check(str(target), content)
        diagnostics = [
            {
                "row": int(d.row) + 1,
                "col": int(d.col) + 1,
                "end_col": int(d.end_col) + 1,
                "severity": d.severity,
                "code": d.code,
                "message": d.message,
                "source": d.source,
            }
            for d in diags_raw
        ]
        symbols = extract_symbols_from_code(str(target), content)

        head_text = content
        has_git_diff = False
        try:
            proc = subprocess.run(
                ["git", "-c", "safe.directory=*", "show", f"HEAD:{rel}"],
                cwd=str(wd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
            )
            if proc.returncode == 0:
                head_text = proc.stdout
                has_git_diff = head_text != content
        except Exception:
            pass

        diff_info = _compute_hunks(head_text, content, rel) if has_git_diff else {
            "path": rel,
            "added": 0,
            "removed": 0,
            "hunks": [],
            "unified": "",
        }

        return {
            "path": rel,
            "name": target.name,
            "content": content,
            "lines": len(content.splitlines()),
            "size": target.stat().st_size,
            "diagnostics": diagnostics,
            "symbols": symbols,
            "diff": diff_info,
        }

    @app.post("/api/editor/save")
    def editor_save_file(req: SaveFileReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        target = _safe_resolve(wd, req.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(req.content, encoding="utf-8")
        diags_raw = linter.check(str(target), req.content)
        symbols = extract_symbols_from_code(str(target), req.content)
        return {
            "ok": True,
            "path": str(target.relative_to(wd)).replace("\\", "/"),
            "diagnostics": [
                {
                    "row": int(d.row) + 1,
                    "col": int(d.col) + 1,
                    "severity": d.severity,
                    "code": d.code,
                    "message": d.message,
                    "source": d.source,
                }
                for d in diags_raw
            ],
            "symbols": symbols,
        }

    @app.post("/api/editor/format")
    def editor_format_file(req: FormatFileReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        target = _safe_resolve(wd, req.path)
        res = format_source(req.content, str(target))
        return {
            "ok": res.ok,
            "changed": res.changed,
            "text": res.text,
            "tool": res.tool,
            "error": res.error,
        }

    @app.post("/api/editor/diff_preview")
    def editor_diff_preview(req: DiffPreviewReq) -> Dict[str, Any]:
        return _compute_hunks(req.old_content, req.new_content, req.path)

    @app.post("/api/editor/apply_hunk")
    def editor_apply_hunk(req: ApplyHunkReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        target = _safe_resolve(wd, req.path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        start_idx = max(0, req.old_start - 1)
        end_idx = min(len(lines), start_idx + max(0, req.old_count))
        updated = lines[:start_idx] + req.new_lines + lines[end_idx:]
        new_text = "\n".join(updated) + ("\n" if updated else "")
        target.write_text(new_text, encoding="utf-8")
        return {"ok": True, "path": req.path, "content": new_text}

    @app.get("/api/editor/search")
    def editor_search(q: str = Query("")) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        res = _run_rust_cli(resolved_root, ["--search", str(wd), q])
        if res is not None:
            return res
        hits: List[Dict[str, Any]] = []
        q_low = q.strip().lower()
        if not q_low:
            return {"query": q, "count": 0, "hits": []}
        for item in _python_tree_fallback(wd, limit=600)["entries"]:
            if item["kind"] != "file" or item["size"] > 600_000:
                continue
            p = wd / item["path"]
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for idx, line in enumerate(text.splitlines(), 1):
                pos = line.lower().find(q_low)
                if pos != -1:
                    hits.append(
                        {
                            "path": item["path"],
                            "line": idx,
                            "column": pos + 1,
                            "preview": line.strip()[:160],
                        }
                    )
                    if len(hits) >= 150:
                        return {"query": q, "count": len(hits), "hits": hits}
        return {"query": q, "count": len(hits), "hits": hits}

    @app.get("/api/editor/problems")
    def editor_problems() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        scan = scan_project(str(wd), limit=200)
        items = []
        for d in scan.diagnostics[:150]:
            try:
                rel = str(Path(d.path).resolve().relative_to(wd.resolve())).replace("\\", "/")
            except Exception:
                rel = d.path.replace("\\", "/")
            items.append(
                {
                    "path": rel,
                    "row": int(d.row) + 1,
                    "col": int(d.col) + 1,
                    "severity": d.severity,
                    "code": d.code,
                    "message": d.message,
                    "source": d.source,
                }
            )
        return {
            "checked": scan.checked,
            "truncated": scan.truncated,
            "note": scan.note,
            "diagnostics": items,
        }

    @app.post("/api/terminal/run")
    def terminal_run(req: TerminalRunReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        cwd = _safe_resolve(wd, req.cwd) if req.cwd else wd
        cmd = (req.command or "").strip()
        if not cmd:
            return {"ok": True, "stdout": "", "stderr": "", "returncode": 0, "duration_ms": 0}
        t0 = time.perf_counter()
        if os.name == "nt":
            shell_exe = shutil.which("pwsh") or shutil.which("powershell") or "cmd"
            argv = [shell_exe, "/C", cmd] if shell_exe.endswith("cmd") else [shell_exe, "-NoProfile", "-Command", cmd]
        else:
            shell_exe = shutil.which("bash") or "sh"
            argv = [shell_exe, "-lc", cmd]
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            dt_ms = int((time.perf_counter() - t0) * 1000)
            return {
                "ok": proc.returncode == 0,
                "shell": Path(shell_exe).name,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "returncode": proc.returncode,
                "duration_ms": dt_ms,
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "shell": Path(shell_exe).name,
                "stdout": "",
                "stderr": "Command timed out after 30s.",
                "returncode": -1,
                "duration_ms": 30000,
            }

    def _preferred_shell() -> str:
        try:
            sm_set = SettingsManager(state["workdir"])
            return str((sm_set.get("terminal") or {}).get("shell") or "").strip()
        except Exception:
            return ""

    @app.get("/api/terminal/state")
    def terminal_pty_state() -> Dict[str, Any]:
        pty_sess = get_pty_terminal()
        return {"ok": True, **pty_sess.get_state()}

    @app.post("/api/terminal/input")
    def terminal_pty_input(payload: Dict[str, Any]) -> Dict[str, Any]:
        pty_sess = get_pty_terminal()
        data = str(payload.get("data", ""))
        if not pty_sess.get_state().get("running"):
            pty_sess.ensure_started(
                workdir=str(state["workdir"]),
                shell=_preferred_shell(),
                cols=int(payload.get("cols") or 100),
                rows=int(payload.get("rows") or 28),
            )
        ok = pty_sess.write(data)
        return {"ok": ok, **pty_sess.get_state()}

    @app.post("/api/terminal/resize")
    def terminal_pty_resize(payload: Dict[str, Any]) -> Dict[str, Any]:
        pty_sess = get_pty_terminal()
        cols = int(payload.get("cols") or 100)
        rows = int(payload.get("rows") or 28)
        ok = pty_sess.resize(cols, rows)
        return {"ok": ok, **pty_sess.get_state()}

    @app.post("/api/terminal/restart")
    def terminal_pty_restart(payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        body = payload or {}
        pty_sess = get_pty_terminal()
        st = pty_sess.restart(
            workdir=str(state["workdir"]),
            shell=str(body.get("shell") or _preferred_shell()),
            cols=int(body.get("cols") or 100),
            rows=int(body.get("rows") or 28),
        )
        return {"ok": True, **st}

    @app.get("/api/terminal/stream")
    async def terminal_pty_stream(
        request: Request,
        cols: int = 100,
        rows: int = 28,
    ) -> StreamingResponse:
        pty_sess = get_pty_terminal()
        pty_sess.ensure_started(
            workdir=str(state["workdir"]),
            shell=_preferred_shell(),
            cols=cols,
            rows=rows,
        )
        sub_q, init_buf, init_state = pty_sess.subscribe()

        async def _gen():
            try:
                init_payload = json.dumps({"state": init_state, "buffer": init_buf})
                yield f"event: init\ndata: {init_payload}\n\n"
                last_ping = time.monotonic()
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev, pl = await asyncio.to_thread(sub_q.get, True, 0.4)
                        if ev == "data":
                            yield f"event: data\ndata: {json.dumps({'chunk': pl})}\n\n"
                        elif ev == "state":
                            yield f"event: state\ndata: {json.dumps(pl)}\n\n"
                        last_ping = time.monotonic()
                    except std_queue.Empty:
                        if time.monotonic() - last_ping >= 15.0:
                            yield ": keepalive\n\n"
                            last_ping = time.monotonic()
            finally:
                pty_sess.unsubscribe(sub_q)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/map/graph")
    def map_graph(max_files: int = 65) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        graph = build_repo_graph(str(wd), max_files=max_files)
        raw_nodes = graph.get("nodes", [])
        raw_edges = graph.get("edges", [])

        enriched_nodes: List[Dict[str, Any]] = []
        for n in raw_nodes:
            node_copy = dict(n)
            if n.get("kind") == "file":
                fpath = wd / n.get("path", "")
                ast_details: List[Dict[str, Any]] = []
                line_count = 0
                if fpath.is_file():
                    try:
                        code = fpath.read_text(encoding="utf-8", errors="replace")
                        line_count = len(code.splitlines())
                        syms = extract_symbols_from_code(str(fpath), code)
                        ast_details = [
                            {
                                "name": s.get("name", ""),
                                "type": s.get("type", "symbol"),
                                "start_line": int(s.get("start_line", 1)),
                                "end_line": int(s.get("end_line", 1)),
                                "signature": s.get("signature", s.get("name", "")),
                            }
                            for s in syms[:30]
                        ]
                    except Exception:
                        pass
                node_copy["ast_symbols"] = ast_details
                node_copy["line_count"] = line_count
            else:
                node_copy["ast_symbols"] = []
                node_copy["line_count"] = 0
            enriched_nodes.append(node_copy)

        edges_out = [
            {"source": e[0], "target": e[1], "kind": e[2]}
            for e in raw_edges
            if isinstance(e, (list, tuple)) and len(e) >= 3
        ]

        import_count = sum(1 for e in edges_out if e["kind"] == "import")
        return {
            "workdir": str(wd).replace("\\", "/"),
            "nodes": enriched_nodes,
            "edges": edges_out,
            "stats": {
                "nodes": len(enriched_nodes),
                "edges": len(edges_out),
                "imports": import_count,
                "files": sum(1 for n in enriched_nodes if n.get("kind") == "file"),
                "dirs": sum(1 for n in enriched_nodes if n.get("kind") == "dir"),
            },
        }

    @app.get("/api/sync/status")
    def sync_status() -> Dict[str, Any]:
        res = _run_rust_cli(resolved_root, ["--sync-status"])
        if res is None:
            raise HTTPException(status_code=500, detail="Rust host binary unavailable for --sync-status")
        return res

    @app.post("/api/sync/run")
    def sync_run(req: SyncRunReq) -> Dict[str, Any]:
        args = ["--sync-run"] + (["--dry-run"] if req.dry_run else [])
        res = _run_rust_cli(resolved_root, args, timeout=60)
        if res is None:
            raise HTTPException(status_code=500, detail="Rust host binary unavailable for --sync-run")
        return res

    @app.post("/api/providers/custom")
    def add_custom_provider_endpoint(req: CustomProviderReq) -> Dict[str, Any]:
        name = req.name.strip()
        base_url = req.base_url.strip()
        if not name or not base_url:
            raise HTTPException(status_code=400, detail="Provider name and base URL are required.")
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        model_list = [m.strip() for m in str(req.models or "").split(",") if m.strip()]
        first_model = model_list[0] if model_list else ""
        pid = mgr.add_custom_provider(
            name=name,
            base_url=base_url,
            api_key=req.api_key.strip(),
            default_model=first_model,
            provider_id=req.provider_id.strip(),
        )
        for extra_m in model_list[1:]:
            mgr.add_custom_model(pid, extra_m)
        load_custom_providers()
        return {
            "ok": True,
            "provider_id": pid,
            "models_state": _build_providers_payload(mgr),
        }

    @app.get("/api/checkpoints/list")
    def list_checkpoints_endpoint() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        cp_mgr = CheckpointManager(str(wd))
        cps = [
            {
                "id": c.id,
                "prompt": c.prompt,
                "timestamp": format_relative_time(c.timestamp),
                "files_changed": c.files_changed,
                "stats": c.stats,
                "is_active": c.is_active,
            }
            for c in cp_mgr.list_checkpoints()[:30]
        ]
        return {"ok": True, "checkpoints": cps}

    @app.post("/api/checkpoints/create")
    def create_checkpoint_endpoint(req: CheckpointCreateReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        cp_mgr = CheckpointManager(str(wd))
        cp = cp_mgr.create_checkpoint(req.prompt.strip() or "Manual Desktop Snapshot")
        return {
            "ok": True,
            "checkpoint": {
                "id": cp.id,
                "prompt": cp.prompt,
                "timestamp": format_relative_time(cp.timestamp),
                "files_changed": cp.files_changed,
                "stats": cp.stats,
                "is_active": cp.is_active,
            },
        }

    @app.post("/api/checkpoints/restore")
    def restore_checkpoint_endpoint(req: CheckpointRestoreReq) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        cp_mgr = CheckpointManager(str(wd))
        ok = cp_mgr.revert_checkpoint(req.checkpoint_id.strip())
        if not ok:
            raise HTTPException(status_code=404, detail=f"Checkpoint not found or restore failed: {req.checkpoint_id}")
        cps = [
            {
                "id": c.id,
                "prompt": c.prompt,
                "timestamp": format_relative_time(c.timestamp),
                "files_changed": c.files_changed,
                "stats": c.stats,
                "is_active": c.is_active,
            }
            for c in cp_mgr.list_checkpoints()[:30]
        ]
        return {"ok": True, "restored": req.checkpoint_id.strip(), "checkpoints": cps}

    @app.post("/api/mcp/add")
    def add_mcp_server_endpoint(req: McpAddReq) -> Dict[str, Any]:
        name = req.name.strip()
        cmd = req.command.strip()
        if not name or not cmd:
            raise HTTPException(status_code=400, detail="MCP server name and command/URL are required.")
        mcp_client = MCPClient()
        cfg_path = Path(mcp_client.config_file(str(resolved_root)))
        existing: Dict[str, Any] = {}
        if cfg_path.is_file():
            try:
                existing = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            except Exception:
                existing = {}
        if not isinstance(existing, dict):
            existing = {}
        servers_map = existing.get("mcpServers")
        if not isinstance(servers_map, dict):
            servers_map = {}
            existing["mcpServers"] = servers_map
        is_http = cmd.startswith("http://") or cmd.startswith("https://")
        if is_http:
            servers_map[name] = {"type": "http", "url": cmd, "enabled": True}
        else:
            args_list = [a for a in req.args.strip().split() if a]
            servers_map[name] = {"type": "stdio", "command": cmd, "args": args_list, "enabled": True}
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
        reloaded = mcp_client.load_config(str(resolved_root)) or {}
        mcp_servers = [
            {
                "name": sname,
                "type": entry.get("type") or ("http" if entry.get("url") else "stdio"),
                "target": entry.get("url") or f"{entry.get('command', '')} {' '.join(entry.get('args', []))}".strip(),
                "enabled": bool(entry.get("enabled", True)),
            }
            for sname, entry in reloaded.items()
        ]
        return {"ok": True, "mcp_servers": mcp_servers}

    @app.delete("/api/mcp/remove")
    def remove_mcp_server_endpoint(name: str = Query(...)) -> Dict[str, Any]:
        target_name = name.strip()
        mcp_client = MCPClient()
        cfg_path = Path(mcp_client.config_file(str(resolved_root)))
        if cfg_path.is_file():
            try:
                existing = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                if isinstance(existing, dict):
                    servers_map = existing.get("mcpServers") or existing.get("mcp_servers") or existing
                    if isinstance(servers_map, dict) and target_name in servers_map:
                        servers_map.pop(target_name, None)
                        cfg_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Failed to remove MCP server: {exc}") from exc
        reloaded = mcp_client.load_config(str(resolved_root)) or {}
        mcp_servers = [
            {
                "name": sname,
                "type": entry.get("type") or ("http" if entry.get("url") else "stdio"),
                "target": entry.get("url") or f"{entry.get('command', '')} {' '.join(entry.get('args', []))}".strip(),
                "enabled": bool(entry.get("enabled", True)),
            }
            for sname, entry in reloaded.items()
        ]
        return {"ok": True, "mcp_servers": mcp_servers}

    def _compute_cli_core_diff(cli_root_override: str = "") -> Dict[str, Any]:
        cli_dir = Path(cli_root_override).expanduser().resolve() if cli_root_override.strip() else (resolved_root.parent / "CMDAI CODE").resolve()
        shared_modules = ["src/cmdai/core", "src/cmdai/agent", "src/cmdai/indexer", "src/cmdai/mcp", "src/cmdai/editor/core"]
        protected_paths = ["desktop/", "src/cmdai/desktop_bridge/", "src/cmdai/tui/", "src/cmdai/cli.py"]

        if not cli_dir.is_dir():
            return {
                "ok": True,
                "cli_root": str(cli_dir).replace("\\", "/"),
                "cli_found": False,
                "protected_paths": protected_paths,
                "shared_modules": shared_modules,
                "modified_files": [],
                "synced_count": 0,
                "total_shared_files": 0,
            }

        modified_files: List[Dict[str, Any]] = []
        synced_count = 0
        total = 0

        for rel_mod in shared_modules:
            src_mod = cli_dir / rel_mod
            if not src_mod.is_dir():
                continue
            for fp in sorted(src_mod.rglob("*")):
                if not fp.is_file():
                    continue
                if "__pycache__" in fp.parts or fp.suffix.lower() in (".pyc", ".pyo"):
                    continue
                rel = str(fp.relative_to(cli_dir)).replace("\\", "/")
                if any(rel.startswith(p) for p in protected_paths):
                    continue
                total += 1
                dst = resolved_root / rel
                if not dst.is_file():
                    modified_files.append({"path": rel, "status": "new_from_cli", "size": fp.stat().st_size})
                else:
                    try:
                        if fp.read_bytes() != dst.read_bytes():
                            modified_files.append({"path": rel, "status": "updated_in_cli", "size": fp.stat().st_size})
                        else:
                            synced_count += 1
                    except Exception:
                        modified_files.append({"path": rel, "status": "updated_in_cli", "size": fp.stat().st_size})

        return {
            "ok": True,
            "cli_root": str(cli_dir).replace("\\", "/"),
            "cli_found": True,
            "protected_paths": protected_paths,
            "shared_modules": shared_modules,
            "modified_files": modified_files,
            "synced_count": synced_count,
            "total_shared_files": total,
        }

    @app.get("/api/sync/cli_diff")
    def sync_cli_diff(cli_root: str = "") -> Dict[str, Any]:
        return _compute_cli_core_diff(cli_root)

    @app.post("/api/sync/cli_transfer")
    def sync_cli_transfer(req: CliTransferReq) -> Dict[str, Any]:
        info = _compute_cli_core_diff(req.cli_root)
        if not info.get("cli_found"):
            raise HTTPException(status_code=404, detail=f"CLI repository not found at {info['cli_root']}")
        cli_dir = Path(info["cli_root"])
        allowed_rels = {item["path"] for item in info["modified_files"]}
        chosen = req.paths if req.paths else list(allowed_rels)

        copied: List[str] = []
        for rel in chosen:
            clean_rel = str(rel).replace("\\", "/").lstrip("/")
            if clean_rel not in allowed_rels:
                continue
            src = cli_dir / clean_rel
            dst = resolved_root / clean_rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(dst))
            copied.append(clean_rel)

        forget_uncached_capabilities()
        load_custom_providers()
        after = _compute_cli_core_diff(req.cli_root)
        after["copied"] = copied
        return after

    @app.post("/api/agent/stream")
    async def agent_stream(req: AgentStreamReq, request: Request):
        if req.workdir and req.workdir.strip():
            cand_wd = Path(req.workdir.strip()).expanduser()
            if cand_wd.is_dir():
                state["workdir"] = cand_wd.resolve()
        wd: Path = state["workdir"]
        settings_mgr = _load_merged_settings(wd, resolved_root)
        cfg = settings_mgr.config or {}
        provider = req.provider or str(cfg.get("default_provider") or "openrouter")
        model = req.model or str(cfg.get("default_model") or "deepseek/deepseek-r1:free")
        api_key = settings_mgr.get_api_key(provider)
        session_id = req.session_id or f"desktop_{uuid.uuid4().hex[:8]}"

        pinfo = PROVIDERS_CATALOG.get(provider)
        base_url_low = (pinfo.base_url if pinfo else "").lower()
        is_local_api = provider in ("localllmapi", "ollama", "lmstudio") or ("127.0.0.1" in base_url_low or "localhost" in base_url_low)
        is_keyless = provider in ("local_gguf", "opencode_zen") or (pinfo is not None and not getattr(pinfo, "requires_key", True))
        local_reachable = _is_local_api_reachable(pinfo.base_url if pinfo else "") if is_local_api else False
        has_live_cred = local_reachable if is_local_api else (True if is_keyless else bool(api_key.strip()))
        should_run_live = req.use_live and has_live_cred and not model.startswith("(")

        from cmdai.core.images import save_data_url_image, serialize_images_for_ui

        saved_image_paths: List[str] = []
        for raw_img in req.images or []:
            if isinstance(raw_img, dict):
                src_val = str(raw_img.get("data_url") or raw_img.get("url") or raw_img.get("path") or "").strip()
                name_hint = str(raw_img.get("name") or "").strip()
            else:
                src_val = str(raw_img or "").strip()
                name_hint = ""
            if not src_val:
                continue
            saved_p = save_data_url_image(src_val, name_hint=name_hint)
            if saved_p:
                saved_image_paths.append(saved_p)
            elif src_val.lower().startswith("data:image/"):
                saved_image_paths.append(src_val)
        preview_image_urls = serialize_images_for_ui(saved_image_paths, max_dim=512)

        async def event_generator():
            def emit(ev_type: str, payload: Dict[str, Any]) -> str:
                return f"data: {json.dumps({'type': ev_type, **payload}, ensure_ascii=False)}\n\n"

            yield emit(
                "meta",
                {
                    "session_id": session_id,
                    "provider": provider,
                    "model": model,
                    "mode": req.mode,
                    "thinking_level": req.thinking_level,
                    "live": should_run_live,
                },
            )

            if should_run_live:
                q: asyncio.Queue = asyncio.Queue()
                loop = asyncio.get_running_loop()
                runtime_ref: Dict[str, Any] = {"obj": None}

                def _worker():
                    try:
                        from cmdai.core.session_runtime import SessionRuntime

                        state["turn_changes"] = []
                        state["turn_change_preimages"] = {}
                        state["turn_changes_turn_id"] = f"turn_{uuid.uuid4().hex[:8]}"

                        def _ask_handler(question: str = "", options: Optional[List[str]] = None, details: Optional[Dict[str, Any]] = None) -> Any:
                            req_id = f"apr_{uuid.uuid4().hex[:8]}"
                            ev = threading.Event()
                            rec = {"event": ev, "decision": None}
                            state["pending_approvals"][req_id] = rec
                            merged_details = dict(details) if isinstance(details, dict) else {}
                            if question and "question" not in merged_details:
                                merged_details["question"] = question
                            if options and "options" not in merged_details:
                                merged_details["options"] = list(options)
                            if "action" not in merged_details:
                                merged_details["action"] = "ask" if options else "approve"
                            loop.call_soon_threadsafe(
                                q.put_nowait,
                                ("approval_request", {"id": req_id, "details": merged_details}),
                            )
                            ev.wait(timeout=300)
                            state["pending_approvals"].pop(req_id, None)
                            return rec.get("decision")

                        runtime = SessionRuntime(
                            workdir=str(wd),
                            provider=provider,
                            model=model,
                            mode=req.mode,
                            api_key=api_key,
                            settings_manager=settings_mgr,
                            ask_handler=_ask_handler,
                        )
                        runtime_ref["obj"] = runtime
                        runtime.shows_images = True
                        if req.session_id:
                            try:
                                existing_sess = SessionManager(project_dir=str(wd)).load_session(req.session_id)
                                if existing_sess:
                                    if isinstance(existing_sess.get("messages"), list):
                                        runtime.messages = list(existing_sess["messages"])
                                    if isinstance(existing_sess.get("transcript"), list):
                                        runtime.transcript = list(existing_sess["transcript"])
                            except Exception:
                                pass
                        ctx_prefix = ""
                        if (req.mode or "").strip().lower() == "plan":
                            ctx_prefix += "[Active Mode: PLAN — read-only planning only; do NOT edit/write files or run commands]\n\n"
                        if req.pinned_files:
                            ctx_prefix += "Pinned context files: " + ", ".join(f"@{p}" for p in req.pinned_files) + "\n\n"
                        def _on_thinking(th: str):
                            note_reasoning_observed(model, provider)
                            loop.call_soon_threadsafe(q.put_nowait, ("thinking", {"text": th}))

                        def _parse_args_dict(a: Any) -> Optional[Dict[str, Any]]:
                            if isinstance(a, dict):
                                return a
                            if isinstance(a, str):
                                s = a.strip()
                                if s.startswith("{") and s.endswith("}"):
                                    try:
                                        import ast
                                        parsed = ast.literal_eval(s)
                                        if isinstance(parsed, dict):
                                            return parsed
                                    except Exception:
                                        pass
                            return None

                        def _fmt_tool_args(a: Any, tool_name: str = "") -> str:
                            if not a:
                                return ""
                            tl = str(tool_name or "").lower()
                            d = _parse_args_dict(a)
                            if d is not None:
                                p_val = d.get("path") or d.get("file_path") or d.get("target_file") or d.get("file") or d.get("dest")
                                if tl in ("write", "edit", "multi_edit", "patch", "read", "ls", "list") and p_val:
                                    if tl == "multi_edit" and isinstance(d.get("edits"), list):
                                        return f"{p_val} ({len(d['edits'])} edits)"[:140]
                                    return str(p_val)[:140]
                                if tl == "glob":
                                    pat = d.get("pattern") or ""
                                    sub_d = d.get("dir") or ""
                                    return f"{pat} ({sub_d})".strip() if sub_d else str(pat)[:140]
                                if tl == "code_search":
                                    return str(d.get("query") or "")[:140]
                                if tl == "git_diff":
                                    return str(d.get("path") or ("staged" if d.get("staged") else "working tree"))[:140]
                                if tl == "git_status":
                                    return "working tree"
                                if tl == "bugs":
                                    return "workspace diagnostics"
                                if tl == "screenshot":
                                    return str(d.get("target") or d.get("selector") or "auto")[:140]
                                if tl == "shots":
                                    return str(d.get("url") or d.get("task") or "")[:140]
                                skip_keys = {"content", "code", "old", "new", "old_str", "new_str", "old_content", "new_content", "replacement", "edits"}
                                parts = [f"{k}={v}" for k, v in d.items() if v not in ("", None) and str(k).lower() not in skip_keys]
                                if not parts and p_val:
                                    return str(p_val)[:140]
                                return ", ".join(parts)[:120]
                            s = str(a).strip()
                            if s in ("{}", "None", "null"):
                                return ""
                            import re as _re
                            pm = _re.search(r"""(?:path|file_path|target_file|file)\s*[:=]\s*["']?([^"',}\r\n]+)["']?""", s, _re.IGNORECASE)
                            if pm and tl in ("write", "edit", "multi_edit", "patch", "read", "ls"):
                                return pm.group(1).strip()[:140]
                            return s[:120]

                        def _build_tool_diff(tool_name: str, args: Any, res: Any) -> Optional[Dict[str, Any]]:
                            tl = str(tool_name or "").lower()
                            if tl not in ("write", "edit", "multi_edit", "patch"):
                                return None
                            d = _parse_args_dict(args) or {}
                            fpath = str(d.get("path") or d.get("file_path") or d.get("target_file") or d.get("file") or "").strip()
                            if not fpath:
                                return None
                            import difflib
                            old_txt = str(d.get("old") or d.get("old_str") or d.get("old_content") or "")
                            new_txt = str(d.get("new") or d.get("new_str") or d.get("new_content") or d.get("content") or d.get("code") or "")
                            if isinstance(res, dict) and res.get("diff"):
                                uni = str(res["diff"])
                            elif tl == "multi_edit" and isinstance(d.get("edits"), list):
                                chunks: List[str] = []
                                for ed in d["edits"]:
                                    if not isinstance(ed, dict):
                                        continue
                                    eo = str(ed.get("old") or "")
                                    en = str(ed.get("new") or "")
                                    if eo or en:
                                        chunks.append("\n".join(difflib.unified_diff(
                                            eo.splitlines(),
                                            en.splitlines(),
                                            fromfile=f"a/{fpath}",
                                            tofile=f"b/{fpath}",
                                            lineterm="",
                                        )))
                                uni = "\n".join(c for c in chunks if c)
                            elif old_txt or new_txt:
                                uni = "\n".join(difflib.unified_diff(
                                    old_txt.splitlines(),
                                    new_txt.splitlines(),
                                    fromfile=f"a/{fpath}",
                                    tofile=f"b/{fpath}",
                                    lineterm="",
                                ))
                            else:
                                uni = ""
                            added = sum(1 for ln in uni.splitlines() if ln.startswith("+") and not ln.startswith("+++")) if uni else (len(new_txt.splitlines()) if new_txt else 1)
                            removed = sum(1 for ln in uni.splitlines() if ln.startswith("-") and not ln.startswith("---")) if uni else 0
                            return {"path": fpath, "added": max(0, added), "removed": max(0, removed), "unified": uni}

                        _FILE_CHANGE_TOOLS = ("write", "edit", "multi_edit", "patch")

                        def _rel_ws(p_val: Any) -> str:
                            s = str(p_val or "").strip()
                            if not s:
                                return ""
                            try:
                                cand = Path(s).expanduser()
                                if not cand.is_absolute():
                                    cand = (wd / cand)
                                cand = cand.resolve()
                                rel = cand.relative_to(wd.resolve())
                                return rel.as_posix()
                            except Exception:
                                return s.replace("\\", "/")

                        def _capture_preimage(p_val: Any) -> Optional[Dict[str, Any]]:
                            """Snapshot a file before the agent overwrites it (for revert)."""
                            rel = _rel_ws(p_val)
                            if not rel:
                                return None
                            if rel in state["turn_change_preimages"]:
                                return state["turn_change_preimages"][rel]
                            abs_p = (wd / rel)
                            rec: Dict[str, Any] = {"existed": False, "content": ""}
                            try:
                                if abs_p.is_file():
                                    raw = abs_p.read_bytes()
                                    if len(raw) <= 2 * 1024 * 1024:
                                        rec = {"existed": True, "content": raw.decode("utf-8", errors="replace")}
                                    else:
                                        rec = {"existed": True, "content": ""}
                            except Exception:
                                pass
                            state["turn_change_preimages"][rel] = rec
                            return rec

                        def _record_file_change(tool_name: str, args: Any, diff_obj: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
                            if tool_name not in _FILE_CHANGE_TOOLS or not diff_obj:
                                return None
                            rel = _rel_ws(diff_obj.get("path"))
                            if not rel:
                                return None
                            pre = state["turn_change_preimages"].get(rel) or {"existed": False, "content": ""}
                            action = "modified" if pre.get("existed") else "created"
                            entry = {
                                "path": rel,
                                "abs_path": str((wd / rel)),
                                "action": action,
                                "added": int(diff_obj.get("added") or 0),
                                "removed": int(diff_obj.get("removed") or 0),
                                "diffs": [diff_obj],
                                "tool": tool_name,
                            }
                            prev = next((c for c in state["turn_changes"] if c.get("path") == rel), None)
                            if prev is not None:
                                prev["added"] = int(prev.get("added") or 0) + entry["added"]
                                prev["removed"] = int(prev.get("removed") or 0) + entry["removed"]
                                prev.setdefault("diffs", []).append(diff_obj)
                                prev["action"] = entry["action"]
                                return None
                            state["turn_changes"].append(entry)
                            return entry

                        def _on_tool_start(name: str, args: Any):
                            if str(name or "").lower() in _FILE_CHANGE_TOOLS:
                                _d_args = _parse_args_dict(args) or {}
                                _capture_preimage(
                                    _d_args.get("path") or _d_args.get("file_path")
                                    or _d_args.get("target_file") or _d_args.get("file") or ""
                                )
                            loop.call_soon_threadsafe(
                                q.put_nowait,
                                ("tool_start", {"name": name, "args": _fmt_tool_args(args, name)}),
                            )

                        def _on_tool_finish(name: str, args: Any, res: Any):
                            ok = True
                            summary = "Completed"
                            preview = ""
                            if isinstance(res, dict):
                                ok = bool(res.get("success", True))
                                raw_out = str(res.get("content") or res.get("output") or res.get("error") or "").strip()
                                first_line = raw_out.splitlines()[0] if raw_out else ""
                                summary = first_line[:140] if first_line else ("Completed" if ok else "Failed")
                                preview = raw_out[:1200]
                                if name in ("todo", "scratch") and isinstance(getattr(runtime.agent_ctx, "todo_list", None), list):
                                    loop.call_soon_threadsafe(
                                        q.put_nowait,
                                        ("todo_update", {"todos": list(runtime.agent_ctx.todo_list)}),
                                    )
                                if name in ("screenshot", "shots") and ok:
                                    caps = res.get("captures")
                                    if isinstance(caps, list):
                                        for c_it in caps:
                                            if isinstance(c_it, dict):
                                                _emit_shot(c_it)
                                    elif res.get("screenshot_path") or res.get("path"):
                                        _emit_shot({
                                            "path": res.get("screenshot_path") or res.get("path"),
                                            "label": str(res.get("target") or _fmt_tool_args(args, name) or "Screenshot"),
                                            "url": str(res.get("url") or ""),
                                        })
                            elif res:
                                summary = str(res)[:140]
                            diff_obj = _build_tool_diff(name, args, res) if ok else None
                            if diff_obj and diff_obj.get("unified") and not preview:
                                preview = diff_obj["unified"][:2400]
                            payload: Dict[str, Any] = {
                                "name": name,
                                "args": _fmt_tool_args(args, name),
                                "ok": ok,
                                "summary": summary,
                                "preview": preview,
                            }
                            if diff_obj:
                                payload["diff"] = diff_obj
                            _new_change = _record_file_change(str(name or "").lower(), args, diff_obj) if ok else None
                            if _new_change is not None:
                                loop.call_soon_threadsafe(
                                    q.put_nowait,
                                    ("file_changes", {"changes": [dict(_new_change)], "turn_id": state["turn_changes_turn_id"]}),
                                )
                            loop.call_soon_threadsafe(
                                q.put_nowait,
                                ("tool_finish", payload),
                            )

                        def _on_tool_stream(name: str, target: str, lines: int, preview: str):
                            loop.call_soon_threadsafe(
                                q.put_nowait,
                                ("tool_streaming", {"name": name, "args": target, "lines": lines, "preview": preview}),
                            )

                        def _on_subagent_event(ev: Dict[str, Any]):
                            sid_sub = str(ev.get("id") or ev.get("name") or "subagent")
                            entry = {
                                "id": sid_sub,
                                "name": str(ev.get("name") or ev.get("role") or "Subagent"),
                                "role": str(ev.get("role") or ev.get("name") or "Subagent"),
                                "status": str(ev.get("status") or "running"),
                                "tool": str(ev.get("tool") or ""),
                                "arg": str(ev.get("arg") or ""),
                                "summary": str(ev.get("summary") or ""),
                                "output": str(ev.get("output") or ""),
                                "goal": str(ev.get("goal") or ""),
                                "events": list(ev.get("events") or []),
                                "elapsed": float(ev.get("elapsed") or 0.0),
                                "updated_at": time.time(),
                            }
                            subs_list = state["subagents"]
                            updated = False
                            for idx_s, existing_s in enumerate(subs_list):
                                if str(existing_s.get("id") or "") == sid_sub:
                                    if not entry["goal"] and existing_s.get("goal"):
                                        entry["goal"] = existing_s["goal"]
                                    if not entry["output"] and existing_s.get("output"):
                                        entry["output"] = existing_s["output"]
                                    if not entry["events"] and existing_s.get("events"):
                                        entry["events"] = existing_s["events"]
                                    subs_list[idx_s] = entry
                                    updated = True
                                    break
                            if not updated:
                                subs_list.insert(0, entry)
                                del subs_list[30:]
                            loop.call_soon_threadsafe(
                                q.put_nowait,
                                ("subagent_event", {**entry, "phase": str(ev.get("phase") or "progress")}),
                            )

                        from cmdai.browser import get_browser_engine as _get_b_eng
                        _b_eng = _get_b_eng()

                        def _on_browser_ev(bev: Dict[str, Any]):
                            loop.call_soon_threadsafe(q.put_nowait, ("browser_event", bev))

                        seen_shot_paths: set[str] = set()

                        def _emit_shot(cap: Dict[str, Any]):
                            if not isinstance(cap, dict):
                                return
                            from cmdai.core.images import encode_image_data_url
                            raw_p = str(cap.get("path") or cap.get("screenshot_path") or "").strip()
                            if not raw_p or raw_p in seen_shot_paths:
                                return
                            seen_shot_paths.add(raw_p)
                            d_url = encode_image_data_url(raw_p, max_dim=720)
                            if not d_url:
                                return
                            loop.call_soon_threadsafe(
                                q.put_nowait,
                                ("shot_captured", {
                                    "label": str(cap.get("label") or cap.get("target") or Path(raw_p).name or "Screenshot"),
                                    "url": str(cap.get("url") or ""),
                                    "path": raw_p,
                                    "data_url": d_url,
                                }),
                            )

                        def _on_shot_captured(cap: Dict[str, Any]):
                            _emit_shot(cap)

                        _b_eng.add_listener(_on_browser_ev)
                        try:
                            final = runtime.run_turn(
                                ctx_prefix + req.prompt,
                                on_token=lambda tok: loop.call_soon_threadsafe(q.put_nowait, ("token", {"text": tok})),
                                on_thinking=_on_thinking,
                                on_tool_start=_on_tool_start,
                                on_tool_finish=_on_tool_finish,
                                on_tool_stream=_on_tool_stream,
                                on_subagent_event=_on_subagent_event,
                                on_shot_captured=_on_shot_captured,
                                on_context=lambda n: loop.call_soon_threadsafe(q.put_nowait, ("context", {"messages": n})),
                                max_steps=0,
                                images=saved_image_paths,
                            )
                        finally:
                            _b_eng.remove_listener(_on_browser_ev)
                        if req.prompt.strip() != "Inspect repomap.py":
                            try:
                                sm = SessionManager(project_dir=str(wd))
                                existing = sm.load_session(session_id)
                                title = (existing or {}).get("title") or clean_title_from_prompt(req.prompt)
                                fallback_user: Dict[str, Any] = {"role": "user", "content": req.prompt}
                                if saved_image_paths:
                                    fallback_user["images"] = list(saved_image_paths)
                                saved_msgs = list(runtime.messages) if runtime.messages else (
                                    list((existing or {}).get("messages") or [])
                                    + [fallback_user, {"role": "assistant", "content": final or ""}]
                                )
                                sm.save_session(
                                    session_id=session_id,
                                    title=title,
                                    messages=saved_msgs,
                                    model_id=model,
                                    provider_id=provider,
                                    agent_mode=req.mode,
                                    transcript=list(runtime.transcript),
                                    todo_list=list(getattr(runtime.agent_ctx, "todo_list", None) or []),
                                    workdir=str(wd),
                                )
                            except Exception:
                                pass
                        loop.call_soon_threadsafe(
                            q.put_nowait,
                            (
                                "done",
                                {
                                    "text": final,
                                    "session_id": session_id,
                                    "turn_changes": list(state["turn_changes"]),
                                    "turn_id": state["turn_changes_turn_id"],
                                },
                            ),
                        )
                    except Exception as exc:
                        loop.call_soon_threadsafe(q.put_nowait, ("error", {"message": str(exc)}))

                threading.Thread(target=_worker, daemon=True).start()
                while True:
                    if await request.is_disconnected():
                        if runtime_ref.get("obj") is not None:
                            runtime_ref["obj"].abort_requested = True
                        break
                    try:
                        ev_type, payload = await asyncio.wait_for(q.get(), timeout=10.0)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    yield emit(ev_type, payload)
                    if ev_type in ("done", "error"):
                        break
                return

            if req.use_live:
                hint = (
                    f"No active API key for provider `{provider}` "
                    + ("and the local model server is not responding at the configured address." if is_local_api else f"(model `{model}`).")
                    + "\n\nOpen **Models & Engine** in the left sidebar, paste an API key for the provider, "
                    "or start **LocalLLMAPI / Ollama** and select a local model."
                )
                yield emit("token", {"text": hint})
                yield emit("done", {"text": hint, "session_id": session_id})
                return

            # Deterministic workspace-grounded offline inspection stream (used by automated tests with use_live=False)
            target_rel = req.pinned_files[0] if req.pinned_files else "src/cmdai/indexer/repo_map.py"
            target_file = wd / target_rel
            if not target_file.is_file():
                target_rel = "src/cmdai/core/updater.py"
                target_file = wd / target_rel

            think_steps = [
                f"Analyzing request in **{req.mode.upper()}** mode (`thinking={req.thinking_level}`)...",
                f"Inspecting workspace architecture at `{target_rel}` and dependency graph via Rust + AST indexer...",
                "Preparing concrete code insights, inline diff preview, and cross-platform verification plan.",
            ]
            for chunk in think_steps:
                yield emit("thinking", {"text": chunk + "\n"})
                await asyncio.sleep(0.16)

            # Tool 1: read_file (real file read)
            yield emit("tool_start", {"id": "t1", "name": "read_file", "args": f"path='{target_rel}', lines=1..45"})
            await asyncio.sleep(0.18)
            snippet = ""
            if target_file.is_file():
                lines = target_file.read_text(encoding="utf-8", errors="replace").splitlines()
                snippet = "\n".join(lines[:14])
            yield emit(
                "tool_finish",
                {
                    "id": "t1",
                    "name": "read_file",
                    "ok": True,
                    "summary": f"Read {target_rel} ({len(snippet.splitlines())} preview lines)",
                    "preview": snippet,
                },
            )

            # Tool 2: ast_graph (real repo map stats)
            yield emit("tool_start", {"id": "t2", "name": "ast_repo_map", "args": f"workdir='{wd.name}'"})
            await asyncio.sleep(0.18)
            graph = build_repo_graph(str(wd), max_files=40)
            yield emit(
                "tool_finish",
                {
                    "id": "t2",
                    "name": "ast_repo_map",
                    "ok": True,
                    "summary": f"Mapped {len(graph.get('nodes', []))} nodes & {len(graph.get('edges', []))} AST edges",
                    "preview": "",
                },
            )

            # Tool 3: propose inline diff preview grounded on a real file
            sample_rel = "src/cmdai/core/server.py"
            sample_path = wd / sample_rel
            diff_payload = None
            if sample_path.is_file():
                old_txt = sample_path.read_text(encoding="utf-8", errors="replace")
                if "active_model" in old_txt:
                    new_txt = old_txt.replace(
                        '"status": "CMDAI CODE background server online",',
                        '"status": "CMDAI CODE Desktop & Background Server online",',
                        1,
                    )
                    if new_txt != old_txt:
                        diff_payload = _compute_hunks(old_txt, new_txt, sample_rel)
                        yield emit("diff_proposal", {"diff": diff_payload})
                        await asyncio.sleep(0.12)

            answer_md = (
                f"### Workspace Analysis Complete (`{model}`)\n\n"
                f"Analyzed workspace **{wd.name}** in **{req.mode.upper()}** mode "
                f"(thinking level: `{req.thinking_level}`).\n\n"
                f"- **Inspected module**: `{target_rel}`\n"
                f"- **AST Graph (`/map`)**: detected `{len(graph.get('nodes', []))}` nodes and `{len(graph.get('edges', []))}` import edges.\n"
                f"- **Python + Rust core**: `agent/`, `core/`, `indexer/`, `mcp/`, and `editor/core/` power `@` file mentions and `/` commands directly in chat.\n\n"
                f"You can open **Open in Editor** on the diff preview or pick a view from the **Overview** menu in the top-right (`Files`, `Review`, `Mind Map`, `Terminal`)."
            )

            words = answer_md.split(" ")
            acc = []
            for idx in range(0, len(words), 4):
                piece = " ".join(words[idx : idx + 4]) + (" " if idx + 4 < len(words) else "")
                acc.append(piece)
                yield emit("token", {"text": piece})
                await asyncio.sleep(0.03)

            # Save or append thread via SessionManager (skip synthetic pytest smoke prompt)
            if req.prompt.strip() != "Inspect repomap.py":
                try:
                    sm = SessionManager(project_dir=str(wd))
                    existing = sm.load_session(session_id)
                    prior_msgs = list((existing or {}).get("messages") or [])
                    user_entry: Dict[str, Any] = {"role": "user", "content": req.prompt}
                    if saved_image_paths:
                        user_entry["images"] = list(saved_image_paths)
                    prior_msgs.extend(
                        [
                            user_entry,
                            {"role": "assistant", "content": answer_md},
                        ]
                    )
                    prior_tr = list((existing or {}).get("transcript") or [])
                    tr_user: Dict[str, Any] = {"kind": "user", "text": req.prompt}
                    if preview_image_urls:
                        tr_user["images"] = list(preview_image_urls)
                    prior_tr.extend(
                        [
                            tr_user,
                            {"kind": "assistant", "text": answer_md},
                        ]
                    )
                    title = (existing or {}).get("title") or clean_title_from_prompt(req.prompt)
                    sm.save_session(
                        session_id=session_id,
                        title=title,
                        messages=prior_msgs,
                        model_id=model,
                        provider_id=provider,
                        agent_mode=req.mode,
                        transcript=prior_tr,
                        workdir=str(wd),
                    )
                except Exception:
                    pass

            yield emit("done", {"text": answer_md, "session_id": session_id})

        return StreamingResponse(event_generator(), media_type="text/event-stream")

    @app.post("/api/voice/transcribe")
    async def api_voice_transcribe(request: Request):
        body = await request.json()
        wav_b64 = str((body or {}).get("audio_wav_base64") or "")
        from cmdai.core.web_overview import transcribe_web_voice_wav
        res = await asyncio.to_thread(transcribe_web_voice_wav, wav_b64)
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    @app.get("/api/voice/status")
    async def api_voice_status():
        from cmdai.core.voice import is_voice_model_ready
        from cmdai.core.web_overview import get_settings_payload
        ready, detail = await asyncio.to_thread(is_voice_model_ready)
        cfg_data = get_settings_payload()
        return {
            "ready": ready,
            "detail": detail,
            "provider": cfg_data.get("voice_provider", "local"),
            "model": cfg_data.get("voice_model", "large-v3-turbo"),
            "language": cfg_data.get("voice_language", "auto"),
            "mode": cfg_data.get("voice_mode", "live"),
        }

    @app.post("/api/voice/config")
    async def api_voice_config(request: Request):
        body = await request.json()
        from cmdai.core.web_overview import update_settings_payload
        from cmdai.core.voice import is_voice_model_ready
        updated = update_settings_payload(body if isinstance(body, dict) else {})
        ready, detail = await asyncio.to_thread(is_voice_model_ready)
        return {"ok": True, "ready": ready, "detail": detail, "settings": updated}

    @app.get("/api/settings/cli")
    async def api_settings_cli_get():
        from cmdai.core.web_overview import get_settings_payload
        return get_settings_payload()

    @app.post("/api/settings/cli")
    async def api_settings_cli_post(request: Request):
        body = await request.json()
        from cmdai.core.web_overview import update_settings_payload
        updated = update_settings_payload(body if isinstance(body, dict) else {})
        return {"ok": True, "settings": updated}

    @app.get("/api/hf/search")
    async def api_hf_search(q: str = Query("qwen coder")):
        try:
            from cmdai.core.hf_hub import search_hf_models
            items = await asyncio.to_thread(search_hf_models, q, 14)
            return {"ok": True, "items": items or []}
        except Exception as exc:
            return {"ok": False, "items": [], "error": str(exc)}

    @app.get("/api/subagents")
    def list_subagents_api() -> Dict[str, Any]:
        return {"ok": True, "subagents": list(state["subagents"])}

    @app.post("/api/subagents/cancel")
    def cancel_subagent_api(payload: Dict[str, Any]) -> Dict[str, Any]:
        sid = str(payload.get("id") or "").strip()
        if not sid:
            return {"ok": False, "error": "Missing subagent id"}
        try:
            from cmdai.agent.tasks import BackgroundTaskManager
            BackgroundTaskManager.get_instance().cancel_subagent(sid)
        except Exception:
            pass
        for item in state["subagents"]:
            if str(item.get("id") or "") == sid:
                item["status"] = "cancelled"
                item["summary"] = "Cancelled by user"
                break
        return {"ok": True, "subagents": list(state["subagents"])}

    @app.get("/api/browser/state")
    def browser_state_api() -> Dict[str, Any]:
        from cmdai.browser import get_browser_engine
        return {"ok": True, **get_browser_engine().get_state()}

    @app.get("/api/browser/frame")
    def browser_frame_api():
        from fastapi.responses import Response
        from cmdai.browser import get_browser_engine
        eng = get_browser_engine()
        if not eng.latest_frame:
            return Response(status_code=204)
        return Response(
            content=eng.latest_frame,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/browser/open")
    async def browser_open_api(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.browser import get_browser_engine
        url = str(payload.get("url") or "").strip()
        if not url:
            return {"ok": False, "error": "URL is required"}
        res = await asyncio.to_thread(get_browser_engine().open_url, url)
        return {"ok": bool(res.get("success")), **res, "state": get_browser_engine().get_state()}

    @app.post("/api/browser/interact")
    async def browser_interact_api(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.browser import get_browser_engine
        eng = get_browser_engine()
        act = str(payload.get("action") or "click").lower()
        if act == "click":
            res = await asyncio.to_thread(
                eng.click,
                x=int(payload.get("x", 0)),
                y=int(payload.get("y", 0)),
                from_user=True,
            )
        elif act == "type":
            res = await asyncio.to_thread(
                eng.type_text,
                text=str(payload.get("text") or ""),
                submit=bool(payload.get("submit", False)),
                from_user=True,
            )
        elif act == "scroll":
            res = await asyncio.to_thread(
                eng.scroll,
                direction=str(payload.get("direction") or "down"),
                amount=int(payload.get("amount") or 420),
            )
        else:
            res = {"success": False, "error": f"Unknown action: {act}"}
        return {"ok": bool(res.get("success")), **res, "state": eng.get_state()}

    @app.post("/api/browser/take-control")
    def browser_take_control_api(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.browser import get_browser_engine
        st = get_browser_engine().set_take_control(bool(payload.get("enabled", False)))
        return {"ok": True, **st}

    @app.post("/api/browser/close")
    def browser_close_api() -> Dict[str, Any]:
        from cmdai.browser import get_browser_engine
        return {"ok": True, **get_browser_engine().close()}

    # ---------------- FULL CLI PARITY ENDPOINTS ----------------

    from cmdai.core.system_prompts import DEFAULT_SYSTEM_PROMPTS as _DEFAULT_SYSTEM_PROMPTS

    @app.post("/api/providers/{provider_id}/models/add")
    def api_add_custom_model(provider_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        model_id = str((payload or {}).get("model_id") or "").strip()
        if not model_id:
            raise HTTPException(status_code=400, detail="model_id is required")
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        mgr.add_custom_model(provider_id, model_id)
        _invalidate_providers_cache()
        return {"ok": True, "provider_id": provider_id, "model_id": model_id, "models_state": _build_providers_payload(mgr, force_refresh=True)}

    @app.get("/api/prompts")
    def api_prompts_list() -> Dict[str, Any]:
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        stored = list(mgr.config.get("system_prompts") or [])
        if not stored:
            stored = [dict(p) for p in _DEFAULT_SYSTEM_PROMPTS]
        active = str(mgr.config.get("active_system_prompt") or "Code Agent (Standard)")
        if active == "default":
            active = "Code Agent (Standard)"
        return {"ok": True, "active": active, "prompts": stored}

    @app.post("/api/prompts/select")
    def api_prompts_select(payload: Dict[str, Any]) -> Dict[str, Any]:
        name = str((payload or {}).get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Prompt name required")
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        mgr.config["active_system_prompt"] = "default" if name == "Code Agent (Standard)" else name
        mgr.save_config()
        return {"ok": True, "active": name}

    @app.post("/api/prompts/save")
    def api_prompts_save(payload: Dict[str, Any]) -> Dict[str, Any]:
        name = str((payload or {}).get("name") or "").strip()
        text = str((payload or {}).get("text") or "").strip()
        if not name or not text:
            raise HTTPException(status_code=400, detail="Name and prompt text are required")
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        prompts = list(mgr.config.get("system_prompts") or _DEFAULT_SYSTEM_PROMPTS)
        updated = False
        for item in prompts:
            if isinstance(item, dict) and str(item.get("name") or "").strip() == name:
                item["text"] = text
                updated = True
                break
        if not updated:
            prompts.append({"name": name, "text": text})
        mgr.config["system_prompts"] = prompts
        mgr.config["active_system_prompt"] = "default" if name == "Code Agent (Standard)" else name
        mgr.save_config()
        return {"ok": True, "active": name, "prompts": prompts}

    @app.delete("/api/prompts")
    def api_prompts_delete(name: str = Query(...)) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        prompts = [
            p for p in (mgr.config.get("system_prompts") or _DEFAULT_SYSTEM_PROMPTS)
            if isinstance(p, dict) and str(p.get("name") or "").strip() != name.strip()
        ]
        mgr.config["system_prompts"] = prompts or [dict(p) for p in _DEFAULT_SYSTEM_PROMPTS]
        if str(mgr.config.get("active_system_prompt") or "").strip() == name.strip():
            mgr.config["active_system_prompt"] = "default"
        mgr.save_config()
        act = str(mgr.config.get("active_system_prompt") or "Code Agent (Standard)").strip()
        if act == "default":
            act = "Code Agent (Standard)"
        return {"ok": True, "prompts": mgr.config["system_prompts"], "active": act}

    @app.get("/api/memory")
    def api_memory_get() -> Dict[str, Any]:
        from cmdai.core.memory import get_memory_file_path, list_memory_entries
        wd = str(state["workdir"])
        data = list_memory_entries(workdir=wd)
        proj_path = str(get_memory_file_path(workdir=wd))
        entries = list(data.get("project") or [])
        return {
            "ok": True,
            "path": proj_path,
            "entries": entries,
            "project_path": proj_path,
            "project_entries": entries,
        }

    @app.post("/api/memory/add")
    def api_memory_add(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.memory import add_memory_entry
        content = str((payload or {}).get("content") or "").strip()
        if not content:
            raise HTTPException(status_code=400, detail="Memory content is required")
        res = add_memory_entry(str(state["workdir"]), content)
        ok = bool(res.get("success", False))
        msg = str(res.get("error") or ("Saved to project memory" if ok else "Failed to save memory"))
        return {"ok": ok, "message": msg, **api_memory_get()}

    @app.post("/api/memory/remove")
    def api_memory_remove(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.memory import remove_memory_entry
        idx_raw = (payload or {}).get("index")
        q_raw = str((payload or {}).get("query") or "")
        res = remove_memory_entry(
            str(state["workdir"]),
            index=int(idx_raw) if idx_raw is not None else 0,
            query=q_raw,
        )
        ok = bool(res.get("success", False))
        msg = str(res.get("error") or ("Removed memory entry" if ok else "Failed to remove memory entry"))
        return {"ok": ok, "message": msg, **api_memory_get()}

    @app.post("/api/memory/clear")
    def api_memory_clear(payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        from cmdai.core.memory import clear_memory
        _ = payload
        res = clear_memory(str(state["workdir"]))
        return {"ok": bool(res.get("success", True)), "message": "Project memory cleared", **api_memory_get()}

    @app.get("/api/extensions/custom")
    def api_custom_extensions_get() -> Dict[str, Any]:
        from cmdai.core.custom_extensions import list_custom_commands, load_hooks
        wd = str(state["workdir"])
        return {"ok": True, "commands": list_custom_commands(wd), "hooks": load_hooks(wd)}

    @app.post("/api/extensions/custom/expand")
    def api_custom_command_expand(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.custom_extensions import get_custom_command_body
        body = get_custom_command_body(str(state["workdir"]), str(payload.get("name") or "").lstrip("/"), str(payload.get("arg") or ""))
        return {"ok": body is not None, "prompt": body or ""}

    @app.post("/api/extensions/custom/command")
    def api_custom_command_save(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.custom_extensions import list_custom_commands, save_custom_command
        name = str((payload or {}).get("name") or "").strip()
        content = str((payload or {}).get("content") or "").strip()
        if not name or not content:
            raise HTTPException(status_code=400, detail="Command name and content required")
        wd = str(state["workdir"])
        out_p = save_custom_command(wd, name, content)
        return {"ok": True, "path": out_p, "commands": list_custom_commands(wd)}

    @app.post("/api/extensions/custom/hook")
    def api_custom_hook_add(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.custom_extensions import HOOK_EVENTS, add_hook, apply_hook_preset, load_hooks
        p = payload or {}
        wd = str(state["workdir"])
        preset = str(p.get("preset") or "").strip()
        if preset:
            out_p = apply_hook_preset(wd, preset)
            if not out_p:
                raise HTTPException(status_code=400, detail=f"Unknown hook preset: {preset}")
            return {"ok": True, "path": out_p, "hooks": load_hooks(wd)}
        ev = str(p.get("event") or "PostToolUse").strip()
        if ev not in HOOK_EVENTS:
            ev = "PostToolUse"
        default_matcher = "*" if ev in ("SessionStart", "Stop") else "write|edit"
        matcher = str(p.get("matcher") or "").strip() or default_matcher
        command = str(p.get("command") or "").strip()
        if not command:
            raise HTTPException(status_code=400, detail="Hook command is required")
        out_p = add_hook(wd, ev, matcher, command)
        return {"ok": True, "path": out_p, "hooks": load_hooks(wd)}

    def _disabled_plugins_set() -> set[str]:
        mgr = _load_merged_settings(state["workdir"], resolved_root)
        raw = (mgr.config or {}).get("disabled_plugins") or []
        return {str(x).strip().lower() for x in raw if str(x).strip()}

    @app.get("/api/plugins")
    def api_plugins_list() -> Dict[str, Any]:
        from cmdai.core.plugins import discover_plugins
        return {"ok": True, "plugins": discover_plugins(str(state["workdir"]), disabled_plugins=_disabled_plugins_set())}

    @app.post("/api/plugins/toggle")
    def api_plugins_toggle(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.plugins import discover_plugins, set_plugin_enabled
        pid = str((payload or {}).get("id") or "").strip()
        enabled = bool((payload or {}).get("enabled", True))
        if not pid:
            raise HTTPException(status_code=400, detail="Plugin id required")
        ok = set_plugin_enabled(pid, enabled, base_dir=str(resolved_root))
        return {"ok": ok, "plugins": discover_plugins(str(state["workdir"]), disabled_plugins=_disabled_plugins_set())}

    @app.post("/api/plugins/create")
    def api_plugins_create(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.plugins import create_sample_plugin, discover_plugins
        name = str((payload or {}).get("name") or "").strip()
        desc = str((payload or {}).get("description") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Plugin name required")
        p_path = create_sample_plugin(str(state["workdir"]), name, description=desc)
        return {"ok": True, "path": p_path, "plugins": discover_plugins(str(state["workdir"]), disabled_plugins=_disabled_plugins_set())}

    @app.post("/api/plugins/delete")
    def api_plugins_delete(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.plugins import delete_plugin, discover_plugins
        raw_p = str((payload or {}).get("path") or "").strip()
        if not raw_p:
            raise HTTPException(status_code=400, detail="Plugin path required")
        norm_p = raw_p.replace("\\", "/")
        if "/.cmdaicode/plugins/" not in norm_p and "/.cmdai/plugins/" not in norm_p:
            raise HTTPException(status_code=403, detail="Invalid plugin directory path")
        ok = delete_plugin(raw_p)
        return {"ok": ok, "plugins": discover_plugins(str(state["workdir"]), disabled_plugins=_disabled_plugins_set())}

    @app.get("/api/releases")
    async def api_releases_get(refresh: bool = False) -> Dict[str, Any]:
        from cmdai.core.releases import get_display_version, get_releases
        rels, src = await asyncio.to_thread(get_releases, refresh)
        return {
            "ok": True,
            "current_version": get_display_version(str(resolved_root)),
            "source": src,
            "releases": rels[:15],
        }

    @app.get("/api/update/check")
    async def api_update_check() -> Dict[str, Any]:
        """What an update would install. Installs nothing."""
        from cmdai.core.updater import check_update

        offer = await asyncio.to_thread(check_update, str(resolved_root))
        state["update_offer"] = offer
        return {
            "ok": not offer.error,
            "error": offer.error,
            "available": bool(offer.items),
            "title": offer.title,
            "version_before": offer.version_before,
            "lines": offer.lines(),
            "approve": offer.approved,
        }

    @app.post("/api/update/run")
    async def api_update_run(payload: Dict[str, Any]) -> Dict[str, Any]:
        """Install the offer the user just saw: `approve` must repeat its commits."""
        from cmdai.core.updater import run_update

        offer = state.pop("update_offer", None)
        if offer is None or not offer.items or payload.get("approve") != offer.approved:
            raise HTTPException(status_code=409, detail="Check for updates again and confirm the changes.")

        steps_log: List[Dict[str, str]] = []
        msgs_log: List[str] = []

        class _WebReporter:
            def step(self, label, work_fn, min_time=0.0, timeout=180.0, header="", gap=0.0):
                try:
                    status, detail = work_fn()
                except Exception as exc:
                    status, detail = "FAIL", str(exc)
                steps_log.append({"label": str(label), "status": str(status), "detail": str(detail or "")})
                return status, detail

            def message(self, text: str) -> None:
                msgs_log.append(str(text))

            def finish(self, text: str) -> None:
                msgs_log.append(str(text))

        res = await asyncio.to_thread(run_update, str(resolved_root), _WebReporter(), offer=offer)
        return {
            "ok": bool(getattr(res, "ok", False)),
            "version_before": str(getattr(res, "version_before", "") or ""),
            "version_after": str(getattr(res, "version_after", "") or ""),
            "steps": steps_log,
            "messages": msgs_log,
        }

    @app.get("/api/hf/files")
    async def api_hf_files(repo_id: str = Query(...)) -> Dict[str, Any]:
        from cmdai.core.hf_hub import get_system_ram_gb, list_repo_gguf_files
        files = await asyncio.to_thread(list_repo_gguf_files, repo_id)
        return {"ok": True, "repo_id": repo_id, "ram_gb": round(get_system_ram_gb(), 1), "files": files}

    @app.post("/api/hf/download")
    def api_hf_download(payload: Dict[str, Any]) -> Dict[str, Any]:
        from cmdai.core.hf_hub import download_gguf_model
        repo_id = str((payload or {}).get("repo_id") or "").strip()
        filename = str((payload or {}).get("filename") or "").strip()
        if not repo_id or not filename:
            raise HTTPException(status_code=400, detail="repo_id and filename are required")
        dl = state["hf_download"]
        if dl.get("running"):
            return {"ok": False, "error": "Another GGUF download is already running.", **dl}
        dl.update({"running": True, "repo_id": repo_id, "filename": filename, "pct": 0.0, "status": "starting", "error": "", "path": ""})

        def _dl_worker():
            try:
                def _on_prog(info: Dict[str, Any]):
                    dl["pct"] = round(float(info.get("percent") or 0.0), 1)
                    dl["status"] = f"{dl['pct']}% ({round(float(info.get('speed_bps') or 0) / (1024 * 1024), 1)} MB/s)"
                dest = download_gguf_model(repo_id, filename, on_progress=_on_prog)
                dl.update({"running": False, "pct": 100.0, "status": "completed", "path": dest})
            except Exception as exc:
                dl.update({"running": False, "status": "error", "error": str(exc)})

        threading.Thread(target=_dl_worker, daemon=True).start()
        return {"ok": True, **dl}

    @app.get("/api/hf/download/status")
    def api_hf_download_status() -> Dict[str, Any]:
        return {"ok": True, **state["hf_download"]}

    @app.get("/api/context/inspect")
    def api_context_inspect(session_id: str = Query("")) -> Dict[str, Any]:
        from cmdai.agent.runner import get_agent_system_prompt, inspect_project_rules
        from cmdai.core.memory import format_memory_for_prompt
        from cmdai.core.resource_limits import estimate_token_count, get_dynamic_context_limit

        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        cfg = mgr.config or {}
        provider = str(cfg.get("default_provider") or "openrouter")
        model = str(cfg.get("default_model") or "")
        from cmdai.core.system_prompts import with_active_prompt
        sys_p = with_active_prompt(cfg, get_agent_system_prompt(
            str(wd), mode=_normalize_mode((cfg.get("agent") or {}).get("mode")),
            native_tools=provider not in ("local_gguf", "localllmapi"),
        ))
        rules_info = inspect_project_rules(wd)
        mem_txt = format_memory_for_prompt(str(wd)) or ""

        msgs: List[Dict[str, Any]] = []
        if session_id:
            loaded = SessionManager(project_dir=str(wd)).load_session(session_id)
            if loaded and isinstance(loaded.get("messages"), list):
                msgs = list(loaded["messages"])

        sys_toks = estimate_token_count([{"role": "system", "content": sys_p}]) if sys_p else 0
        msg_toks = estimate_token_count(msgs) if msgs else 0
        mem_toks = max(0, len(mem_txt) // 4) if mem_txt else 0
        rules_toks = int(rules_info.get("tokens") or 0)
        cap_obj = get_model_capability(model, provider) if model else None
        try:
            limit = int(get_dynamic_context_limit(model_id=model, provider_id=provider, workdir=str(wd)) or 0) if model else 0
        except Exception:
            limit = 0
        if limit <= 0 and cap_obj is not None:
            limit = int(getattr(cap_obj, "context_length", 0) or getattr(cap_obj, "context_limit", 0) or 0)
        if limit <= 0:
            limit = 32768
        total = sys_toks + msg_toks + mem_toks
        return {
            "ok": True,
            "model": model,
            "provider": provider,
            "limit": limit,
            "total_tokens": total,
            "pct": round(min(100.0, (total / max(1, limit)) * 100.0), 1),
            "compact_at": max(50, min(99, int((cfg.get("session") or {}).get("auto_compact_threshold") or 97))),
            "breakdown": [
                {"label": "System Prompt & Tools", "tokens": sys_toks},
                {"label": "Conversation Messages", "tokens": msg_toks},
                {"label": "Project AGENTS.md", "tokens": rules_toks},
                {"label": "Persistent Memory", "tokens": mem_toks},
            ],
        }

    @app.get("/api/usage")
    def api_usage_get() -> Dict[str, Any]:
        """Return all-time CLI usage ledger summed from `app/usage_stats.json`."""
        app_root = Path(__file__).resolve().parents[3]
        cand_paths = [
            app_root / "app" / "usage_stats.json",
            resolved_root / "app" / "usage_stats.json",
        ]
        ledger: Dict[str, Any] = {}
        for p in cand_paths:
            if p.is_file():
                try:
                    ledger = json.loads(p.read_text(encoding="utf-8"))
                    break
                except Exception:
                    continue
        days = ledger.get("days") or {}
        in_tok = out_tok = sessions = tool_calls = messages = speed_cnt = 0
        speed_sum = 0.0
        models_agg: Dict[str, Dict[str, Any]] = {}
        day_totals: Dict[str, int] = {}
        for day_key, b in days.items():
            if not isinstance(b, dict):
                continue
            di = int(b.get("tokens_in") or 0)
            do = int(b.get("tokens_out") or 0)
            in_tok += di
            out_tok += do
            day_totals[day_key] = di + do
            sessions += int(b.get("sessions") or 0)
            tool_calls += int(b.get("tools_run") or 0)
            messages += int(b.get("messages") or 0)
            speed_sum += float(b.get("speed_sum") or 0.0)
            speed_cnt += int(b.get("speed_count") or 0)
            for mk, mv in (b.get("models") or {}).items():
                if not isinstance(mv, dict):
                    continue
                name = str(mv.get("model_id") or mk)
                mtok = int(mv.get("tokens_in") or 0) + int(mv.get("tokens_out") or 0)
                cur = models_agg.setdefault(name, {"name": name, "tokens": 0, "sessions": 0})
                cur["tokens"] += mtok
                cur["sessions"] += int(mv.get("sessions") or 0)
        models_list = sorted(models_agg.values(), key=lambda x: x["tokens"], reverse=True)
        best_streak = run = 0
        prev = None
        for key in sorted(day_totals):
            try:
                day = datetime.date.fromisoformat(key)
            except ValueError:
                continue
            run = run + 1 if prev is not None and (day - prev).days == 1 else 1
            best_streak = max(best_streak, run)
            prev = day
        return {
            "ok": True,
            "total_tokens": in_tok + out_tok,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "sessions": sessions,
            "tool_calls": tool_calls,
            "messages": messages,
            "active_days": len(days),
            "best_streak": best_streak,
            "avg_speed": round(speed_sum / speed_cnt, 1) if speed_cnt else 0.0,
            "favorite_model": models_list[0]["name"] if models_list else "active",
            "models": models_list[:15],
            "days": day_totals,
        }

    @app.get("/api/stats")
    def api_stats_get(session_id: str = Query("")) -> Dict[str, Any]:
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        cfg = mgr.config or {}
        loaded = SessionManager(project_dir=str(wd)).load_session(session_id) if session_id else None
        msgs = list((loaded or {}).get("messages") or [])
        transcript = list((loaded or {}).get("transcript") or [])
        user_turns = sum(1 for m in msgs if isinstance(m, dict) and m.get("role") == "user")
        tool_calls = sum(1 for t in transcript if isinstance(t, dict) and t.get("kind") in ("tool", "tool_result"))
        toks = (loaded or {}).get("tokens") or {}
        return {
            "ok": True,
            "session_id": session_id,
            "title": str((loaded or {}).get("title") or "Current Workspace"),
            "provider": str(cfg.get("default_provider") or ""),
            "model": str((loaded or {}).get("model_id") or cfg.get("default_model") or ""),
            "mode": _normalize_mode((cfg.get("agent") or {}).get("mode")),
            "workdir": str(wd),
            "user_turns": user_turns,
            "message_count": len(msgs),
            "tool_calls": tool_calls,
            "tokens_in": int(toks.get("input") or 0),
            "tokens_out": int(toks.get("output") or 0),
            "tokens_total": int(toks.get("total") or 0),
        }

    @app.get("/api/tools/catalog")
    def api_tools_catalog() -> Dict[str, Any]:
        from cmdai.agent.tool_specs import TOOL_DEFINITIONS
        wd: Path = state["workdir"]
        mgr = _load_merged_settings(wd, resolved_root)
        perms = (mgr.config or {}).get("permissions") or {}
        items: List[Dict[str, Any]] = []
        for td in TOOL_DEFINITIONS:
            if not isinstance(td, dict):
                continue
            nm = str(td.get("name") or "")
            raw_pol = perms.get(nm, "ask" if nm in ("write", "edit", "multi_edit", "command", "browser") else "allow")
            if isinstance(raw_pol, dict):
                raw_pol = raw_pol.get("*", "ask")
            items.append({
                "name": nm,
                "description": str(td.get("description") or ""),
                "policy": str(raw_pol),
            })
        return {"ok": True, "tools": items}

    @app.get("/api/share/status")
    def api_share_status() -> Dict[str, Any]:
        from cmdai.core.tunnel import find_cloudflared, get_rust_web_binary
        active = [
            rec for rec in state["share_procs"]
            if rec.get("proc") is not None and rec["proc"].poll() is None
        ]
        state["share_procs"] = active
        return {
            "ok": True,
            "cloudflared_installed": bool(find_cloudflared()),
            "rust_web_ready": bool(get_rust_web_binary()),
            "active_count": len(active),
            "active": [{"mode": r["mode"], "pin": r.get("pin", ""), "title": r.get("title", "")} for r in active],
        }

    @app.post("/api/share/launch")
    def api_share_launch(payload: Dict[str, Any]) -> Dict[str, Any]:
        import secrets
        from cmdai.core.exporter import export_session_to_html
        from cmdai.core.tunnel import find_cloudflared, launch_tunnel_terminal, write_temp_share_html

        mode = str((payload or {}).get("mode") or "share").strip().lower()
        if mode not in ("tunnel", "share", "live"):
            raise HTTPException(status_code=400, detail="mode must be tunnel, share, or live")
        if not find_cloudflared():
            return {"ok": False, "error": "cloudflared is not installed yet. Run /tunnel in CLI once or install cloudflared."}

        wd: Path = state["workdir"]
        sid = str((payload or {}).get("session_id") or "").strip()
        tok = secrets.token_urlsafe(18)
        pin = f"{secrets.randbelow(1_000_000):06d}" if mode == "tunnel" else ""
        share_html_path = ""
        title = "CMDAI CODE"

        if mode == "share":
            sm = SessionManager(project_dir=str(wd))
            loaded = sm.load_session(sid) if sid else None
            if not loaded:
                sessions = sm.list_sessions(str(wd)) or []
                if sessions:
                    sid = str(sessions[0].get("id") or "")
                    loaded = sm.load_session(sid)
            if not loaded:
                return {"ok": False, "error": "No saved conversation found to share yet."}
            title = str(loaded.get("title") or "CMDAI Session")
            tmp_target = write_temp_share_html("", session_id=sid or "session")
            share_html_path = export_session_to_html(
                session_id=sid or "session",
                messages=list(loaded.get("messages") or []),
                stats=dict(loaded.get("stats") or {}),
                model_id=str(loaded.get("model_id") or ""),
                workdir=str(wd),
                output_path=tmp_target,
            )

        proc = launch_tunnel_terminal(
            mode=mode,
            token=tok,
            pin=pin,
            share_html_path=share_html_path,
            session_title=title,
            session_id=sid,
        )
        state["share_procs"].append({"mode": mode, "pin": pin, "title": title, "proc": proc})
        return {"ok": True, "mode": mode, "pin": pin, "title": title}

    @app.post("/api/share/stop")
    def api_share_stop() -> Dict[str, Any]:
        stopped = 0
        for rec in list(state["share_procs"]):
            p = rec.get("proc")
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                    stopped += 1
                except Exception:
                    pass
        state["share_procs"] = []
        return {"ok": True, "stopped": stopped}

    register_cli_parity(app, state, resolved_root, _load_merged_settings)
    register_automations(app)

    ui_dir = resolved_root / "web" / "ui"
    if not ui_dir.is_dir():
        ui_dir = resolved_root / "desktop" / "ui"
    if ui_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(ui_dir), html=True), name="desktop_ui")

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="CMDAI CODE Desktop Bridge Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--workdir", default=str(_APP_ROOT))
    args = parser.parse_args()

    # Out of the environment, or every command the agent starts would inherit it.
    token = os.environ.pop(BRIDGE_TOKEN_ENV, "").strip()
    if not token:
        token = new_token()
        print(f"Access token (send it as X-CMDAI-Token): {token}", flush=True)
    app = create_app(app_root=_APP_ROOT, workdir=Path(args.workdir), auth_token=token)
    start_when_due()

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
