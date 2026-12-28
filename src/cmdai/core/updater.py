"""Update flow for CMDAI CODE, independent of any front end.

The whole point of this module is that `cmdai code --update` and the in-app
`/update` do exactly the same thing. That used to be impossible: the update
lived in `cmdai.cli` and drove `tools/install_anim.py`, which writes escape
codes straight to stdout. Called from a Textual screen that shreds the
rendering. So the logic sits here, printing nothing, and a front end supplies a
reporter to draw progress with.

A reporter implements three methods:

    step(label, work_fn, min_time, timeout, header, gap) -> (status, detail)
    message(text)                     one plain line of output
    finish(text)                      the closing summary line

`work_fn` runs off the UI thread and returns (status, detail) with status
"OK" or "FAIL"; the reporter is responsible for waiting and drawing.

The step sequence, parameters, hint wording and exit codes are pinned by
`tests/test_update_characterization.py`. In particular the pip step is
deliberately non-fatal: the code has already been pulled by that point, so
returning a failure would tell the user the update did not land when it did.

Nothing is installed without consent. `check_update` downloads what is new and
returns an `UpdateOffer`: the version, the list of changes and the exact
commits. A front end shows it and asks. `run_update` takes the accepted offer
and installs those commits, not whatever the branch points at by then.
"""

import importlib.util
import os
import re
import subprocess
import sys
import time
import threading
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple, Dict

REPO_URL = "https://github.com/DevP10TR/CMDAI-CODE.git"

_ANSI_INITIALIZED = False


def _init_ansi() -> None:
    """Enables ANSI escape sequences in Windows console if needed."""
    global _ANSI_INITIALIZED
    if _ANSI_INITIALIZED:
        return
    _ANSI_INITIALIZED = True
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        except Exception:
            pass


def render_installer_banner(percent: int) -> str:
    """Renders the CC logo with a block progress bar for Textual / Rich UI."""
    pct = max(0, min(100, int(percent)))
    total_blocks = 16
    filled = int((pct * total_blocks) / 100)
    empty = total_blocks - filled
    bar_str = f"[#58a6ff]{'▓' * filled}[/][#484f58]{'░' * empty}[/]  [bold #ffffff]{pct:>3}%[/]"
    return (
        f" [bold #ffffff]█████╗    █████╗[/]\n"
        f"[bold #ffffff]██╔═══╝   ██╔═══╝[/]\n"
        f"[bold #ffffff]██║       ██║[/]        {bar_str}\n"
        f"[bold #ffffff]╚█████╗   ╚█████╗[/]\n"
        f" [bold #ffffff]╚════╝    ╚════╝[/]"
    )


def render_cli_banner(percent: int, status_text: str = "") -> str:
    """Renders the CC logo with a block progress bar for ANSI terminal CLI."""
    pct = max(0, min(100, int(percent)))
    total_blocks = 16
    filled = int((pct * total_blocks) / 100)
    empty = total_blocks - filled
    bar_str = f"\x1b[94m{'▓' * filled}\x1b[90m{'░' * empty}\x1b[0m  \x1b[97m{pct:>3}%\x1b[0m"
    lbl = f"  \x1b[36m{status_text}\x1b[0m" if status_text else ""
    return (
        f" \x1b[97m█████╗    █████╗\x1b[0m\n"
        f"\x1b[97m██╔═══╝   ██╔═══╝\x1b[0m\n"
        f"\x1b[97m██║       ██║\x1b[0m        {bar_str}{lbl}\n"
        f"\x1b[97m╚█████╗   ╚█████╗\x1b[0m\n"
        f" \x1b[97m╚════╝    ╚════╝\x1b[0m\n"
    )


def resolve_app_root(candidate: Optional[str] = None) -> str:
    """Finds the root directory containing the valid CMDAI CODE git repository."""
    candidates: List[str] = []
    if candidate and os.path.exists(candidate):
        candidates.append(candidate)
    env_root = os.environ.get("CMDAI_CODE_ROOT")
    if env_root and os.path.exists(env_root):
        candidates.append(env_root)

    core_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    candidates.append(core_root)

    # The copy that is running comes first, also when it came from a ZIP and has
    # no .git yet: an update must never land in some other folder.
    for c in candidates:
        if os.path.isdir(os.path.join(c, ".git")) or os.path.isfile(os.path.join(c, "cmdai.py")):
            return os.path.abspath(c)

    candidates.extend([
        r"D:\CMDAI CODE",
        os.path.join(os.path.expanduser("~"), "CMDAI-CODE"),
        r"E:\CMDAI CODE",
        r"E:\CMDAI-CODE",
    ])

    for c in candidates:
        if c and os.path.isdir(c) and os.path.isdir(os.path.join(c, ".git")):
            return os.path.abspath(c)

    for c in candidates:
        if c and os.path.isdir(c) and os.path.isfile(os.path.join(c, "cmdai.py")):
            return os.path.abspath(c)

    return os.path.abspath(candidate or os.getcwd())


