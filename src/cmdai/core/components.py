"""Component registry: CMDAI CODE ships as two independently updatable parts.

`cli` is the Python application (this package plus the checkouts that hold it),
`web_ui` is the Rust `cmdai-web` host that serves the DESKTOP UI. They used to
share one channel switch, which meant trying an experimental web build forced
the CLI onto the demo branch as well. Each component now owns its own branch
mapping:

    cli     stable -> main  demo -> demo
    web_ui  web (one dedicated branch holding only the web code)

Two rules drive everything here:

* install only when missing - `ensure_installed()` never rebuilds or
  re-downloads a component that is already on disk;
* update to the newest revision - `update_component()` fast-forwards the
  component's own branch and skips the work entirely when nothing moved.

Nothing in this module prints; callers pass a reporter or read the result.
"""

import glob
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_URL = "https://github.com/DevP10TR/CMDAI-CODE.git"

# How many days an install/update stamp stays "fresh" for the read-only status
# row. Only used for display; it never blocks an update.
STATUS_STALE_DAYS = 7

CHANNELS = ("stable", "demo")

CHANNEL_LABELS = {
    "stable": "stable (main)",
    "demo": "demo (beta)",
}

# The web component has no channels; its label is the branch itself.
WEB_BRANCH_LABEL = "branch: web"


def normalize_channel(channel: str) -> str:
    """Any spelling of a channel collapses to 'stable' or 'demo'."""
    ch = str(channel or "").strip().lower()
    return ch if ch in CHANNELS else "stable"


def _git(args: List[str], cwd: str, timeout: float = 60.0,
         env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    """Run git quietly; returns (returncode, combined output). Never raises."""
    try:
        flags = 0
        if sys.platform == "win32":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["git"] + args,
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=timeout,
            creationflags=flags,
            env=env,
        )
        return res.returncode, f"{res.stdout or ''}\n{res.stderr or ''}".strip()
    except Exception as exc:  # pragma: no cover - defensive
        return 1, str(exc)


