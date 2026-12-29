"""Self-updater for standalone CMDAI CODE Server (`cmdai-server update`)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


DEFAULT_BRANCH = "cmdai-code-server"


def find_repo_root(start: Optional[Path] = None) -> Optional[Path]:
    """Locate the server repository root containing pyproject.toml and .git."""
    candidates = []
    if start is not None:
        candidates.append(Path(start).resolve())
    candidates.append(Path.cwd().resolve())
    candidates.append(Path(__file__).resolve().parents[3])

    for base in candidates:
        for parent in [base, *base.parents]:
            if (parent / "pyproject.toml").is_file() and (parent / ".git").exists():
                return parent
    return None


def _run_git(repo_root: Path, args: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def check_for_updates(
    repo_root: Path,
    branch: str = DEFAULT_BRANCH,
) -> Dict[str, Any]:
    """Fetch origin/<branch> and report pending commits without modifying files."""
    fetch = _run_git(repo_root, ["fetch", "origin", branch])
    if fetch.returncode != 0:
        return {
            "ok": False,
            "error": (fetch.stderr or fetch.stdout or "git fetch failed").strip(),
            "branch": branch,
        }

    count_res = _run_git(repo_root, ["rev-list", "--count", f"HEAD..origin/{branch}"])
    if count_res.returncode != 0:
        return {
            "ok": False,
            "error": (count_res.stderr or count_res.stdout or "git rev-list failed").strip(),
            "branch": branch,
        }

    try:
        behind = int((count_res.stdout or "0").strip())
    except ValueError:
        behind = 0

    commits: List[str] = []
    if behind > 0:
        log_res = _run_git(repo_root, ["log", "--oneline", f"HEAD..origin/{branch}"])
        if log_res.returncode == 0:
            commits = [line.strip() for line in (log_res.stdout or "").splitlines() if line.strip()]

    return {
        "ok": True,
        "up_to_date": behind == 0,
        "behind": behind,
        "commits": commits,
        "branch": branch,
    }


def apply_update(
    repo_root: Path,
    branch: str = DEFAULT_BRANCH,
    reinstall_deps: bool = True,
) -> Dict[str, Any]:
    """Fast-forward pull origin/<branch> and refresh editable package dependencies."""
    pull = _run_git(repo_root, ["pull", "--ff-only", "origin", branch])
    if pull.returncode != 0:
        return {
            "ok": False,
            "error": (pull.stderr or pull.stdout or "git pull failed").strip(),
            "branch": branch,
        }

    deps_updated = False
    if reinstall_deps:
        pip_res = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-e", str(repo_root)],
            capture_output=True,
            text=True,
            check=False,
        )
        if pip_res.returncode != 0:
            return {
                "ok": False,
                "error": (pip_res.stderr or pip_res.stdout or "pip install failed").strip(),
                "branch": branch,
                "pulled": True,
            }
        deps_updated = True

    return {
        "ok": True,
        "branch": branch,
        "pulled": True,
        "deps_updated": deps_updated,
        "output": (pull.stdout or "").strip(),
    }