def _ensure_git_repo(app_root: str, repo_url: str = REPO_URL) -> bool:
    """Ensures app_root has a valid git repository, initializing or auto-repairing if needed."""
    if os.path.isdir(os.path.join(app_root, ".git")):
        return True

    try:
        subprocess.run(["git", "init"], cwd=app_root, check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", repo_url], cwd=app_root, capture_output=True)
        subprocess.run(["git", "fetch", "origin", "main"], cwd=app_root, check=True, capture_output=True)
        subprocess.run(["git", "branch", "-M", "main"], cwd=app_root, capture_output=True)
        subprocess.run(["git", "branch", "--set-upstream-to=origin/main", "main"], cwd=app_root, capture_output=True)
        return True
    except Exception:
        return False


class CliCCReporter:
    """Renders update progress in terminal with CC logo and animated block progress bar."""

    def __init__(self):
        _init_ansi()
        self._rendered_once = False
        self._step_index = 0
        self._lock = threading.Lock()

    def _repaint(self, pct: int, label: str):
        with self._lock:
            banner = render_cli_banner(pct, label)
            if not self._rendered_once:
                sys.stdout.write("\n" + banner)
                sys.stdout.flush()
                self._rendered_once = True
            else:
                sys.stdout.write("\x1b[5A\r" + banner)
                sys.stdout.flush()

    def step(self, label: str, work_fn: Callable[[], Tuple[str, str]],
             min_time: float = 1.0, timeout: float = 300.0,
             header: str = "", gap: int = 0) -> Tuple[str, str]:
        self._step_index += 1
        if self._step_index == 1:
            start_p, end_p = 10, 45
        elif self._step_index == 2:
            start_p, end_p = 45, 80
        elif self._step_index == 3:
            start_p, end_p = 80, 95
        else:
            start_p, end_p = 95, 99

        result: Dict[str, str] = {}

        def _work():
            try:
                st, det = work_fn()
            except Exception as e:
                st, det = "FAIL", str(e)
            result["status"] = st
            result["detail"] = det

        thread = threading.Thread(target=_work, daemon=True)
        thread.start()

        start_time = time.monotonic()
        while True:
            elapsed = time.monotonic() - start_time
            progress = min(1.0, elapsed / max(min_time, 0.1))
            cur_p = int(start_p + (end_p - start_p) * progress)
            self._repaint(cur_p, label)

            if "status" in result and elapsed >= min_time:
                break
            if elapsed >= timeout:
                result["status"] = "TIMEOUT"
                result["detail"] = f"timed out after {int(timeout)}s"
                break
            time.sleep(0.06)

        st = result.get("status", "FAIL")
        det = result.get("detail", "")
        if st == "OK":
            self._repaint(end_p, f"{label} (OK)")
        else:
            self._repaint(cur_p, f"{label} (FAIL)")
        return st, det

    def message(self, text: str) -> None:
        with self._lock:
            sys.stdout.write(f"\n  \x1b[33m[!]\x1b[0m {text}\n")
            sys.stdout.flush()

    def finish(self, text: str) -> None:
        with self._lock:
            banner = render_cli_banner(100, "Done")
            if self._rendered_once:
                sys.stdout.write("\x1b[5A\r" + banner)
            else:
                sys.stdout.write("\n" + banner)
            sys.stdout.write(f"\n  \x1b[94m[✔]\x1b[0m \x1b[1;97m{text}\x1b[0m\n\n")
            sys.stdout.flush()

# Noise pip emits on a machine that has seen a few broken dist-info
# directories. Kept out of the failure report so the real error is visible.
_PIP_NOISE = (
    "Ignoring invalid distribution",
    "new release of pip is available",
    "to update, run:",
)


@dataclass
class UpdateResult:
    ok: bool
    version_before: str = ""
    version_after: str = ""
    steps: List[str] = field(default_factory=list)
    detail: str = ""
    web: str = ""  # what happened to the web UI: "", "updated" or "failed"
    cli_updated: bool = False  # new code landed, even if the version is the same

    @property
    def changed(self) -> bool:
        return bool(self.version_before and self.version_after
                    and self.version_before != self.version_after)

    @property
    def summary(self) -> str:
        """The closing line, in the wording the CLI has always used."""
        web = {"updated": " · Web UI updated, restart it", "failed": " · Web UI not updated"}.get(self.web, "")
        if self.changed:
            return f"Updated: {self.version_before} -> {self.version_after}{web}"
        if self.cli_updated:
            return f"Updated to the latest changes ({self.version_after}){web}"
        if self.version_after:
            return f"Already up to date ({self.version_after}){web}"
        return f"CMDAI CODE has been successfully updated!{web}"


@dataclass
class UpdateItem:
    """One component that can move to `rev`."""
    name: str
    label: str
    branch: str
    rev: str
    changes: List[str] = field(default_factory=list)  # newest first, may be cut
    count: int = 0


@dataclass
class UpdateOffer:
    """What an update would install. Nothing in it is installed yet."""
    version_before: str = ""
    version_after: str = ""
    items: List[UpdateItem] = field(default_factory=list)
    error: str = ""

    @property
    def approved(self) -> Dict[str, str]:
        return {item.name: item.rev for item in self.items}

    @property
    def title(self) -> str:
        if self.version_after and self.version_after != self.version_before:
            return f"{self.version_before or '?'} -> {self.version_after}"
        return f"New changes for {self.version_before or 'CMDAI CODE'}"

    def lines(self) -> List[str]:
        """The changes as plain text, for any front end."""
        out: List[str] = []
        for item in self.items:
            out.append(f"{item.label} ({item.branch}, {item.rev[:10]})")
            out.extend(f"  - {change}" for change in item.changes)
            if item.count > len(item.changes):
                out.append(f"  ... and {item.count - len(item.changes)} more")
            if not item.changes:
                out.append("  - reinstall of the same version")
        return out


class NullReporter:
    """Draws nothing. Used by tests and by any caller that only wants a result."""

    def step(self, label, work_fn, min_time=1.0, timeout=300.0, header="", gap=0):
        return work_fn()

    def message(self, text: str) -> None:
        pass

    def finish(self, text: str) -> None:
        pass


def _run(args: List[str], app_root: str, timeout: Optional[float] = None):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.run(
        args,
        cwd=app_root,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=timeout,
        creationflags=flags,
    )


def get_current_branch(app_root: str) -> str:
    """Return the active git branch name, or empty string if unavailable."""
    try:
        res = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], app_root, timeout=5)
        if res.returncode == 0:
            name = (res.stdout or "").strip()
            return "" if name == "HEAD" else name
    except Exception:
        pass
    return ""