def git_available() -> bool:
    try:
        subprocess.check_output(["git", "--version"], stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


@dataclass
class Component:
    """One independently installable/updatable part of the product."""

    name: str
    label: str
    description: str
    # channel -> git branch
    branches: Dict[str, str]
    # paths, relative to the app root, that make up the component
    paths: Tuple[str, ...]
    # relative marker that must exist for the component to count as installed
    marker: str = ""
    # relative path of the built binary (web_ui only)
    binary: str = ""
    # extra relative paths where the binary may live (per-channel fallbacks)
    binary_fallbacks: Tuple[str, ...] = ()
    # is a git branch checkout (cli) or a downloaded artifact (web_ui)?
    git_branch: bool = True

    def branch_for(self, channel: str) -> str:
        return self.branches.get(normalize_channel(channel), self.branches["stable"])

    def resolve_root(self, app_root: str) -> str:
        return os.path.abspath(app_root)

    def binary_path(self, app_root: str) -> Optional[str]:
        if not self.binary:
            return None
        root = self.resolve_root(app_root)
        exe = "cmdai-web.exe" if sys.platform == "win32" else "cmdai-web"
        rel = self.binary.replace("cmdai-web.exe", exe).replace("cmdai-web", exe)
        candidates = [rel] + [f.replace("cmdai-web.exe", exe).replace("cmdai-web", exe)
                              for f in self.binary_fallbacks]
        for cand in candidates:
            path = cand if os.path.isabs(cand) else os.path.join(root, cand)
            if os.path.isfile(path):
                return path
        # Also honour a binary placed next to the launcher.
        bin_dir = os.path.join(root, "bin", exe)
        if os.path.isfile(bin_dir):
            return bin_dir
        return None

    def marker_path(self, app_root: str) -> str:
        root = self.resolve_root(app_root)
        return os.path.join(root, self.marker)

    def is_installed(self, app_root: str) -> bool:
        """True when the component exists on disk. Never triggers a build."""
        if self.binary:
            return self.binary_path(app_root) is not None
        return os.path.exists(self.marker_path(app_root))

    def install_stamp_path(self, app_root: str) -> str:
        return os.path.join(self.resolve_root(app_root), ".cmdai", f"{self.name}.stamp")


def print_web_install_screen(comp, app_root: str, channel: str = "stable") -> None:
    """Help-style panel shown when the web UI is missing.

    Mirrors `cmdai --help`: the hero logo, a one-line tagline, then a small
    table saying what the component is and the exact command that installs it.
    """
    branch = comp.branch_for(channel)
    try:
        from .branding import get_hero_logo, get_plain_logo
        logo = get_hero_logo()
        plain = get_plain_logo().splitlines()
        width = max((len(l) for l in plain), default=0)
        tagline = "CMDAI CODE Web UI  ·  Rust host for the browser interface"
        pad = " " * max(0, (width - len(tagline)) // 2)
        header = f"\n{pad}[bold white]{tagline}[/]\n"
    except Exception:
        logo = ""
        header = ""

    try:
        from rich.console import Console
        from rich.table import Table
        from rich import box

        console = Console(highlight=False)
        if logo:
            for line in logo.splitlines():
                console.print(line)
            console.print(header, markup=True, highlight=False)

        def _section(title, rows):
            tbl = Table(title=f"[bold #58a6ff]{title}[/]", title_justify="left",
                        box=box.SIMPLE_HEAD, show_header=False, pad_edge=True,
                        padding=(0, 2), expand=False)
            tbl.add_column("Left", style="bold #e6edf3", no_wrap=True)
            tbl.add_column("Right", style="#8b949e")
            for left, right in rows:
                tbl.add_row(left, right)
            console.print(tbl)

        _section("Web UI", [
            ("Status", "not installed"),
            ("Branch", branch),
            ("What it is", "Rust host that serves the CMDAI CODE browser UI"),
            ("Size", "one release build, cached after the first time"),
        ])
        _section("Install it", [
            ("cmdai code --web install", "install the web UI (recommended)"),
            ("cmdai code --update --component web", "install / update the web UI only"),
            ("Settings -> System -> Web UI", "same action inside the TUI"),
        ])
        _section("Then start it", [
            ("cmdai code --web", "launch the web UI in your browser"),
        ])
        cargo = find_cargo()
        if cargo:
            _section("Toolchain", [
                ("cargo", cargo),
            ])
        else:
            _section("Toolchain", [
                ("cargo", "not found - install Rust from https://rustup.rs"),
            ])
    except Exception:
        print("\n  CMDAI CODE Web UI is not installed.")
        print(f"  Branch: {branch}")
        print("  Install it with: cmdai code --web install\n")


COMPONENTS: Dict[str, Component] = {
    "cli": Component(
        name="cli",
        label="CMDAI CODE CLI",
        description="Terminal app, agent loop and TUI (Python).",
        branches={"stable": "main", "demo": "demo"},
        paths=("src/cmdai", "cmdai.py", "requirements.txt"),
        marker="cmdai.py",
        git_branch=True,
    ),
    "web_ui": Component(
        name="web_ui",
        label="CMDAI CODE Web UI",
        description="Rust web host that serves the browser/desktop UI.",
        # The web UI keeps its own branch, holding only the web code. There is
        # no channel split for it: `web` is the single source of truth.
        branches={"stable": "web", "demo": "web"},
        paths=("web",),
        marker="web/Cargo.toml",
        binary="web/target/release/cmdai-web.exe",
        binary_fallbacks=("web/target/release/cmdai-web",
                          "bin/cmdai-web.exe",
                          "bin/cmdai-web"),
        git_branch=False,
    ),
    "automations": Component(
        name="automations",
        label="Automations",
        description="Tasks the agent does on schedule, on this computer or on GitHub.",
        # Like the web UI: one branch of its own, holding only this code.
        branches={"stable": "automations", "demo": "automations"},
        paths=("automations",),
        marker="automations/cmdai_automations/__init__.py",
        git_branch=False,
    ),
}

# Display/iteration order for the UI.
COMPONENT_ORDER = ("cli", "web_ui", "automations")


# Commands that only make sense once the Rust web host is on disk. They stay
# hidden from help and from `/` autocomplete until then, and calling one prints
# the install command instead of failing halfway through.
WEB_COMMANDS = frozenset({"/tunnel", "/tunel", "/share", "/unshare", "/live", "/spectate"})


def web_ui_ready(app_root: str) -> bool:
    """True when the web UI binary exists - the gate for the web commands."""
    try:
        return get_component("web_ui").is_installed(app_root)
    except Exception:
        return False



def default_update_names(app_root: str) -> List[str]:
    """What a plain update covers: the CLI, and the optional parts that are installed.

    Updating must not install an optional part.
    """
    return ["cli"] + (["web_ui"] if web_ui_ready(app_root) else []) \
        + (["automations"] if COMPONENTS["automations"].is_installed(app_root) else [])


ALIASES = {
    "web": "web_ui",
    "webui": "web_ui",
    "web ui": "web_ui",
    "web_ui": "web_ui",
    "code": "cli",
    "terminal": "cli",
    "cli": "cli",
    "automations": "automations",
    "automation": "automations",
}


def resolve_component_name(name: str) -> Optional[str]:
    key = str(name or "").strip().lower()
    return ALIASES.get(key)


def get_component(name: str) -> Component:
    key = resolve_component_name(name)
    if not key:
        raise KeyError(f"Unknown component: {name}")
    return COMPONENTS[key]


def list_components() -> List[Component]:
    return [COMPONENTS[n] for n in COMPONENT_ORDER]


def channel_to_branch(channel: str, component: str = "cli") -> str:
    """Branch for a channel, per component. Kept for backward compatibility."""
    return get_component(component).branch_for(channel)


def component_channel(settings, component_name: str) -> str:
    """Read a component's channel from config, defaulting to stable.

    `cli` keeps using the historical `updates.channel` key so an existing
    config.json keeps working; `web_ui` has its own key, which is the whole
    point of splitting them apart.
    """
    cfg = getattr(settings, "config", None)
    if cfg is None and isinstance(settings, dict):
        cfg = settings
    cfg = cfg or {}
    if component_name == "cli":
        block = cfg.get("updates") or {}
        raw = block.get("channel", "stable") if isinstance(block, dict) else "stable"
    else:
        block = (cfg.get("components") or {})
        comp_block = block.get(component_name) if isinstance(block, dict) else None
        if not isinstance(comp_block, dict):
            comp_block = {}
        raw = comp_block.get("channel", "stable")
    return normalize_channel(raw)


def save_component_channel(settings, component_name: str, channel: str) -> bool:
    """Persist a component's channel without touching the other component."""
    mgr = settings
    if mgr is None:
        from .settings import get_settings
        mgr = get_settings()
    ch = normalize_channel(channel)
    cfg = getattr(mgr, "config", None)
    if cfg is None:
        return False
    if component_name == "cli":
        cfg.setdefault("updates", {})["channel"] = ch
    else:
        comps = cfg.setdefault("components", {})
        block = comps.get(component_name)
        if not isinstance(block, dict):
            block = {}
            comps[component_name] = block
        block["channel"] = ch
    save = getattr(mgr, "save_config", None)
    if callable(save):
        return bool(save())
    return False


# ── Installation / build ────────────────────────────────────────────────────


def find_cargo() -> Optional[str]:
    """Locate cargo even when ~/.cargo/bin is not on PATH.

    rustup installs cargo into the user profile and only appends that folder to
    PATH for new shells, so a freshly installed Rust is invisible to a terminal
    that was already open. Without this the web UI install failed with
    "cargo not found on PATH" on a machine that had a perfectly good toolchain.
    """
    found = shutil.which("cargo")
    if found:
        return found
    exe = "cargo.exe" if sys.platform == "win32" else "cargo"
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, ".cargo", "bin", exe),
        os.path.join(home, ".rustup", "toolchains"),
        os.environ.get("CARGO_HOME", "") and os.path.join(os.environ["CARGO_HOME"], "bin", exe),
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    # Last resort: any toolchain cargo under ~/.rustup
    tc_root = os.path.join(home, ".rustup", "toolchains")
    if os.path.isdir(tc_root):
        for entry in sorted(os.listdir(tc_root), reverse=True):
            cand = os.path.join(tc_root, entry, "bin", exe)
            if os.path.isfile(cand):
                return cand
    return None


def checkout_paths(comp: Component, app_root: str, rev: str, base: str = "") -> Tuple[bool, str]:
    """Write the component's files from `rev` into the working tree.

    Returns (False, "edited") and writes nothing when they differ from `base`,
    the revision they were installed from. A separate index is used, so nothing
    gets staged and it does not matter whether the current branch tracks them.
    """
    with tempfile.TemporaryDirectory(prefix="cmdai_index_") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmp, "index")}
        if base and _git(["read-tree", base], app_root, env=env)[0] == 0:
            code, _ = _git(["diff", "--quiet", "--ignore-cr-at-eol", base, "--", *comp.paths],
                           app_root, env=env)
            if code == 1:
                return False, "edited"
        code, out = _git(["checkout", rev, "--", *comp.paths], app_root, env=env)
        return code == 0, out


