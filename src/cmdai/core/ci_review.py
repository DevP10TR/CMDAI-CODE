"""CI/CD & GitHub PR Review runner (`cmdai code --ci review`)."""

from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from typing import Any, Dict, Optional

from .headless import run_headless

_READONLY_CI_TOOLS = ["read", "ls", "glob", "search", "code_search", "git_status", "git_diff", "bugs"]


def collect_pr_diff(workdir: str = ".", base_ref: str = "origin/main", max_chars: int = 40_000) -> str:
    """Collect git diff against `base_ref`, falling back to `HEAD~1` or unstaged diff."""
    abs_wd = os.path.abspath(workdir or ".")
    candidates = [
        ["git", "diff", f"{base_ref}...HEAD"],
        ["git", "diff", "HEAD~1..HEAD"],
        ["git", "diff", "HEAD"],
        ["git", "diff"],
    ]
    for cmd in candidates:
        try:
            proc = subprocess.run(
                cmd,
                cwd=abs_wd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if proc.returncode == 0 and (proc.stdout or "").strip():
                diff_txt = proc.stdout.strip()
                if len(diff_txt) > max_chars:
                    diff_txt = diff_txt[:max_chars] + "\n... [diff truncated]"
                return diff_txt
        except Exception:
            continue
    return ""


def post_github_pr_comment(body: str, pr_number: Optional[str] = None, repo: str = "") -> Dict[str, Any]:
    """Post a review comment on a GitHub PR via `gh` CLI or GitHub REST API."""
    clean_body = str(body or "").strip()
    if not clean_body:
        return {"ok": False, "error": "Empty review body."}

    gh_cmd = ["gh", "pr", "comment"]
    if pr_number:
        gh_cmd.append(str(pr_number))
    gh_cmd.extend(["--body", clean_body])
    try:
        proc = subprocess.run(gh_cmd, capture_output=True, text=True, timeout=20)
        if proc.returncode == 0:
            return {"ok": True, "method": "gh"}
    except Exception:
        pass

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    gh_repo = (repo or os.environ.get("GITHUB_REPOSITORY", "")).strip()
    pr_num = str(pr_number or os.environ.get("PR_NUMBER", "")).strip()
    if not (token and gh_repo and pr_num):
        return {"ok": False, "error": "Set GITHUB_TOKEN, GITHUB_REPOSITORY, and PR_NUMBER (or use gh CLI)."}

    url = f"https://api.github.com/repos/{gh_repo}/issues/{pr_num}/comments"
    req = urllib.request.Request(
        url,
        data=json.dumps({"body": clean_body}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "cmdai-code-ci",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return {"ok": 200 <= resp.status < 300, "method": "rest", "status": resp.status}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def run_ci_review(
    workdir: str = ".",
    base_ref: str = "origin/main",
    provider: str = "",
    model: str = "",
    post_comment: bool = False,
    pr_number: Optional[str] = None,
    max_turns: int = 8,
    max_budget_usd: float = 0.0,
    completion_fn: Optional[Any] = None,
) -> Dict[str, Any]:
    """Run automated PR code review over git diff using read-only headless mode."""
    diff_txt = collect_pr_diff(workdir=workdir, base_ref=base_ref)
    if not diff_txt:
        return {
            "ok": True,
            "response": "No changes found to review.",
            "posted": False,
            "diff_empty": True,
        }

    prompt = (
        "You review a pull request in CI. Your answer is posted as one comment.\n"
        "Review the git diff below for:\n"
        "1. Bugs, edge cases, race conditions, or regressions\n"
        "2. Security / secret-handling issues\n"
        "3. Missing error handling or tests\n"
        "Read the surrounding code when the diff alone is not enough. For each problem give the file, the line "
        "and when it fails. Skip nitpicks; if you find nothing, say so.\n\n"
        f"```diff\n{diff_txt}\n```"
    )
    res = run_headless(
        prompt=prompt,
        workdir=workdir,
        provider=provider,
        model=model,
        max_turns=max_turns,
        allowed_tools=list(_READONLY_CI_TOOLS),
        max_budget_usd=max_budget_usd,
        completion_fn=completion_fn,
    )
    posted = False
    post_error = None
    if post_comment and res.get("ok") and res.get("response"):
        post_res = post_github_pr_comment(res["response"], pr_number=pr_number)
        posted = bool(post_res.get("ok"))
        if not posted:
            post_error = post_res.get("error")
    res["posted"] = posted
    if post_error:
        res["post_error"] = post_error
    return res