def check_remote_commits_behind(app_root: str, branch: str = "main") -> int:
    """Fetch `origin/<branch>` quietly and return how many commits HEAD is behind."""
    target = (branch or "main").strip()
    try:
        fetch = _run(["git", "fetch", "origin", target, "--quiet"], app_root, timeout=10)
        if fetch.returncode != 0:
            return 0
        cnt = _run(["git", "rev-list", "--count", f"HEAD..origin/{target}"], app_root, timeout=5)
        if cnt.returncode == 0:
            return max(0, int((cnt.stdout or "0").strip() or "0"))
    except Exception:
        pass
    return 0


def _git_available() -> bool:
    try:
        subprocess.check_output(["git", "--version"], stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def _ensure_safe_directory(app_root: str) -> None:
    """Register the checkout in git's global safe.directory if it is missing.

    Best effort and silent. A checkout on a filesystem that records no
    ownership fails every git call with "dubious ownership", which is
    invisible until the pull step; fixing it here keeps that hint off the
    screen in the normal case.
    """
    try:
        res = subprocess.run(
            ["git", "config", "--global", "--get-all", "safe.directory"],
            text=True, capture_output=True,
        )
        existing = (res.stdout or "").splitlines() if res.returncode == 0 else []
        norm_root = app_root.replace("\\", "/")
        norm_existing = [p.strip().replace("\\", "/") for p in existing]
        if norm_root in norm_existing or app_root in [p.strip() for p in existing]:
            return
        add = subprocess.run(
            ["git", "config", "--global", "--add", "safe.directory", app_root],
            text=True, capture_output=True,
        )
        if add.returncode != 0:
            # Retry with the forward-slash form: Git on Windows prefers it.
            subprocess.run(
                ["git", "config", "--global", "--add", "safe.directory", norm_root],
                text=True, capture_output=True,
            )
    except Exception:
        pass


def _ensure_upstream(app_root: str) -> None:
    """Point the current branch at a remote when it has no upstream.

    Best effort and silent, same as the safe.directory fix. A bare
    `git pull` on a fresh clone fails with "no tracking information", which is
    a confusing way to learn that.
    """
    try:
        upstream = _run(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], app_root)
        if upstream.returncode == 0:
            return
        branch = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], app_root)
        cur = (branch.stdout or "").strip() if branch.returncode == 0 else ""
        candidates: List[str] = []
        if cur and cur != "HEAD":
            candidates.append(f"origin/{cur}")
        for fallback in ("origin/main", "origin/master"):
            if fallback not in candidates:
                candidates.append(fallback)
        for cand in candidates:
            verify = _run(["git", "rev-parse", "--verify", f"refs/remotes/{cand}"], app_root)
            if verify.returncode == 0:
                _run(["git", "branch", "--set-upstream-to", cand], app_root)
                return
    except Exception:
        pass