def _set_running_host_aside(release_dir: str) -> List[Tuple[str, str]]:
    """Rename a web host that is running, because Windows cannot overwrite it.

    Returns (original, renamed) pairs. Copies left by earlier updates are
    removed once nothing runs them.
    """
    moved: List[Tuple[str, str]] = []
    if sys.platform != "win32":
        return moved
    for path in (os.path.join(release_dir, "cmdai-web.exe"),
                 os.path.join(release_dir, "deps", "cmdai_web.exe")):
        for old in glob.glob(glob.escape(path[:-4]) + ".running-*.exe"):
            try:
                os.remove(old)
            except OSError:
                pass
        try:
            with open(path, "r+b"):
                continue
        except FileNotFoundError:
            continue
        except OSError:
            aside = f"{path[:-4]}.running-{time.time_ns()}.exe"
        try:
            os.rename(path, aside)
            moved.append((path, aside))
        except OSError:
            pass
    return moved


def _run_cargo_build(comp: Component, app_root: str, timeout: float = 1800.0) -> Tuple[bool, str]:
    """Build the Rust web host. A failed build leaves the previous one in place."""
    manifest = os.path.join(comp.resolve_root(app_root), "web", "Cargo.toml")
    if not os.path.isfile(manifest):
        return False, f"Cargo manifest not found: {manifest}"
    cargo = find_cargo()
    if not cargo:
        return False, "cargo not found (install Rust: https://rustup.rs)"
    moved = _set_running_host_aside(os.path.join(os.path.dirname(manifest), "target", "release"))
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        res = subprocess.run(
            [cargo, "build", "--release", "--locked", "--manifest-path", manifest],
            cwd=comp.resolve_root(app_root),
            text=True,
            capture_output=True,
            timeout=timeout,
            creationflags=flags,
        )
        return res.returncode == 0, f"{res.stdout or ''}\n{res.stderr or ''}".strip()
    except FileNotFoundError:
        return False, "cargo not found (install Rust: https://rustup.rs)"
    except Exception as exc:  # pragma: no cover - defensive
        return False, str(exc)
    finally:
        for path, aside in moved:
            if not os.path.exists(path):
                try:
                    os.rename(aside, path)
                except OSError:
                    pass


