"""Isolated git worktree management under `.cmdaicode/worktrees/`."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional


def _git(args: List[str], cwd: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "safe.directory=*", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _common_repo_root(workdir: str) -> Optional[Path]:
    """Return the main repository root (resolving through worktrees back to primary repo)."""
    wd = os.path.abspath(workdir or ".")
    if not os.path.isdir(wd):
        return None
    try:
        resolved_root: Optional[Path] = None
        proc = _git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=wd)
        if proc.returncode == 0:
            raw = (proc.stdout or "").strip()
            if raw:
                p = Path(raw)
                if p.name == ".git":
                    resolved_root = p.parent.resolve()
        if resolved_root is None:
            proc2 = _git(["rev-parse", "--show-toplevel"], cwd=wd)
            if proc2.returncode == 0 and (proc2.stdout or "").strip():
                resolved_root = Path(proc2.stdout.strip()).resolve()
        if resolved_root is None:
            return None
        # Do not let arbitrary folders under $HOME adopt a stray ~/.git repo.
        home_dir = Path.home().resolve()
        if resolved_root == home_dir and Path(wd).resolve() != home_dir:
            return None
        return resolved_root
    except Exception:
        return None


def is_git_repo(workdir: str) -> bool:
    """Return True if `workdir` resides inside a git working tree."""
    return _common_repo_root(workdir) is not None


def sanitize_worktree_slug(name: str) -> str:
    """Normalize a worktree/branch suffix slug."""
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip()).strip("-_").lower()
    return cleaned[:48] or "session"


def _branch_exists(repo_root: Path, branch: str) -> bool:
    proc = _git(["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=str(repo_root))
    return proc.returncode == 0


def create_worktree(workdir: str, name: str = "session") -> Dict[str, Any]:
    """Create a fresh branch `cmdai/<slug>` and isolated worktree at `.cmdaicode/worktrees/<slug>`."""
    repo_root = _common_repo_root(workdir)
    if repo_root is None:
        return {"ok": False, "error": "Current directory is not inside a git repository."}

    # Keep managed worktrees out of the main checkout's `git status`.
    try:
        exclude = repo_root / ".git" / "info" / "exclude"
        if exclude.parent.is_dir():
            existing = exclude.read_text(encoding="utf-8", errors="replace") if exclude.exists() else ""
            if "/.cmdaicode/worktrees/" not in existing:
                with exclude.open("a", encoding="utf-8") as fh:
                    if existing and not existing.endswith("\n"):
                        fh.write("\n")
                    fh.write("/.cmdaicode/worktrees/\n")
    except Exception:
        pass

    head_chk = _git(["rev-parse", "--verify", "HEAD"], cwd=str(repo_root))
    if head_chk.returncode != 0:
        return {"ok": False, "error": "Git repository has no commits yet. Create an initial commit first."}

    base_proc = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=str(repo_root))
    base_branch = (base_proc.stdout or "").strip() if base_proc.returncode == 0 else "HEAD"

    base_slug = sanitize_worktree_slug(name)
    slug = base_slug
    wt_base_dir = repo_root / ".cmdaicode" / "worktrees"
    wt_base_dir.mkdir(parents=True, exist_ok=True)

    idx = 2
    while (wt_base_dir / slug).exists() or _branch_exists(repo_root, f"cmdai/{slug}"):
        slug = f"{base_slug}-{idx}"
        idx += 1

    branch_name = f"cmdai/{slug}"
    wt_path = wt_base_dir / slug

    proc = _git(["worktree", "add", "-b", branch_name, str(wt_path), "HEAD"], cwd=str(repo_root))
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "Failed to create git worktree.").strip()
        return {"ok": False, "error": err}

    return {
        "ok": True,
        "name": slug,
        "path": str(wt_path),
        "branch": branch_name,
        "base_branch": base_branch,
        "repo_root": str(repo_root),
    }


def list_worktrees(workdir: str) -> List[Dict[str, Any]]:
    """Return active git worktrees parsed from `git worktree list --porcelain`."""
    repo_root = _common_repo_root(workdir)
    if repo_root is None:
        return []
    proc = _git(["worktree", "list", "--porcelain"], cwd=str(repo_root))
    if proc.returncode != 0:
        return []

    items: List[Dict[str, Any]] = []
    cur: Dict[str, Any] = {}
    for line in (proc.stdout or "").splitlines() + [""]:
        s = line.strip()
        if not s:
            if cur.get("path"):
                norm_p = str(cur["path"]).replace("\\", "/")
                managed = "/.cmdaicode/worktrees/" in norm_p
                branch_ref = cur.get("branch", "")
                short_branch = branch_ref.replace("refs/heads/", "", 1) if branch_ref.startswith("refs/heads/") else branch_ref
                items.append({
                    "name": Path(cur["path"]).name,
                    "path": str(cur["path"]),
                    "branch": short_branch or "(detached)",
                    "head": cur.get("head", ""),
                    "managed": managed,
                    "is_main": Path(cur["path"]).resolve() == repo_root.resolve(),
                })
            cur = {}
            continue
        if s.startswith("worktree "):
            cur["path"] = s[9:].strip()
        elif s.startswith("HEAD "):
            cur["head"] = s[5:].strip()[:12]
        elif s.startswith("branch "):
            cur["branch"] = s[7:].strip()
        elif s == "detached":
            cur["branch"] = "(detached)"
    return items


def _resolve_worktree(repo_root: Path, name: str) -> Optional[Dict[str, Any]]:
    target = (name or "").strip()
    if not target:
        return None
    slug = sanitize_worktree_slug(target)
    for wt in list_worktrees(str(repo_root)):
        if wt["is_main"]:
            continue
        if (
            wt["name"] == target
            or wt["name"] == slug
            or wt["branch"] == target
            or wt["branch"] == f"cmdai/{target}"
            or wt["branch"] == f"cmdai/{slug}"
        ):
            return wt
    return None


def _commit_worktree_changes(wt_path: str, slug: str) -> Optional[str]:
    """Stage & commit uncommitted changes inside `wt_path`; return error text or None."""
    st = _git(["status", "--porcelain"], cwd=wt_path)
    if st.returncode != 0 or not (st.stdout or "").strip():
        return None
    add_proc = _git(["add", "-A"], cwd=wt_path)
    if add_proc.returncode != 0:
        return (add_proc.stderr or add_proc.stdout or "git add failed").strip()
    msg = f"cmdai: worktree {slug}"
    c_proc = _git(["commit", "-m", msg], cwd=wt_path)
    if c_proc.returncode != 0 and "user.name" in ((c_proc.stderr or "") + (c_proc.stdout or "")):
        c_proc = _git(["-c", "user.name=CMDAI CODE", "-c", "user.email=cmdai@local", "commit", "-m", msg], cwd=wt_path)
    if c_proc.returncode != 0:
        combined = (c_proc.stderr or c_proc.stdout or "").strip()
        if "nothing to commit" not in combined.lower():
            return combined or "git commit failed"
    return None


def remove_worktree(
    workdir: str,
    name: str,
    force: bool = True,
    delete_branch: bool = True,
) -> Dict[str, Any]:
    """Remove an isolated worktree and optionally delete its `cmdai/<slug>` branch."""
    repo_root = _common_repo_root(workdir)
    if repo_root is None:
        return {"ok": False, "error": "Not a git repository."}
    wt = _resolve_worktree(repo_root, name)
    if not wt:
        return {"ok": False, "error": f"Worktree '{name}' not found."}

    try:
        cur_cwd = Path(os.getcwd()).resolve()
        wt_resolved = Path(wt["path"]).resolve()
        if cur_cwd == wt_resolved or wt_resolved in cur_cwd.parents:
            os.chdir(str(repo_root))
    except Exception:
        pass

    rm_args = ["worktree", "remove"]
    if force:
        rm_args.append("--force")
    rm_args.append(wt["path"])
    proc = _git(rm_args, cwd=str(repo_root))
    if proc.returncode != 0:
        _git(["worktree", "prune"], cwd=str(repo_root))
        if Path(wt["path"]).exists():
            return {"ok": False, "error": (proc.stderr or proc.stdout or "Failed to remove worktree.").strip()}

    removed_branch = ""
    if delete_branch and str(wt.get("branch", "")).startswith("cmdai/"):
        b_flag = "-D" if force else "-d"
        b_proc = _git(["branch", b_flag, wt["branch"]], cwd=str(repo_root))
        if b_proc.returncode == 0:
            removed_branch = wt["branch"]

    return {
        "ok": True,
        "name": wt["name"],
        "removed_path": wt["path"],
        "removed_branch": removed_branch,
    }


def merge_worktree(
    workdir: str,
    name: str,
    auto_commit: bool = True,
    cleanup: bool = True,
) -> Dict[str, Any]:
    """Auto-commit worktree changes, merge `cmdai/<name>` into the current main branch, and clean up."""
    repo_root = _common_repo_root(workdir)
    if repo_root is None:
        return {"ok": False, "error": "Not a git repository."}
    wt = _resolve_worktree(repo_root, name)
    if not wt:
        return {"ok": False, "error": f"Worktree '{name}' not found."}

    wt_branch = str(wt.get("branch") or "").strip()
    if not wt_branch or wt_branch == "(detached)":
        return {"ok": False, "error": f"Worktree '{name}' has no mergeable branch."}

    if auto_commit:
        commit_err = _commit_worktree_changes(wt["path"], wt["name"])
        if commit_err:
            return {"ok": False, "error": f"Could not commit worktree changes: {commit_err}"}

    cur_proc = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=str(repo_root))
    into_branch = (cur_proc.stdout or "").strip() if cur_proc.returncode == 0 else "HEAD"

    merge_proc = _git(["merge", "--no-edit", wt_branch], cwd=str(repo_root))
    if merge_proc.returncode != 0:
        err = (merge_proc.stderr or merge_proc.stdout or "Merge failed.").strip()
        return {
            "ok": False,
            "error": err,
            "branch": wt_branch,
            "into_branch": into_branch,
            "path": wt["path"],
        }

    cleaned = False
    if cleanup:
        rm_res = remove_worktree(str(repo_root), wt["name"], force=True, delete_branch=True)
        cleaned = bool(rm_res.get("ok"))

    return {
        "ok": True,
        "name": wt["name"],
        "merged_branch": wt_branch,
        "into_branch": into_branch,
        "cleaned_up": cleaned,
        "output": (merge_proc.stdout or "").strip(),
    }