_MAX_CHANGES = 30


def _changes(app_root: str, base: str, rev: str) -> Tuple[List[str], int]:
    """Commit titles in `base..rev`, or the latest ones when `base` is unknown."""
    span = [f"{base}..{rev}"] if base else [rev]
    res = _run(["git", "-c", "i18n.logOutputEncoding=UTF-8", "log", "--no-merges",
                "--pretty=format:%s", f"-n{_MAX_CHANGES}", *span], app_root, timeout=20)
    if res.returncode != 0:
        return [], 0
    # Titles come from the network: escape codes must not reach the terminal.
    titles = [re.sub(r"[^\x20-\x7e\xa0-\uffff]", "", line).strip()[:200]
              for line in (res.stdout or "").splitlines()]
    titles = [t for t in titles if t]
    count = _run(["git", "rev-list", "--no-merges", "--count", *span], app_root, timeout=20)
    try:
        total = int((count.stdout or "").strip()) if base else len(titles)
    except ValueError:
        total = len(titles)
    return titles, total


def _head(app_root: str) -> str:
    res = _run(["git", "rev-parse", "--verify", "--quiet", "HEAD"], app_root, timeout=10)
    return (res.stdout or "").strip() if res.returncode == 0 else ""


def check_update(
    app_root: str,
    components: Optional[List[str]] = None,
    channels: Optional[Dict[str, str]] = None,
    releases_module=None,
    repo_url: str = REPO_URL,
) -> UpdateOffer:
    """Find out what is new, without installing any of it.

    With `components` each one is compared with its own channel branch.
    Otherwise the CLI is compared with the branch the checkout tracks.
    """
    from . import components as comps

    if releases_module is None:
        from . import releases as releases_module  # noqa: PLC0415

    offer = UpdateOffer()
    app_root = resolve_app_root(app_root)
    if not _git_available():
        offer.error = f"Git is not installed or not found in system PATH. You can re-clone manually: git clone {repo_url}"
        return offer
    if not _ensure_git_repo(app_root, repo_url=repo_url):
        offer.error = f"Not a git repository: {app_root}"
        return offer
    _ensure_safe_directory(app_root)
    _ensure_upstream(app_root)
    # Before fetching: that brings the new tags in, and they count as the version.
    offer.version_before = offer.version_after = _display_version(app_root, releases_module)
    head = _head(app_root)

    for name in components or comps.default_update_names(app_root):
        comp = comps.get_component(name)
        channel = (channels or {}).get(name) or "stable"
        branch = comp.branch_for(channel)
        if comp.git_branch and not components:
            up = _run(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], app_root)
            tracked = (up.stdout or "").strip() if up.returncode == 0 else ""
            branch = tracked.split("/", 1)[1] if "/" in tracked else (get_current_branch(app_root) or "main")
        found, rev = comps.newest_rev(comp, app_root, branch)
        if not found:
            offer.error = f"Could not download the '{branch}' branch. Check your internet connection."
            continue
        if comp.git_branch:
            if head:
                behind = _run(["git", "rev-list", "--count", f"HEAD..{rev}"], app_root, timeout=20)
                if (behind.stdout or "").strip() in ("", "0"):
                    continue
            changes, count = _changes(app_root, head, rev)
            tag = _run(["git", "describe", "--tags", "--abbrev=0", rev], app_root, timeout=20)
            if tag.returncode == 0 and (tag.stdout or "").strip():
                offer.version_after = (tag.stdout or "").strip()
        else:
            stamp = comps.install_stamp(comp, app_root)
            installed = comp.is_installed(app_root)
            if installed and stamp["note"] == rev and stamp["built"]:
                continue
            base = stamp["note"] if re.fullmatch(r"[0-9a-f]{40}", stamp["note"]) else ""
            changes, count = _changes(app_root, base, rev)
        offer.items.append(UpdateItem(name, comp.label, branch, rev, changes, count))
    return offer