def _write_stamp(comp: Component, app_root: str, extra: str = "", built: bool = True) -> None:
    try:
        path = comp.install_stamp_path(app_root)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"{int(time.time())}\n{extra}\n" + ("" if built else "not built\n"))
    except Exception:
        pass


def install_stamp(comp: Component, app_root: str) -> Dict[str, Any]:
    """When the component was last installed/updated, for the status row."""
    path = comp.install_stamp_path(app_root)
    out: Dict[str, Any] = {"timestamp": 0.0, "note": "", "built": True}
    if not os.path.isfile(path):
        return out
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
        if lines:
            out["timestamp"] = float(lines[0].strip() or 0)
        if len(lines) > 1:
            out["note"] = lines[1].strip()
        out["built"] = "not built" not in lines[2:]
    except Exception:
        pass
    return out


def ensure_installed(
    name: str,
    app_root: str,
    on_status: Optional[Callable[[str], None]] = None,
    rev: str = "",
) -> Tuple[bool, str]:
    """Install the component ONLY if it is missing: at `rev`, or the newest one.

    This is the single entry point the app calls before using a component.
    When the component is present it returns immediately and does no work at
    all - that is what keeps `cmdai code --web` from rebuilding Rust on every
    launch.
    """
    comp = get_component(name)
    if comp.is_installed(app_root):
        return True, "already installed"

    if on_status:
        on_status(f"{comp.label} is not installed - installing...")

    if name == "web_ui":
        note = install_stamp(comp, app_root)["note"] or "built"
        if not os.path.isfile(comp.marker_path(app_root)):
            # The CLI branches do not hold the web code; get it from its own.
            branch = comp.branch_for("stable")
            if not rev:
                found, rev = newest_rev(comp, app_root, branch)
                if not found:
                    return False, f"could not download the '{branch}' branch"
            done, detail = checkout_paths(comp, app_root, rev)
            if not done:
                return False, detail
            note = rev
        ok, detail = _run_cargo_build(comp, app_root)
        if not ok:
            return False, detail or "build failed"
        _write_stamp(comp, app_root, note)
        return True, "built cmdai-web"

    if not comp.git_branch:
        branch = comp.branch_for("stable")
        if not rev:
            found, rev = newest_rev(comp, app_root, branch)
            if not found:
                return False, f"Could not download the '{branch}' branch. Check your internet connection."
        done, detail = checkout_paths(comp, app_root, rev)
        if not done:
            return False, detail
        _write_stamp(comp, app_root, rev)
        return True, f"installed {rev[:10]}"

    # cli is the checkout itself; if the marker is gone there is nothing to
    # install from inside the process - the installer scripts handle that.
    return False, f"{comp.label} is missing ({comp.marker})"


