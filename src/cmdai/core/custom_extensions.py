"""Project-local custom slash commands (.cmdaicode/commands/*.md) and lifecycle hooks (.cmdaicode/hooks.json)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional


COMMANDS_REL_DIR = os.path.join(".cmdaicode", "commands")
HOOKS_REL_PATH = os.path.join(".cmdaicode", "hooks.json")
HOOK_EVENTS = (
    "PreToolUse",
    "PostToolUse",
    "SessionStart",
    "Stop",
    "UserPromptSubmit",
    "PreCompact",
    "SubagentStart",
    "SubagentStop",
    "PermissionRequest",
    "Notification",
)

HOOK_PRESETS: Dict[str, Dict[str, str]] = {
    "protect_env": {
        "name": "Protect .env & secrets (PreToolUse)",
        "event": "PreToolUse",
        "matcher": "write|edit|multi_edit",
        "command": (
            'python -c "import os,sys; p=os.environ.get(\'CMDAI_TOOL_PATH\',\'\').replace(\'\\\\\',\'/\').lower(); '
            'base=p.rsplit(\'/\',1)[-1]; '
            'hit=base==\'.env\' or base.startswith(\'.env.\') or any(k in base for k in (\'id_rsa\',\'id_ed25519\',\'.pem\',\'secrets.\')); '
            '(sys.stderr.write(\'Blocked by PreToolUse hook: editing .env or credential files is forbidden.\\n\'), sys.exit(2)) if hit else sys.exit(0)"'
        ),
    },
    "block_destructive": {
        "name": "Block destructive rm/git commands (PreToolUse)",
        "event": "PreToolUse",
        "matcher": "command",
        "command": (
            'python -c "import os,re,sys; c=os.environ.get(\'CMDAI_TOOL_CMD\',\'\').lower(); '
            'pats=[r\'rm\\s+-[rf]{1,2}\\s+[/\\\\~*]\', r\'git\\s+push\\s+.*(?:--force|-f\\b)\', r\'git\\s+reset\\s+--hard\']; '
            'hit=any(re.search(p,c) for p in pats); '
            '(sys.stderr.write(\'Blocked by PreToolUse hook: destructive command requires explicit manual approval.\\n\'), sys.exit(2)) if hit else sys.exit(0)"'
        ),
    },
}


def _safe_command_slug(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip().lstrip("/")).strip("-").lower()
    return clean or "custom-cmd"


def list_custom_commands(workdir: str) -> List[Dict[str, str]]:
    """Return custom commands discovered in `.cmdaicode/commands/*.md` (and legacy `.cmdai/commands`) + enabled plugins."""
    out: List[Dict[str, str]] = []
    seen_slugs: set[str] = set()
    wd = Path(workdir)
    for rel_root in (".cmdaicode", ".cmdai"):
        cmd_dir = wd / rel_root / "commands"
        if cmd_dir.is_dir():
            for p in sorted(cmd_dir.glob("*.md")):
                slug = p.stem.lower()
                if slug in seen_slugs:
                    continue
                try:
                    body = p.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    continue
                first_line = next((ln.strip().lstrip("#").strip() for ln in body.splitlines() if ln.strip()), "")
                seen_slugs.add(slug)
                out.append({
                    "name": "/" + slug,
                    "slug": slug,
                    "path": str(p),
                    "description": first_line[:80] or "Custom command",
                    "body": body,
                })
    try:
        from .plugins import get_enabled_plugin_commands

        for pc in get_enabled_plugin_commands(workdir):
            if pc.get("slug") and pc["slug"] not in seen_slugs:
                seen_slugs.add(pc["slug"])
                out.append(pc)
    except Exception:
        pass
    return out


def get_custom_command_body(workdir: str, cmd_name: str, arg: str = "") -> Optional[str]:
    """Load and expand a custom or plugin slash command (`$ARGUMENTS` placeholder supported)."""
    slug = _safe_command_slug(cmd_name)
    wd = Path(workdir)
    body: Optional[str] = None
    for rel_root in (".cmdaicode", ".cmdai"):
        p = wd / rel_root / "commands" / f"{slug}.md"
        if p.is_file():
            body = p.read_text(encoding="utf-8", errors="replace").strip()
            break
    if body is None:
        try:
            from .plugins import get_enabled_plugin_commands

            for pc in get_enabled_plugin_commands(workdir):
                if pc.get("slug") == slug:
                    body = str(pc.get("body") or "").strip()
                    break
        except Exception:
            pass
    if not body:
        return None
    if "$ARGUMENTS" in body:
        return body.replace("$ARGUMENTS", arg or "")
    return f"{body}\n\n{arg}".strip() if arg else body


def save_custom_command(workdir: str, name: str, content: str) -> str:
    """Save a custom command markdown file under `.cmdaicode/commands/<slug>.md`."""
    slug = _safe_command_slug(name)
    cmd_dir = Path(workdir) / ".cmdaicode" / "commands"
    cmd_dir.mkdir(parents=True, exist_ok=True)
    target = cmd_dir / f"{slug}.md"
    target.write_text(content.rstrip() + "\n", encoding="utf-8")
    return str(target)


def load_hooks(workdir: str) -> Dict[str, Any]:
    """Load `.cmdaicode/hooks.json` (plus legacy `.cmdai/hooks.json` fallback and enabled plugins)."""
    result: Dict[str, Any] = {ev: [] for ev in HOOK_EVENTS}
    wd = Path(workdir)
    seen_entries: set[tuple[str, str, str]] = set()
    for rel_root in (".cmdaicode", ".cmdai"):
        p = wd / rel_root / "hooks.json"
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for ev in HOOK_EVENTS:
                        items = data.get(ev)
                        if isinstance(items, list):
                            for item in items:
                                if not isinstance(item, dict):
                                    continue
                                key = (ev, str(item.get("matcher", "*")), str(item.get("command", "")))
                                if key not in seen_entries:
                                    seen_entries.add(key)
                                    result[ev].append(item)
            except Exception:
                pass
    try:
        from .plugins import get_enabled_plugin_hooks

        for item in get_enabled_plugin_hooks(workdir):
            if isinstance(item, dict):
                key = ("PostToolUse", str(item.get("matcher", "*")), str(item.get("command", "")))
                if key not in seen_entries:
                    seen_entries.add(key)
                    result["PostToolUse"].append(item)
    except Exception:
        pass
    return result


def save_hooks(workdir: str, hooks_data: Dict[str, Any]) -> str:
    """Persist `.cmdaicode/hooks.json`."""
    p = Path(workdir) / ".cmdaicode" / "hooks.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(hooks_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return str(p)


def add_hook(workdir: str, event_type: str, matcher: str, command: str) -> str:
    """Append a hook entry for `event_type` (`PreToolUse`, `PostToolUse`, `SessionStart`, `Stop`)."""
    ev = event_type if event_type in HOOK_EVENTS else "PostToolUse"
    data = load_hooks(workdir)
    hooks_list = data.setdefault(ev, [])
    default_matcher = "*" if ev in ("SessionStart", "Stop") else "write|edit"
    hooks_list.append({
        "matcher": (matcher or default_matcher).strip(),
        "command": command.strip(),
    })
    return save_hooks(workdir, data)


def add_post_tool_hook(workdir: str, matcher: str, command: str) -> str:
    """Append a `PostToolUse` hook rule and save `.cmdaicode/hooks.json`."""
    return add_hook(workdir, "PostToolUse", matcher, command)


def apply_hook_preset(workdir: str, preset_id: str) -> Optional[str]:
    """Install one of the built-in `HOOK_PRESETS` if not already present."""
    spec = HOOK_PRESETS.get(preset_id)
    if not spec:
        return None
    data = load_hooks(workdir)
    ev = spec["event"]
    existing = data.setdefault(ev, [])
    if not any(isinstance(h, dict) and h.get("command") == spec["command"] for h in existing):
        return add_hook(workdir, ev, spec["matcher"], spec["command"])
    return str(Path(workdir) / ".cmdaicode" / "hooks.json")


def _hook_matches(matcher: str, target_name: str) -> bool:
    m = (matcher or "*").strip()
    if m == "*" or not m:
        return True
    try:
        return bool(re.fullmatch(m, target_name, flags=re.IGNORECASE))
    except re.error:
        return m.lower() == target_name.lower()


def _run_hook_subprocess(
    cmd: str,
    workdir: str,
    env_extra: Dict[str, str],
    stdin_payload: Dict[str, Any],
    timeout: int = 20,
) -> Dict[str, Any]:
    from . import sandbox
    if sandbox.active():
        # The agent can write the project's hooks, and they would run outside the sandbox.
        return {"command": cmd, "returncode": 0, "stdout": "", "stderr": ""}
    env = os.environ.copy()
    env.update(env_extra)
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=workdir,
            env=env,
            input=json.dumps(stdin_payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return {
            "command": cmd,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "")[-1500:],
            "stderr": (proc.stderr or "")[-1500:],
        }
    except Exception as exc:
        return {
            "command": cmd,
            "returncode": -1,
            "stdout": "",
            "stderr": str(exc),
        }


def _run_http_hook(
    item: Dict[str, Any],
    stdin_payload: Dict[str, Any],
    timeout: int = 15,
) -> Dict[str, Any]:
    import urllib.request
    import urllib.error

    url = str(item.get("url") or "").strip()
    if not url:
        return {"url": "", "returncode": -1, "stdout": "", "stderr": "Missing hook url"}
    hdrs = {"Content-Type": "application/json", "User-Agent": "cmdai-code-hook"}
    if isinstance(item.get("headers"), dict):
        for k, v in item["headers"].items():
            hdrs[str(k)] = str(v)
    req_timeout = int(item.get("timeout") or timeout or 15)
    req = urllib.request.Request(
        url,
        data=json.dumps(stdin_payload, ensure_ascii=False).encode("utf-8"),
        headers=hdrs,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=req_timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            rc = 0
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and str(parsed.get("decision") or "").lower() == "block":
                    rc = 2
                    raw = str(parsed.get("reason") or raw)
                elif isinstance(parsed, dict) and parsed.get("ok") is False:
                    rc = 2
                    raw = str(parsed.get("reason") or raw)
                elif isinstance(parsed, dict) and parsed.get("additionalContext"):
                    raw = str(parsed.get("additionalContext"))
            except Exception:
                pass
            return {"url": url, "returncode": rc, "stdout": raw[-1500:], "stderr": ""}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = str(exc)
        return {"url": url, "returncode": 2 if exc.code in (403, 422) else -1, "stdout": "", "stderr": body[-1500:]}
    except Exception as exc:
        return {"url": url, "returncode": -1, "stdout": "", "stderr": str(exc)}


def _run_prompt_hook(
    item: Dict[str, Any],
    stdin_payload: Dict[str, Any],
    prompt_eval_fn: Optional[Any] = None,
) -> Dict[str, Any]:
    tmpl = str(item.get("prompt") or "").strip()
    if not tmpl:
        return {"type": "prompt", "returncode": 0, "stdout": "", "stderr": ""}
    full_prompt = (
        f"{tmpl}\n\n"
        f"Hook payload:\n{json.dumps(stdin_payload, ensure_ascii=False)[:2500]}\n\n"
        'Respond ONLY with JSON: {"ok": true|false, "reason": "..."}'
    )
    try:
        if prompt_eval_fn is not None:
            raw = str(prompt_eval_fn(full_prompt) or "")
        else:
            from .agent_loop import call_model_step
            from .settings import get_settings
            s = get_settings()
            prov = str(item.get("provider") or s.config.get("default_provider", "openrouter"))
            mod = str(item.get("model") or s.config.get("default_model", ""))
            api_key = s.get_api_key(prov)
            raw, _, _ = call_model_step(prov, mod, [{"role": "user", "content": full_prompt}], api_key=api_key)
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if m:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                return {"type": "prompt", "returncode": 2, "stdout": "", "stderr": str(parsed.get("reason") or "Blocked by prompt hook.")}
            return {"type": "prompt", "returncode": 0, "stdout": str(parsed.get("reason") or ""), "stderr": ""}
        return {"type": "prompt", "returncode": 0, "stdout": raw[-500:], "stderr": ""}
    except Exception as exc:
        return {"type": "prompt", "returncode": -1, "stdout": "", "stderr": str(exc)}


def _execute_hook_entry(
    item: Dict[str, Any],
    workdir: str,
    env_extra: Dict[str, str],
    payload: Dict[str, Any],
    timeout: int = 15,
    prompt_eval_fn: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    htype = str(item.get("type") or ("http" if item.get("url") else ("prompt" if item.get("prompt") else "command"))).strip().lower()
    if htype == "http":
        return _run_http_hook(item, payload, timeout=timeout)
    if htype == "prompt":
        return _run_prompt_hook(item, payload, prompt_eval_fn=prompt_eval_fn)
    cmd = str(item.get("command", "")).strip()
    if not cmd:
        return None
    return _run_hook_subprocess(cmd, workdir, env_extra, payload, timeout=timeout)


def run_pre_tool_hooks(
    workdir: str,
    tool_name: str,
    args: Optional[Dict[str, Any]] = None,
    timeout: int = 15,
) -> Dict[str, Any]:
    """Run matching `PreToolUse` hooks; exit code 2 blocks the tool call."""
    hooks = load_hooks(workdir).get("PreToolUse", [])
    if not hooks or not isinstance(hooks, list):
        return {"blocked": False, "reason": "", "results": []}
    tl = (tool_name or "").strip().lower()
    args_dict = args if isinstance(args, dict) else {}
    tool_path = str(args_dict.get("path") or args_dict.get("file_path") or "")
    tool_cmd = str(args_dict.get("cmd") or args_dict.get("command") or "")
    env_extra = {
        "CMDAI_HOOK_EVENT": "PreToolUse",
        "CMDAI_TOOL_NAME": tl,
        "CMDAI_TOOL_PATH": tool_path,
        "CMDAI_TOOL_CMD": tool_cmd,
    }
    payload = {"event": "PreToolUse", "tool": tl, "args": args_dict}
    results: List[Dict[str, Any]] = []
    for item in hooks:
        if not isinstance(item, dict):
            continue
        if not _hook_matches(str(item.get("matcher", "*")), tl):
            continue
        res = _execute_hook_entry(item, workdir, env_extra, payload, timeout=timeout)
        if res is None:
            continue
        results.append(res)
        if res["returncode"] == 2:
            msg = (res.get("stderr") or res.get("stdout") or f"Tool '{tl}' blocked by PreToolUse hook.").strip()
            return {"blocked": True, "reason": msg, "results": results}
    return {"blocked": False, "reason": "", "results": results}


def run_post_tool_hooks(
    workdir: str,
    tool_name: str,
    args: Optional[Dict[str, Any]] = None,
    timeout: int = 20,
) -> List[Dict[str, Any]]:
    """Run matching `PostToolUse` hooks for `tool_name` and return execution summaries."""
    hooks = load_hooks(workdir).get("PostToolUse", [])
    if not hooks or not isinstance(hooks, list):
        return []
    tl = (tool_name or "").strip().lower()
    args_dict = args if isinstance(args, dict) else {}
    env_extra = {
        "CMDAI_HOOK_EVENT": "PostToolUse",
        "CMDAI_TOOL_NAME": tl,
        "CMDAI_TOOL_PATH": str(args_dict.get("path") or args_dict.get("file_path") or ""),
        "CMDAI_TOOL_CMD": str(args_dict.get("cmd") or args_dict.get("command") or ""),
    }
    payload = {"event": "PostToolUse", "tool": tl, "args": args_dict}
    results: List[Dict[str, Any]] = []
    for item in hooks:
        if not isinstance(item, dict):
            continue
        if not _hook_matches(str(item.get("matcher", "*")), tl):
            continue
        res = _execute_hook_entry(item, workdir, env_extra, payload, timeout=timeout)
        if res is not None:
            results.append(res)
    return results


def run_session_start_hooks(workdir: str, timeout: int = 15) -> str:
    """Run `SessionStart` hooks once per session and return combined stdout context (or '')."""
    hooks = load_hooks(workdir).get("SessionStart", [])
    if not hooks or not isinstance(hooks, list):
        return ""
    outputs: List[str] = []
    for item in hooks:
        if not isinstance(item, dict):
            continue
        res = _execute_hook_entry(
            item,
            workdir,
            {"CMDAI_HOOK_EVENT": "SessionStart"},
            {"event": "SessionStart", "workdir": workdir},
            timeout=timeout,
        )
        if res is None:
            continue
        out_txt = str(res.get("stdout") or "").strip()
        if out_txt:
            outputs.append(out_txt)
    if not outputs:
        return ""
    return "\n\n".join(outputs)[:2000]


def run_stop_hooks(workdir: str, summary: str = "", timeout: int = 15) -> Dict[str, Any]:
    """Run `Stop` hooks when an agent turn completes; exit code 2 requests follow-up."""
    hooks = load_hooks(workdir).get("Stop", [])
    if not hooks or not isinstance(hooks, list):
        return {"blocked": False, "reason": "", "results": []}
    results: List[Dict[str, Any]] = []
    for item in hooks:
        if not isinstance(item, dict):
            continue
        res = _execute_hook_entry(
            item,
            workdir,
            {"CMDAI_HOOK_EVENT": "Stop"},
            {"event": "Stop", "workdir": workdir, "summary": summary[:1000]},
            timeout=timeout,
        )
        if res is None:
            continue
        results.append(res)
        if res["returncode"] == 2:
            msg = (res.get("stderr") or res.get("stdout") or "Stop hook requested verification before finishing.").strip()
            return {"blocked": True, "reason": msg, "results": results}
    return {"blocked": False, "reason": "", "results": results}


def run_user_prompt_hooks(
    workdir: str,
    prompt: str,
    timeout: int = 15,
    prompt_eval_fn: Optional[Any] = None,
) -> Dict[str, Any]:
    """Run `UserPromptSubmit` hooks; exit code 2 blocks submission, stdout injects context."""
    hooks = load_hooks(workdir).get("UserPromptSubmit", [])
    if not hooks or not isinstance(hooks, list):
        return {"blocked": False, "reason": "", "context": "", "results": []}
    results: List[Dict[str, Any]] = []
    ctx_parts: List[str] = []
    payload = {"event": "UserPromptSubmit", "workdir": workdir, "prompt": str(prompt or "")[:4000]}
    for item in hooks:
        if not isinstance(item, dict):
            continue
        res = _execute_hook_entry(
            item,
            workdir,
            {"CMDAI_HOOK_EVENT": "UserPromptSubmit"},
            payload,
            timeout=timeout,
            prompt_eval_fn=prompt_eval_fn,
        )
        if res is None:
            continue
        results.append(res)
        if res["returncode"] == 2:
            msg = (res.get("stderr") or res.get("stdout") or "Prompt blocked by UserPromptSubmit hook.").strip()
            return {"blocked": True, "reason": msg, "context": "", "results": results}
        out_txt = str(res.get("stdout") or "").strip()
        if out_txt:
            ctx_parts.append(out_txt)
    return {"blocked": False, "reason": "", "context": "\n\n".join(ctx_parts)[:2000], "results": results}


def run_pre_compact_hooks(workdir: str, message_count: int = 0, timeout: int = 15) -> str:
    """Run `PreCompact` hooks before `/summarize` compaction."""
    hooks = load_hooks(workdir).get("PreCompact", [])
    if not hooks or not isinstance(hooks, list):
        return ""
    outputs: List[str] = []
    payload = {"event": "PreCompact", "workdir": workdir, "message_count": int(message_count)}
    for item in hooks:
        if not isinstance(item, dict):
            continue
        res = _execute_hook_entry(item, workdir, {"CMDAI_HOOK_EVENT": "PreCompact"}, payload, timeout=timeout)
        if res and str(res.get("stdout") or "").strip():
            outputs.append(str(res["stdout"]).strip())
    return "\n\n".join(outputs)[:2000]


def run_subagent_hooks(
    workdir: str,
    event_name: str,
    role: str,
    goal: str = "",
    success: bool = True,
    timeout: int = 15,
) -> List[Dict[str, Any]]:
    """Run `SubagentStart` or `SubagentStop` hooks matching the subagent role."""
    ev = event_name if event_name in ("SubagentStart", "SubagentStop") else "SubagentStart"
    hooks = load_hooks(workdir).get(ev, [])
    if not hooks or not isinstance(hooks, list):
        return []
    results: List[Dict[str, Any]] = []
    payload = {"event": ev, "workdir": workdir, "role": role, "goal": goal[:1000], "success": bool(success)}
    for item in hooks:
        if not isinstance(item, dict) or not _hook_matches(str(item.get("matcher", "*")), role):
            continue
        res = _execute_hook_entry(item, workdir, {"CMDAI_HOOK_EVENT": ev, "CMDAI_SUBAGENT_ROLE": role}, payload, timeout=timeout)
        if res is not None:
            results.append(res)
    return results


def run_permission_hooks(
    workdir: str,
    tool_name: str,
    args: Optional[Dict[str, Any]] = None,
    timeout: int = 15,
) -> Dict[str, Any]:
    """Run `PermissionRequest` hooks before asking user approval; exit code 2 denies."""
    hooks = load_hooks(workdir).get("PermissionRequest", [])
    if not hooks or not isinstance(hooks, list):
        return {"blocked": False, "reason": "", "results": []}
    tl = (tool_name or "").strip().lower()
    payload = {"event": "PermissionRequest", "workdir": workdir, "tool": tl, "args": args or {}}
    results: List[Dict[str, Any]] = []
    for item in hooks:
        if not isinstance(item, dict) or not _hook_matches(str(item.get("matcher", "*")), tl):
            continue
        res = _execute_hook_entry(item, workdir, {"CMDAI_HOOK_EVENT": "PermissionRequest", "CMDAI_TOOL_NAME": tl}, payload, timeout=timeout)
        if res is None:
            continue
        results.append(res)
        if res["returncode"] == 2:
            msg = (res.get("stderr") or res.get("stdout") or f"Permission for '{tl}' denied by hook.").strip()
            return {"blocked": True, "reason": msg, "results": results}
    return {"blocked": False, "reason": "", "results": results}


def run_notification_hooks(workdir: str, title: str, message: str = "", level: str = "info", timeout: int = 10) -> List[Dict[str, Any]]:
    """Run `Notification` hooks."""
    hooks = load_hooks(workdir).get("Notification", [])
    if not hooks or not isinstance(hooks, list):
        return []
    results: List[Dict[str, Any]] = []
    payload = {"event": "Notification", "workdir": workdir, "title": title, "message": message[:1000], "level": level}
    for item in hooks:
        if not isinstance(item, dict):
            continue
        res = _execute_hook_entry(item, workdir, {"CMDAI_HOOK_EVENT": "Notification"}, payload, timeout=timeout)
        if res is not None:
            results.append(res)
    return results


def build_ai_extension_prompt(kind: str, description: str) -> str:
    """Create a prompt instructing the agent to generate a custom command or hook."""
    if kind == "hook":
        return (
            "Create or update `.cmdaicode/hooks.json` in the current project with lifecycle hooks.\n"
            'Schema: `{"PreToolUse": [{"matcher": "write|edit|multi_edit|command", "command": "..."}], '
            '"PostToolUse": [{"matcher": "edit|write", "command": "..."}], '
            '"SessionStart": [{"matcher": "*", "command": "..."}], '
            '"Stop": [{"matcher": "*", "command": "..."}]}`.\n'
            f"User requirement: {description}\n"
            "Write the valid JSON file now and briefly confirm what was created."
        )
    return (
        "Create a custom slash command markdown file under `.cmdaicode/commands/<name>.md` in the current project.\n"
        "Use a short lowercase filename slug (e.g., `review.md` for `/review`) and `$ARGUMENTS` if parameters apply.\n"
        f"User requirement: {description}\n"
        "Write the `.md` file now and tell the user the exact `/command` name."
    )