def pip_install_args(app_root: str) -> Optional[List[str]]:
    """Arguments for pip: exact versions with checksums, when the list is there."""
    lock = os.path.join(app_root, "requirements.lock")
    if os.path.isfile(lock):
        return ["--require-hashes", "-r", lock]
    req = os.path.join(app_root, "requirements.txt")
    return ["-r", req] if os.path.isfile(req) else None


def _pip_sync(app_root: str) -> Tuple[str, str]:
    pip = subprocess.run(
        [sys.executable, "-m", "pip", "install", *(pip_install_args(app_root) or []),
         "--quiet", "--disable-pip-version-check"],
        cwd=app_root, text=True, capture_output=True,
    )
    detail = _filter_pip_output(f"{pip.stdout or ''}\n{pip.stderr or ''}")
    voice = os.path.join(app_root, "requirements-voice.lock")
    if pip.returncode == 0 and os.path.isfile(voice) and importlib.util.find_spec("faster_whisper"):
        # Optional, so a failure here must not fail the update.
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--require-hashes", "-r", voice,
             "--quiet", "--disable-pip-version-check"],
            cwd=app_root, text=True, capture_output=True,
        )
    return ("OK" if pip.returncode == 0 else "FAIL", detail)


def _move_to(app_root: str, rev: str) -> Tuple[str, str]:
    """Bring the current branch to the approved commit, keeping local changes."""
    if _head(app_root):
        res = _run(["git", "rebase", "--autostash", rev], app_root)
        return ("OK" if res.returncode == 0 else "FAIL", f"{res.stdout or ''}\n{res.stderr or ''}")
    # Installed from a ZIP: files without history. Adopt the commit, then put
    # whatever differs from it into a stash instead of deleting it.
    res = _run(["git", "reset", rev], app_root)
    if res.returncode == 0:
        res = _run(["git", "-c", "user.name=CMDAI CODE", "-c", "user.email=update@localhost",
                    "stash", "push", "-m", "cmdai-before-update"], app_root)
    return ("OK" if res.returncode == 0 else "FAIL", f"{res.stdout or ''}\n{res.stderr or ''}")


def _pull_hint(output: str, app_root: str) -> str:
    """Turn git's failure text into one actionable line, or "" if unrecognized."""
    if "dubious ownership" in output:
        return f"Hint: run: git config --global --add safe.directory {app_root}"
    if "no tracking information" in output:
        return ("Hint: no upstream set. Run: git branch --set-upstream-to=origin/main "
                "(or origin/master)")
    if "Your local changes" in output or "would be overwritten" in output:
        return ("Hint: you have local changes. Run: git stash push -m update-backup, "
                "then retry update.")
    return ""


def _filter_pip_output(text: str, keep: int = 15) -> str:
    lines: List[str] = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if any(noise in s for noise in _PIP_NOISE):
            continue
        if s.startswith("[notice]"):
            continue
        lines.append(s)
    return "\n".join(lines[-keep:])


def _display_version(app_root: str, releases_module) -> str:
    """Current version, preferring the release cache over the local tag.

    `root=app_root` matters: the release layer otherwise inspects the checkout
    holding the running code, not the one being updated, and would report the
    same version before and after the pull.
    """
    try:
        ver = (releases_module.get_display_version(root=app_root) or "").strip()
        if ver and not ver.lower().startswith("v"):
            ver = f"v{ver}"
        return ver
    except Exception:
        pass
    try:
        tag = _run(["git", "describe", "--tags", "--abbrev=0"], app_root)
        ver = (tag.stdout or "").strip() if tag.returncode == 0 else ""
        if ver and not ver.lower().startswith("v"):
            ver = f"v{ver}"
        return ver
    except Exception:
        return ""