def remote_rev(app_root: str, branch: str) -> Tuple[bool, str]:
    """Fetch a branch quietly and return the tip commit, or ("", False).

    Used by artifact components (the web UI), where the local checkout is not
    on the channel branch, so a commit count would be meaningless.
    """
    if not os.path.isdir(os.path.join(app_root, ".git")) or not git_available():
        return False, ""
    code, _ = _git(["fetch", "origin", branch, "--quiet"], app_root, timeout=30)
    if code != 0:
        return False, ""
    code, out = _git(["rev-parse", f"origin/{branch}"], app_root, timeout=10)
    if code != 0:
        return False, ""
    return True, out.strip()


def newest_rev(comp: Component, app_root: str, branch: str) -> Tuple[bool, str]:
    """The newest commit of a part: on GitHub, or in this repository when it was never published."""
    found, rev = remote_rev(app_root, branch)
    if not found and not comp.binary and not comp.git_branch:
        code, out = _git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], app_root, timeout=10)
        found, rev = code == 0, out.strip() if code == 0 else ""
    return found, rev


def remove_files(comp: Component, app_root: str, dry_run: bool = False) -> Tuple[bool, str]:
    """Delete an optional part, unless something in it was changed by hand."""
    from .automations_part import delete_folder

    if comp.git_branch:
        return False, f"{comp.label} cannot be removed"
    base = install_stamp(comp, app_root)["note"]
    with tempfile.TemporaryDirectory(prefix="cmdai_index_") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmp, "index")}
        known = bool(base) and _git(["read-tree", base], app_root, env=env)[0] == 0
        same = known and _git(["diff", "--quiet", "--ignore-cr-at-eol", base, "--", *comp.paths], app_root, env=env)[0] == 0
        code, extra = _git(["ls-files", "--others", "-x", "__pycache__/", "--", *comp.paths], app_root, env=env)
    if not same or code != 0 or extra:
        return False, f"Files in the {comp.paths[0]} folder were changed by hand, so nothing was removed."
    if not dry_run:
        for path in comp.paths:
            delete_folder(os.path.join(app_root, path))
        try:
            os.remove(comp.install_stamp_path(app_root))
        except OSError:
            pass
    return True, ""