def run_update(
    app_root: str,
    reporter=None,
    releases_module=None,
    repo_url: str = REPO_URL,
    on_updated: Optional[Callable[[str, str], None]] = None,
    components: Optional[List[str]] = None,
    channels: Optional[Dict[str, str]] = None,
    *,
    offer: UpdateOffer,
) -> UpdateResult:
    """Install an offer the user accepted, without touching user config.

    `offer` comes from `check_update`. Only the commits in it are installed.

    on_updated(version_before, version_after) fires only when the run landed
    and the version actually moved, which is the signal the post-update
    changelog notice is built on.
    """
    if reporter is None:
        reporter = NullReporter()
    if releases_module is None:
        from . import releases as releases_module  # noqa: PLC0415

    # Component-aware mode: each component follows its own channel branch and
    # is skipped when already current. The default pulls the current branch and
    # then updates the web UI if it is installed.
    if components:
        return run_component_updates(
            app_root,
            components=components,
            channels=channels,
            reporter=reporter,
            releases_module=releases_module,
            on_updated=on_updated,
            offer=offer,
        )

    result = UpdateResult(ok=False)
    app_root = resolve_app_root(app_root)

    if not _git_available():
        reporter.message("[!] Error: Git is not installed or not found in system PATH.")
        reporter.message(f"[!] You can re-clone manually: git clone {repo_url}")
        return result

    if not _ensure_git_repo(app_root, repo_url=repo_url):
        reporter.message(f"[!] Error: Not a git repository: {app_root}")
        return result

    _ensure_safe_directory(app_root)
    _ensure_upstream(app_root)

    result.version_before = offer.version_before or _display_version(app_root, releases_module)
    cli_rev = offer.approved.get("cli", "")

    # --------------------------------------------------------------- code
    if cli_rev:
        status, out = reporter.step(
            "Installing the changes", lambda: _move_to(app_root, cli_rev),
            min_time=1.2, timeout=300.0,
            header="update cmdai code", gap=3,
        )
        result.steps.append("pull")
        if status != "OK":
            hint = _pull_hint(out, app_root)
            if hint:
                reporter.message(hint)
            reporter.message("Error: update failed.")
            result.detail = out
            return result
        result.cli_updated = True

    # ----------------------------------------------------------------- pip
    if cli_rev and pip_install_args(app_root):
        pip_status, pip_detail = reporter.step(
            "Synchronizing packages", lambda: _pip_sync(app_root),
            min_time=1.0, timeout=900.0, gap=3,
        )
        result.steps.append("pip")
        if pip_status != "OK":
            # Deliberately not fatal. The code is already pulled; aborting here
            # would report a failed update for a dependency hiccup.
            if pip_detail.strip():
                reporter.message(pip_detail)
            reporter.message("Error: dependency sync failed (see lines above).")

    # ------------------------------------------------------------- web UI
    # Optional, so only when it is installed. Like pip it is not fatal: the CLI
    # is already updated, and the next update tries the web UI again.
    from .components import web_ui_ready

    if offer.approved.get("web_ui") and web_ui_ready(app_root):
        done, detail = update_component("web_ui", app_root, reporter=reporter,
                                        rev=offer.approved["web_ui"])
        result.steps.append(f"web_ui:{'ok' if done else 'fail'}")
        result.web = _web_outcome(done, detail)
        if not done:
            reporter.message(f"Error: the web UI was not updated. {(detail or '').strip()[-400:]}")

    if offer.approved.get("automations"):
        done, detail = update_component("automations", app_root, reporter=reporter,
                                        rev=offer.approved["automations"])
        result.steps.append(f"automations:{'ok' if done else 'fail'}")
        if not done:
            reporter.message(f"Error: the automations were not updated. {(detail or '').strip()[-400:]}")

    # ------------------------------------------------------------- version
    def _refresh_work() -> Tuple[str, str]:
        releases_module.get_releases(refresh=True)
        return "OK", _display_version(app_root, releases_module)

    refresh_status, version_after = reporter.step(
        "Refreshing version", _refresh_work,
        min_time=1.0, timeout=120.0,
    )
    result.steps.append("version")

    if refresh_status == "OK" and version_after:
        result.version_after = version_after
    else:
        result.version_after = result.version_before

    result.ok = True
    reporter.finish(result.summary)

    if result.changed and on_updated:
        try:
            on_updated(result.version_before, result.version_after)
        except Exception:
            pass

    return result


def _web_outcome(done: bool, detail: str) -> str:
    if not done:
        return "failed"
    return "updated" if detail == "updated" else ""


def update_component(
    name: str,
    app_root: str,
    channel: str = "stable",
    reporter=None,
    *,
    rev: str,
) -> Tuple[bool, str]:
    """Install a component when missing, otherwise move it to `rev`.

    `rev` is the commit the user approved (see `check_update`). The component's own branch is used (cli -> main/demo, web_ui ->
    web-main/web-demo), so refreshing the web UI never drags the CLI onto a
    different branch. A component that is already at the tip is skipped
    without touching the working tree.
    """
    from . import components as comps

    if reporter is None:
        reporter = NullReporter()
    comp = comps.get_component(name)
    branch = comp.branch_for(channel)
    app_root = resolve_app_root(app_root)

    # 1. install only when missing
    if not comp.is_installed(app_root):
        def _install_work() -> Tuple[str, str]:
            done, detail = comps.ensure_installed(name, app_root, rev=rev)
            return ("OK" if done else "FAIL", detail)

        status, detail = reporter.step(
            f"Installing {comp.label}", _install_work,
            min_time=0.4, timeout=1800.0,
        )
        return status == "OK", detail

    # 2. move it to the approved commit
    state = {"kept": False}

    def _sync_work() -> Tuple[str, str]:
        if not os.path.isdir(os.path.join(app_root, ".git")):
            return "FAIL", "not a git checkout"
        known = _run(["git", "cat-file", "-e", f"{rev}^{{commit}}"], app_root, timeout=20)
        if known.returncode != 0:
            return "FAIL", f"the approved version {rev[:10]} is not downloaded"
        if not comp.git_branch:
            # The branch may be older than what is being worked on here: edits
            # made since the last install stay, and get built instead.
            stamp = comps.install_stamp(comp, app_root)
            wrote, out = comps.checkout_paths(comp, app_root, rev, stamp["note"])
            if wrote:
                comps._write_stamp(comp, app_root, rev, built=False)
            elif out == "edited":
                state["kept"] = True
            else:
                return "FAIL", out
            return "OK", out
        if not _head(app_root):
            status, out = _move_to(app_root, rev)
            if status != "OK":
                return status, out
        dirty = _run(["git", "status", "--porcelain"], app_root)
        stashed = False
        if dirty.returncode == 0 and (dirty.stdout or "").strip():
            st = _run(["git", "stash", "push", "--include-untracked",
                       "-m", "cmdai-component-update"], app_root)
            stashed = st.returncode == 0
        co = _run(["git", "checkout", "-B", branch, rev], app_root)
        _run(["git", "branch", f"--set-upstream-to=origin/{branch}", branch], app_root)
        out_txt = f"{co.stdout or ''}\n{co.stderr or ''}"
        if stashed:
            pop = _run(["git", "stash", "pop"], app_root)
            out_txt += f"\n{pop.stdout or ''}\n{pop.stderr or ''}"
        if co.returncode != 0:
            return "FAIL", out_txt
        comps._write_stamp(comp, app_root, rev)
        return "OK", out_txt

    status, detail = reporter.step(
        f"Updating {comp.label} ({branch})", _sync_work,
        min_time=0.4, timeout=600.0,
    )
    if status != "OK":
        return False, detail

    # 3. dependencies / build, ran only for the component that actually moved
    if name == "cli":
        if pip_install_args(app_root):
            pip_status, pip_detail = reporter.step(
                "Synchronizing packages", lambda: _pip_sync(app_root),
                min_time=0.4, timeout=900.0)
            if pip_status != "OK":
                reporter.message(pip_detail)
                reporter.message("Error: dependency sync failed (see lines above).")
    elif comp.binary:
        def _build_work() -> Tuple[str, str]:
            done, det = comps._run_cargo_build(comp, app_root)
            return ("OK" if done else "FAIL", det)

        b_status, b_detail = reporter.step(
            f"Building {comp.label}", _build_work,
            min_time=0.4, timeout=1800.0,
        )
        if b_status != "OK":
            return False, b_detail
        if state["kept"]:
            return True, "kept the local version"
        comps._write_stamp(comp, app_root, comps.install_stamp(comp, app_root)["note"])
    else:
        if state["kept"]:
            return False, f"Files in the {comp.paths[0]} folder were changed by hand, so they were kept."
        comps._write_stamp(comp, app_root, rev)
        if name == "automations":
            from .automations_part import forget
            forget()

    return True, "updated"