def needs_update(name: str, app_root: str, channel: str = "stable") -> Tuple[bool, int]:
    """How many commits behind the component's channel branch is.

    Returns (needs_update, commits_behind). A missing component reports
    needs_update=True so the caller installs it, which matches the
    "install only when missing, otherwise update" rule.
    """
    comp = get_component(name)
    if not comp.is_installed(app_root):
        return True, 0
    if not comp.git_branch:
        # Artifact component: compare the channel branch tip with the revision
        # recorded when it was last installed. There is no local commit count
        # to diff because the checkout is not on that branch.
        found, latest = newest_rev(comp, app_root, comp.branch_for(channel))
        if not found:
            return False, 0
        stamp = install_stamp(comp, app_root)
        if latest == stamp["note"] and stamp["built"]:
            return False, 0
        return True, 1
    branch = comp.branch_for(channel)
    if not os.path.isdir(os.path.join(app_root, ".git")):
        return False, 0
    if not git_available():
        return False, 0
    code, _ = _git(["fetch", "origin", branch, "--quiet"], app_root, timeout=20)
    if code != 0:
        # Branch may not exist yet (e.g. demo before it was created).
        return False, 0
    code, out = _git(["rev-list", "--count", f"HEAD..origin/{branch}"], app_root, timeout=10)
    if code != 0:
        return False, 0
    try:
        behind = max(0, int(out.strip() or 0))
    except ValueError:
        behind = 0
    return behind > 0, behind


def component_version(name: str, app_root: str) -> str:
    """A short human label for the component's current revision."""
    comp = get_component(name)
    if not comp.is_installed(app_root):
        return "not installed"
    if comp.git_branch and os.path.isdir(os.path.join(app_root, ".git")):
        code, out = _git(["rev-parse", "--short", "HEAD"], app_root, timeout=10)
        if code == 0 and out.strip():
            return out.strip()
    stamp = install_stamp(comp, app_root)
    if stamp["timestamp"]:
        return stamp["note"] or time.strftime("%Y-%m-%d", time.localtime(stamp["timestamp"]))
    return "installed"


def status_line(name: str, app_root: str, channel: str = "stable") -> str:
    """One-line description used by the /settings row."""
    comp = get_component(name)
    if not comp.is_installed(app_root):
        return "not installed"
    ver = component_version(name, app_root)
    ch = normalize_channel(channel)
    return f"{ver} on {comp.branch_for(ch)}"


def plan_actions(app_root: str, channels: Dict[str, str]) -> List[Dict[str, Any]]:
    """Work out what an update run would do, without doing it.

    Keeps the decision (install vs update vs skip) in one testable place so the
    UI can explain it and the worker can execute it.
    """
    plan: List[Dict[str, Any]] = []
    for comp in list_components():
        ch = normalize_channel(channels.get(comp.name, "stable"))
        installed = comp.is_installed(app_root)
        if not installed:
            plan.append({"component": comp.name, "action": "install", "channel": ch,
                         "branch": comp.branch_for(ch), "behind": 0})
            continue
        needs, behind = needs_update(comp.name, app_root, ch)
        if needs and behind > 0:
            plan.append({"component": comp.name, "action": "update", "channel": ch,
                         "branch": comp.branch_for(ch), "behind": behind})
        else:
            plan.append({"component": comp.name, "action": "skip", "channel": ch,
                         "branch": comp.branch_for(ch), "behind": 0})
    return plan