def run_component_updates(
    app_root: str,
    components: Optional[List[str]] = None,
    channels: Optional[Dict[str, str]] = None,
    reporter=None,
    releases_module=None,
    on_updated: Optional[Callable[[str, str], None]] = None,
    *,
    offer: UpdateOffer,
) -> UpdateResult:
    """Install the accepted offer, component by component.

    This is the path `/update` takes. Components the offer does not name are
    left alone.
    """
    from . import components as comps

    if reporter is None:
        reporter = NullReporter()
    if releases_module is None:
        from . import releases as releases_module  # noqa: PLC0415

    result = UpdateResult(ok=False)
    app_root = resolve_app_root(app_root)

    if not _git_available():
        reporter.message("[!] Error: Git is not installed or not found in system PATH.")
        reporter.message(f"[!] You can re-clone manually: git clone {REPO_URL}")
        return result
    if not _ensure_git_repo(app_root, repo_url=REPO_URL):
        reporter.message(f"[!] Error: Not a git repository: {app_root}")
        return result
    _ensure_safe_directory(app_root)
    _ensure_upstream(app_root)

    result.version_before = offer.version_before or _display_version(app_root, releases_module)

    names = list(components) if components else comps.default_update_names(app_root)
    chans = channels or {}
    failures: List[str] = []

    for name in names:
        ch = chans.get(name) or "stable"
        rev = offer.approved.get(name)
        if not rev:
            continue
        done, detail = update_component(name, app_root, channel=ch, reporter=reporter, rev=rev)
        if name == "cli":
            result.cli_updated = done
        result.steps.append(f"{name}:{'ok' if done else 'fail'}")
        if name == "web_ui":
            result.web = _web_outcome(done, detail)
        if not done:
            if name == "cli" or names == [name]:
                failures.append(name)  # next to the CLI a failed optional part is only reported
            text = (detail or "").strip()
            if text:
                reporter.message(text[-400:])

    result.ok = not failures

    def _refresh_work() -> Tuple[str, str]:
        try:
            releases_module.get_releases(refresh=True)
        except Exception:
            pass
        return "OK", _display_version(app_root, releases_module)

    _st, version_after = reporter.step("Refreshing version", _refresh_work,
                                       min_time=0.4, timeout=120.0)
    result.version_after = version_after or result.version_before

    reporter.finish(result.summary if result.ok else "Error: update failed.")

    if result.changed and on_updated:
        try:
            on_updated(result.version_before, result.version_after)
        except Exception:
            pass

    return result


def ask_in_terminal(offer: UpdateOffer, assume_yes: bool = False) -> bool:
    """Show the offer and ask. Only an explicit yes counts."""
    print(f"\n  Update available: {offer.title}\n")
    for line in offer.lines():
        print(f"  {line}")
    print()
    if assume_yes:
        return True
    if not (sys.stdin and sys.stdin.isatty()):
        print("  Nothing was installed. Run it in a terminal to confirm, or add --yes.")
        return False
    try:
        answer = input("  Install these changes? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
        print()
    if answer in ("y", "yes", "t", "tak"):
        return True
    print("  Nothing was installed.")
    return False


def run_cli_update(
    app_root: Optional[str] = None,
    components: Optional[List[str]] = None,
    channels: Optional[Dict[str, str]] = None,
    assume_yes: bool = False,
) -> int:
    """CLI entry point for `cmdai code --update`. Asks before it installs.

    Without `components` this updates the checkout, and the web UI if installed.
    With component names (`cli`, `web_ui`, `web`) each one follows its own
    channel branch and is skipped when already up to date.
    """
    from . import components as comps
    from .releases import write_pending_notice

    resolved = resolve_app_root(app_root)

    names: List[str] = []
    for raw in (components or []):
        key = comps.resolve_component_name(raw)
        if key is None:
            print(f"[!] Unknown component: {raw} (expected cli, web, automations or all)")
            return 1
        if raw.strip().lower() == "all":
            names = [c.name for c in comps.list_components()]
            break
        if key not in names:
            names.append(key)

    # First, because a Windows without Bash usually has no git for the update either.
    from .shell import install_bash
    install_bash(lambda text: print(f"  {text}"))

    print("  Checking for updates...")
    offer = check_update(resolved, components=names or None, channels=channels)
    if offer.error:
        print(f"[!] {offer.error}")
        if not offer.items:
            return 1
    if not offer.items:
        print(f"  Already up to date ({offer.version_before})")
        return 0
    if not ask_in_terminal(offer, assume_yes):
        return 0 if sys.stdin and sys.stdin.isatty() else 1

    reporter = CliCCReporter()
    if names:
        result = run_update(
            resolved,
            offer=offer,
            reporter=reporter,
            on_updated=write_pending_notice,
            components=names,
            channels=channels,
        )
        return 0 if result.ok else 1

    result = run_update(resolved, reporter=reporter, on_updated=write_pending_notice, offer=offer)
    return 0 if result.ok else 1

