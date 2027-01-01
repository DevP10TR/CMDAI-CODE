import argparse
import os
import sys
import traceback
from typing import Any, Dict, List, Optional

REPO_URL = "https://github.com/DevP10TR/CMDAI-CODE.git"
FIXED_ROOT_NAME = "CMDAI-CODE"


def _resolve_app_root() -> str:
    """Locate the CMDAI CODE checkout.

    Priority: CMDAI_CODE_ROOT env -> repo layout next to this file ->
    fixed user location (~/CMDAI-CODE) -> fallback to file-based root.
    """
    override = os.environ.get("CMDAI_CODE_ROOT")
    if override and os.path.isdir(override):
        return os.path.abspath(override)
    here_based = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    for marker in ("cmdai.py", "config.example.json", "requirements.txt"):
        if os.path.exists(os.path.join(here_based, marker)):
            return here_based
    fixed = os.path.join(os.path.expanduser("~"), FIXED_ROOT_NAME)
    if os.path.isdir(fixed):
        return fixed
    return here_based


APP_ROOT = _resolve_app_root()
SRC_PATH = os.path.join(APP_ROOT, "src")
if os.path.isdir(SRC_PATH) and SRC_PATH not in sys.path:
    sys.path.insert(0, SRC_PATH)

from cmdai.core.launcher import install_global_launcher
from cmdai.core.path_utils import normalize_separators
from cmdai.core.settings import get_settings

if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

from cmdai.tui.app import CMDAICodeTUI


def setup_crash_logger():
    os.makedirs(os.path.join(APP_ROOT, "logs"), exist_ok=True)
    crash_log = os.path.join(APP_ROOT, "logs", "cmdai_crash.log")

    def handle_exception(exc_type, exc_value, exc_traceback):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return

        with open(crash_log, "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 60 + "\n")
            traceback.print_exception(exc_type, exc_value, exc_traceback, file=f)

        print("\n[!] CMDAI CODE encountered an unexpected error.")
        print(f"[!] Crash details saved to: {crash_log}")

        if os.environ.get("RUN_AI_KEEP_OPEN") == "1":
            input("\nPress Enter to exit...")

    sys.excepthook = handle_exception


_ANIM_MODULE = None


def _load_animator():
    """Load tools/install_anim.py as a module (shared step animation)."""
    global _ANIM_MODULE
    if _ANIM_MODULE is not None:
        return _ANIM_MODULE
    import importlib.util
    path = os.path.join(APP_ROOT, "tools", "install_anim.py")
    spec = importlib.util.spec_from_file_location("install_anim", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _ANIM_MODULE = mod
    return mod


def _animated_step(label, work_fn, min_time=1.0, timeout=300.0, header="", gap=0):
    """Run work_fn in a background thread while animating the step.

    work_fn returns (status, detail) with status OK/FAIL.
    Returns (status, detail). Falls back to plain output when the
    animator module is unavailable.
    """
    import tempfile
    import threading
    try:
        anim = _load_animator()
    except Exception:
        anim = None
    fd, flag = tempfile.mkstemp(prefix="cmdai-update-", suffix=".done")
    try:
        os.close(fd)
    except OSError:
        pass
    try:
        os.remove(flag)
    except OSError:
        pass
    result = {}

    def _work():
        try:
            result["status"], result["detail"] = work_fn()
        except Exception as e:
            result["status"], result["detail"] = ("FAIL", str(e))
        try:
            with open(flag, "w", encoding="utf-8") as f:
                f.write(result["status"])
        except OSError:
            pass

    thread = threading.Thread(target=_work, daemon=True)
    thread.start()
    try:
        if anim is not None:
            status = anim.animate(
                label=label, wait_file=flag,
                min_time=min_time, timeout=timeout,
                header=header, gap=gap,
            )
        else:
            print("... " + label + " ...")
            thread.join(timeout if timeout > 0 else None)
            status = result.get("status", "TIMEOUT")
    except KeyboardInterrupt:
        print("\nCancelled.")
        return ("FAIL", "cancelled by user")
    thread.join(timeout=10)
    try:
        os.remove(flag)
    except OSError:
        pass
    status = result.get("status", status)
    return (status, result.get("detail", ""))


class _CliReporter:
    """Draws the update steps in a terminal, the way install.bat does.

    Holds the only animation the update path has ever used. The TUI gets its
    own reporter over the same `core.updater.run_update`, which is what keeps
    `cmdai code --update` and `/update` behaving identically.
    """

    def step(self, label, work_fn, min_time=1.0, timeout=300.0, header="", gap=0):
        return _animated_step(label, work_fn, min_time=min_time, timeout=timeout,
                              header=header, gap=gap)

    def message(self, text: str) -> None:
        print(text)

    def finish(self, text: str) -> None:
        try:
            _load_animator().print_footer(text)
        except Exception:
            print(text)


def _arg_value(argv: List[str], name: str) -> str:
    """Value of `--name value` or `--name=value`, case-insensitive; "" if absent."""
    low = [str(a).lower() for a in argv]
    target = name.lower()
    for i, arg in enumerate(low):
        if arg == target and i + 1 < len(argv):
            return str(argv[i + 1]).strip()
        if arg.startswith(target + "="):
            return str(argv[i]).split("=", 1)[1].strip()
    return ""


def handle_update(argv: Optional[List[str]] = None) -> int:
    """Updates CMDAI CODE from GitHub, optionally one component at a time.

    Shows the changes and asks first; `--yes` skips the question.
    `--component cli|web|automations|all` picks what to update, `--channel main|demo`
    picks the channel for that component. Without flags the checkout is
    updated, and the web UI too if it is installed.
    """
    from cmdai.core import components as comps
    from cmdai.core.updater import run_cli_update

    args = list(argv if argv is not None else sys.argv[1:])
    raw_comp = _arg_value(args, "--component") or _arg_value(args, "--components")
    raw_channel = _arg_value(args, "--channel")

    names: Optional[List[str]] = None
    channels: Optional[Dict[str, str]] = None

    if raw_comp or raw_channel:
        picked: List[str] = []
        for part in (raw_comp or " ".join(comps.default_update_names(APP_ROOT))).replace(",", " ").split():
            if part.strip().lower() == "all":
                picked = [c.name for c in comps.list_components()]
                break
            key = comps.resolve_component_name(part)
            if key is None:
                print(f"[!] Unknown component: {part} (expected cli, web, automations or all)")
                return 1
            if key not in picked:
                picked.append(key)
        names = picked or None

        if raw_channel:
            ch = comps.normalize_channel(raw_channel)
            channels = {}
            for name in (names or [c.name for c in comps.list_components()]):
                channels[name] = ch
                try:
                    from cmdai.core.settings import get_settings
                    comps.save_component_channel(get_settings(), name, ch)
                except Exception:
                    pass

    return run_cli_update(APP_ROOT, components=names, channels=channels,
                          assume_yes=any(a.lower() == "--yes" for a in args))


def _fmt_exit_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    if mins > 0:
        return f"{mins}m {secs:02d}s"
    return f"{secs}s"


def _fmt_exit_tokens(n: int) -> str:
    v = max(0, int(n or 0))
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}M"
    if v >= 1_000:
        return f"{v / 1_000:.1f}K"
    return str(v)


def print_exit_summary(
    session_name: str,
    duration_sec: float,
    tokens_in: int = 0,
    tokens_out: int = 0,
    console=None,
) -> None:
    """Print centered OpenCode-style exit summary (Session, Duration, Tokens — no Continue)."""
    from .core.branding import get_hero_logo

    t_in = max(0, int(tokens_in or 0))
    t_out = max(0, int(tokens_out or 0))
    t_total = t_in + t_out
    if t_total > 0:
        tok_str = f"{_fmt_exit_tokens(t_total)} ({_fmt_exit_tokens(t_in)} in · {_fmt_exit_tokens(t_out)} out)"
    else:
        tok_str = "0"
    dur_str = _fmt_exit_duration(duration_sec)
    sess_str = str(session_name or "New session").strip() or "New session"

    try:
        from rich.align import Align
        from rich.console import Console
        from rich.table import Table
        from rich.text import Text

        out_console = console if console is not None else Console(highlight=False)
        out_console.print()
        for line in get_hero_logo().splitlines():
            out_console.print(Align.center(Text.from_markup(line)))
        out_console.print()

        tbl = Table(box=None, show_header=False, padding=(0, 2), expand=False)
        tbl.add_column("Label", style="#8b949e", justify="right", no_wrap=True)
        tbl.add_column("Value", style="bold #e6edf3", justify="left")
        tbl.add_row("Session", sess_str)
        tbl.add_row("Duration", dur_str)
        tbl.add_row("Tokens", tok_str)
        tbl.add_row("Continue", f'cmdai code --resume "{sess_str}"')
        out_console.print(Align.center(tbl))
        out_console.print()
    except Exception:
        print(f"\nSession   {sess_str}")
        print(f"Duration  {dur_str}")
        print(f"Tokens    {tok_str}")
        print(f'Continue  cmdai code --resume "{sess_str}"\n')


def handle_mcp(argv: List[str]):
    """`cmdai code --mcp <subcommand>` - manage MCP servers from the command line.

    Servers are added here or by editing mcp_config.json directly. The model
    has no way to add one: a model that can register its own tool endpoints
    is a model that can be talked into loading something the user never
    reviewed. Adding stays a deliberate human action.
    """
    from cmdai.mcp.client import MCPClient, sanitize_name

    client = MCPClient()
    path = client.config_file(APP_ROOT)
    sub = (argv[0].lower() if argv else "list")
    args = argv[1:]

    if sub in ("list", "ls", "status"):
        try:
            from rich.console import Console
            from rich.table import Table
            from rich import box
            console = Console(highlight=False)
        except Exception:
            console = None

        if not os.path.isfile(path):
            if console is not None:
                console.print(f"\n  [bold #58a6ff]CMDAI CODE · MCP Servers[/]\n")
                console.print(f"  [#8b949e]No MCP config yet at {path}[/]\n")
                tbl = Table(box=box.SIMPLE_HEAD, show_header=False, pad_edge=True, padding=(0, 2), expand=False)
                tbl.add_column("Cmd", style="bold #e6edf3", no_wrap=True)
                tbl.add_column("Desc", style="#8b949e")
                tbl.add_row("cmdai code --mcp add <name> <command> [args...]", "Add stdio MCP server")
                tbl.add_row("cmdai code --mcp add <name> --url http://127.0.0.1:8765/mcp", "Add HTTP MCP server")
                console.print(tbl)
            else:
                print(f"[i] No MCP config yet at {path}")
                print("    Add one with:  cmdai code --mcp add <name> <command> [args...]")
                print("               or:  cmdai code --mcp add <name> --url http://127.0.0.1:8765/mcp")
            return 0
        if console is not None:
            console.print(f"\n  [bold #58a6ff]CMDAI CODE · MCP Servers[/]  [dim]{path}[/]\n")
        else:
            print(f"\n[*] {path}\n")
        cfg = client.load_config(APP_ROOT)
        if client.load_error:
            # A file that exists but will not parse must not look the same as
            # an empty one, or the user goes looking for servers that are
            # sitting right there in the file.
            print(f"[!] Could not read the config: {client.load_error}")
            print("    Common cause: a byte-order mark from PowerShell")
            print("    `Set-Content -Encoding UTF8`. Rewrite it without:")
            print('      python -c "import json,io;d=json.load(io.open(r\'')
            print(f"{path}'" + r''',encoding='utf-8-sig'));io.open(r''')
            print(f"{path}'" + r''','w',encoding='utf-8').write(json.dumps(d,indent=2))"''')
            return 1
        if not cfg:
            print("  Config is empty.")
            return 0
        if console is not None:
            tbl = Table(box=box.SIMPLE_HEAD, show_header=False, pad_edge=True, padding=(0, 2), expand=False)
            tbl.add_column("Name", style="bold #e6edf3", no_wrap=True)
            tbl.add_column("Spec", style="#8b949e")
            for name in sorted(cfg):
                entry = cfg[name] or {}
                kind = "http" if entry.get("url") else "stdio"
                if entry.get("type"):
                    kind = entry["type"]
                flag = "" if entry.get("enabled", True) else "  [disabled]"
                if kind == "stdio":
                    target = " ".join([entry.get("command", "")] + list(entry.get("args") or []))
                else:
                    target = entry.get("url", "")
                auto = "" if entry.get("autostart", True) else "  [no autostart]"
                tbl.add_row(name, f"{kind}: {target}{flag}{auto}")
            console.print(tbl)
            console.print("  [dim]Connect state is reported inside the app via /mcp.[/]\n")
        else:
            print(f"[*] {len(cfg)} server(s) configured\n")
            for name in sorted(cfg):
                entry = cfg[name] or {}
                kind = "http" if entry.get("url") else "stdio"
                if entry.get("type"):
                    kind = entry["type"]
                flag = "" if entry.get("enabled", True) else "  [disabled]"
                if kind == "stdio":
                    target = " ".join([entry.get("command", "")] + list(entry.get("args") or []))
                else:
                    target = entry.get("url", "")
                auto = "" if entry.get("autostart", True) else "  [no autostart]"
                print(f"  {name}")
                print(f"      {kind}: {target}{flag}{auto}")
            print("\n[i] Connect state is reported by the app; run /mcp inside CMDAI CODE.")
        return 0

    if sub == "add":
        # Split out only the flags this command owns. Stripping every token
        # starting with "-" would eat the server's own options, so
        # `cmdai code --mcp add s python -c "print(1)"` would silently lose "-c".
        raw = list(args)
        url = ""
        env: Dict[str, str] = {}
        autostart = True
        enabled = True
        positional: List[str] = []

        index = 0
        while index < len(raw):
            token = raw[index]
            if token == "--url":
                if index + 1 >= len(raw):
                    print("[!] --url needs a value.")
                    return 2
                url = raw[index + 1]
                index += 2
                continue
            if token == "--env":
                if index + 1 >= len(raw) or "=" not in raw[index + 1]:
                    print("[!] --env needs KEY=value")
                    return 2
                key, _, value = raw[index + 1].partition("=")
                env[key] = value
                index += 2
                continue
            if token == "--no-autostart":
                autostart = False
                index += 1
                continue
            if token == "--disabled":
                enabled = False
                index += 1
                continue
            positional.append(token)
            index += 1

        if not positional:
            print("[!] Usage: cmdai code --mcp add <name> <command> [args...]")
            print("    or:     cmdai code --mcp add <name> --url <url>")
            return 2

        name = sanitize_name(positional[0])
        if name == "server":
            print(f"[!] '{positional[0]}' is not a usable server name.")
            return 2
        cfg = client.load_config(APP_ROOT)
        if name in cfg:
            print(f"[!] '{name}' already exists. Remove it first: cmdai code --mcp remove {name}")
            return 2

        rest = positional[1:]
        entry: Dict[str, Any] = {}
        if url:
            if rest:
                print("[!] Give either --url or a command, not both.")
                return 2
            entry = {"type": "http", "url": url}
        elif rest:
            entry = {"command": rest[0], "args": rest[1:]}
        else:
            print("[!] Give either a command to run or --url <url>.")
            print("    Usage: cmdai code --mcp add <name> <command> [args...]")
            print("           cmdai code --mcp add <name> --url <url>")
            return 2

        if env:
            entry["env"] = env
        if not autostart:
            entry["autostart"] = False
        if not enabled:
            entry["enabled"] = False

        cfg[name] = entry
        if not client.save_config(cfg, APP_ROOT):
            print(f"[!] Could not write {path}")
            return 1
        print(f"[OK] Added '{name}' to {path}")
        if name != positional[0]:
            print(f"     stored as '{name}' (tool names use underscores)")
        if env:
            print("     Values written as ${VAR} are expanded at launch, so tokens can")
            print("     stay in your environment instead of this file.")
        return 0

    if sub in ("remove", "rm", "delete"):
        if not args:
            print("[!] Usage: cmdai code --mcp remove <name>")
            return 2
        name = sanitize_name(args[0])
        cfg = client.load_config(APP_ROOT)
        if name not in cfg:
            known = ", ".join(sorted(cfg)) or "(none)"
            print(f"[!] No server named '{name}'. Configured: {known}")
            return 2
        cfg.pop(name)
        if not client.save_config(cfg, APP_ROOT):
            print(f"[!] Could not write {path}")
            return 1
        print(f"[OK] Removed '{name}'")
        return 0

    if sub in ("enable", "disable"):
        if not args:
            print(f"[!] Usage: cmdai code --mcp {sub} <name>")
            return 2
        name = sanitize_name(args[0])
        cfg = client.load_config(APP_ROOT)
        if name not in cfg:
            known = ", ".join(sorted(cfg)) or "(none)"
            print(f"[!] No server named '{name}'. Configured: {known}")
            return 2
        entry = cfg[name] or {}
        entry["enabled"] = (sub == "enable")
        cfg[name] = entry
        if not client.save_config(cfg, APP_ROOT):
            print(f"[!] Could not write {path}")
            return 1
        print(f"[OK] '{name}' is now {sub}d")
        return 0

    print(f"[!] Unknown: cmdai code --mcp {sub}")
    print("    Subcommands: list, add, remove, enable, disable")
    return 2


def handle_add_local_model():
    """Opens Windows File Explorer dialog to pick a local model (*.gguf) and imports it into models/."""
    import shutil
    import json

    try:
        from .core.branding import get_hero_logo, get_plain_logo
        from rich.console import Console
        _c = Console(highlight=False)
        _logo = get_hero_logo()
        _plain = get_plain_logo().splitlines()
        _w = max((len(l) for l in _plain), default=0)
        _tag = "Add Local Model (GGUF)"
        _pad = " " * max(0, (_w - len(_tag)) // 2)
        for _line in _logo.splitlines():
            _c.print(_line)
        _c.print(f"\n{_pad}[bold white]{_tag}[/]\n", markup=True, highlight=False)
        _c.print("  [#8b949e]Opening Windows File Explorer to select a model file...[/]\n")
    except Exception:
        print("\n  CMDAI CODE · Add Local Model (GGUF)\n")
        print("  Opening Windows File Explorer to select a model file...\n")

    selected_file = ""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected_file = filedialog.askopenfilename(
            title="Select Local Model File for CMDAI CODE",
            filetypes=[
                ("GGUF Model Files (*.gguf)", "*.gguf"),
                ("Binary Model Files (*.bin)", "*.bin"),
                ("All Files (*.*)", "*.*"),
            ],
        )
        root.destroy()
    except Exception:
        try:
            import subprocess
            ps_cmd = (
                "[System.Reflection.Assembly]::LoadWithPartialName('System.windows.forms') | Out-Null; "
                "$f = New-Object System.Windows.Forms.OpenFileDialog; "
                "$f.Filter = 'GGUF Model Files (*.gguf)|*.gguf|All Files (*.*)|*.*'; "
                "$f.Title = 'Select Local Model File (GGUF)'; "
                "$res = $f.ShowDialog(); "
                "if ($res -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $f.FileName }"
            )
            out = subprocess.check_output(["powershell", "-NoProfile", "-Command", ps_cmd], text=True)
            selected_file = out.strip()
        except Exception as pe:
            print(f"[!] Failed to open File Explorer dialog: {pe}")
            return 1

    if not selected_file or not os.path.exists(selected_file):
        try:
            from rich.console import Console
            Console(highlight=False).print("  [#8b949e]Model selection cancelled.[/]\n")
        except Exception:
            print("  Model selection cancelled.\n")
        return 0

    model_filename = os.path.basename(selected_file)
    from cmdai.core.model_paths import resolve_models_dir
    # Was hardcoded to APP_ROOT/models, ignoring both CMDAI_MODELS_DIR and
    # config["models_dir"] - so a user who configured a different directory
    # had `cmdai code --addlocal` drop the model somewhere the loader would not look.
    models_dir = resolve_models_dir("")
    os.makedirs(models_dir, exist_ok=True)
    dest_path = os.path.join(models_dir, model_filename)

    file_size_mb = os.path.getsize(selected_file) / (1024 * 1024)
    file_size_gb = file_size_mb / 1024

    print(f"\n[+] Selected model: {model_filename}")
    if file_size_gb >= 1.0:
        print(f"    Size: {file_size_gb:.2f} GB")
    else:
        print(f"    Size: {file_size_mb:.1f} MB")
    print(f"    Target path: models/{model_filename}")

    if os.path.abspath(selected_file) == os.path.abspath(dest_path):
        print("\n[i] File is already located in the models/ directory!")
    else:
        print("[*] Copying model file to models/ directory (please wait)...")
        try:
            shutil.copy2(selected_file, dest_path)
            print("[OK] Copying completed successfully!")
        except Exception as ce:
            print(f"[!] Copy error: {ce}")
            return 1

    cfg_file = os.path.join(APP_ROOT, "config.json")
    if not os.path.exists(cfg_file) and os.path.exists(os.path.join(APP_ROOT, "config.example.json")):
        shutil.copy2(os.path.join(APP_ROOT, "config.example.json"), cfg_file)

    if os.path.exists(cfg_file):
        try:
            with open(cfg_file, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            cfg["default_provider"] = "local_gguf"
            cfg["default_model"] = model_filename
            cfg.setdefault("settings", {})["default_provider"] = "local_gguf"
            with open(cfg_file, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2, ensure_ascii=False)
            print(f"[OK] Updated config.json - model '{model_filename}' set as default local model!")
        except Exception as e:
            print(f"[!] Warning updating config: {e}")

    print("\n[OK] Success: Model is ready for use in CMDAI CODE.")
    print("    Launch the assistant by running: cmdai code\n")
    return 0


CLI_HELP = """
  Usage: cmdai code [command] [options]

  Commands:
    cmdai code [workdir]             Launch interactive TUI (default)
    cmdai code --run <prompt>          Run non-interactive headless agent
    cmdai code --sdk                   Chats that go on in the background
    cmdai code --sdk --background      Only the SDK server (also: --serve)
    cmdai code --sdk --stop            Stop the SDK server
    cmdai code --attach <url> [prompt] Use an SDK server on another computer
    cmdai code --ci review             Review current PR/branch diff (CI bot)
    cmdai code --editor [folder]       Launch CMDAI EDITOR
    cmdai code --mcp <subcommand>      Manage MCP servers (list, add, remove)
    cmdai code --tunnel                Open Remote Tunnel (QR + PIN)
    cmdai code --addlocal              Add a local .gguf model
    cmdai code --update                Update from GitHub

  Headless & Automation Flags:
    -p, --print <prompt>             Run headless prompt without TUI
    --format <default|json|stream-json>  Output format
    -f, --file <path>                Attach file(s) to prompt (repeatable)
    --allowed-tools <t1,t2>          Allowlist of tools
    --disallowed-tools <t1,t2>       Blocklist of tools
    --max-turns <n>                  Max agent turns (default: no limit)
    --max-budget-usd <amount>        Stop if estimated cost exceeds USD
    --json-schema <json|path>        Validate final output against JSON Schema
    --title <text>                   Custom session title

  Session & Workspace Flags:
    --workdir <path>                 Target workspace directory
    --provider <id>                  Provider ID (e.g. openrouter, local_gguf)
    -m, --model <id>                 Model ID
    -c, --continue                   Continue most recent workspace session
    -s, --session, --resume <id>     Resume specific session ID
    --worktree [name]                Start inside isolated git worktree
    --version, -V                    Show the version
    --help, -help, -h                Show this help

  {repo}
"""


def _cmdaieditor_main() -> str:
    """Sciezka do `editor/main.py` albo `src/cmdai/editor/main.py`."""
    korzen = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    main_py = os.path.join(korzen, "editor", "main.py")
    if os.path.isfile(main_py):
        return main_py
    pkg_main = os.path.join(os.path.dirname(os.path.abspath(__file__)), "editor", "main.py")
    if os.path.isfile(pkg_main):
        return pkg_main
    return ""


def launch_cmdaieditor(args: list) -> int:
    """`cmdai code --editor [folder]` - uruchamia edytor CMDAI.

    Zwraca kod wyjścia procesu albo 1, gdy nie da się uruchomić.
    """
    main_py = _cmdaieditor_main()
    if not main_py:
        print("CMDAI EDITOR not found: expected editor/main.py next to src/.",
              file=sys.stderr)
        return 1

    # Ten sam interpreter, ktory uruchomił `cmdai`. Dzięki temu
    # edytor dostaje te same pakiety co aplikacja (a jego
    # `requirements-editor.txt` jest podzbiorem `requirements.txt`).
    polecenie = [sys.executable, main_py, *[str(a) for a in args if str(a)]]
    try:
        import subprocess

        # Bez `shell=True` - argumenty zostaja argumentami, a nazwa
        # folderu ze spacja albo cudzysłowem nie robi sie komenda.
        return subprocess.call(polecenie)
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        print(f"Cannot start CMDAI EDITOR: {exc}", file=sys.stderr)
        return 1


def print_cli_help() -> None:
    from .core.branding import get_hero_logo, get_plain_logo

    logo = get_hero_logo()
    plain_lines = get_plain_logo().splitlines()
    width = max((len(l) for l in plain_lines), default=0)
    tagline = "Autonomous Terminal Coding Agent  ·  Local GGUF + Cloud AI"
    pad = " " * max(0, (width - len(tagline)) // 2)
    header = f"\n{pad}[bold white]{tagline}[/]\n"
    try:
        from rich.console import Console
        from rich.table import Table
        from rich import box

        console = Console(highlight=False)
        for line in logo.splitlines():
            console.print(line)
        console.print(header, markup=True, highlight=False)

        def _section(title: str, rows: List[tuple[str, str]]) -> None:
            tbl = Table(
                title=f"[bold #58a6ff]{title}[/]",
                title_justify="left",
                box=box.SIMPLE_HEAD,
                show_header=False,
                pad_edge=True,
                padding=(0, 2),
                expand=False,
            )
            tbl.add_column("Left", style="bold #e6edf3", no_wrap=True)
            tbl.add_column("Right", style="#8b949e")
            for left, right in rows:
                tbl.add_row(left, right)
            console.print(tbl)

        _section("Commands", [
            ("cmdai code [workdir]", "Launch interactive TUI (default)"),
            ("cmdai code --tiny [dir]", "Launch inline lightweight terminal mode"),
            ("cmdai code --web [--port 8787]", "Launch Rust-hosted Web UI locally"),
            ("cmdai code --automations install", "Install scheduled automations (also: update, remove)"),
            ("cmdai code --run <prompt>", "Run non-interactive headless agent"),
            ("cmdai code --sdk [--sandbox]", "Chats that go on in the background, also from your programs"),
            ("cmdai code --sdk --background", "Only the SDK server, without the chat (also: --serve)"),
            ("cmdai code --sdk --stop", "Stop the SDK server and its chats"),
            ("cmdai code --attach <url> --token <token> [prompt]", "Use an SDK server on another computer"),
            ("cmdai code --ci review", "Automated PR/branch diff code review"),
            ("cmdai code --doctor", "Run system, GPU, voice & API diagnostics"),
            ("cmdai code --map [dir]", "Interactive AST Mind Map & dependency graph"),
            ("cmdai code --editor [folder]", "Launch CMDAI EDITOR"),
            ("cmdai code --mcp <cmd>", "Manage MCP servers (list, add, remove)"),
            ("cmdai code --tunnel", "Open Remote Tunnel (QR + PIN)"),
            ("cmdai code --addlocal", "Configure a local .gguf model"),
            ("cmdai code --update [--yes]", "Show new changes and ask before installing"),
        ])
        _section("Headless & Automation Flags", [
            ("-p, --print <prompt>", "Run headless prompt without launching TUI"),
            ("--format <default|json|stream-json>", "Output format (NDJSON for stream-json)"),
            ("-f, --file <path>", "Attach file(s) to prompt (repeatable)"),
            ("--allowed-tools <a,b>", "Restrict agent to specific tools"),
            ("--disallowed-tools <a,b>", "Block specific tools"),
            ("--max-turns <n>", "Maximum agent turns (default: no limit)"),
            ("--max-budget-usd <usd>", "Abort turn if estimated cost exceeds USD"),
            ("--json-schema <json|path>", "Validate final response against JSON Schema"),
            ("--title <text>", "Custom title for saved session"),
        ])
        _section("Session & Workspace Flags", [
            ("--workdir <path>", "Target workspace directory"),
            ("--provider <id>", "Provider ID (openrouter, local_gguf, ...)"),
            ("-m, --model <id>", "Model ID"),
            ("-c, --continue", "Resume most recent workspace session"),
            ("-s, --session, --resume <id>", "Resume specific session by ID"),
            ("--worktree [name]", "Run inside an isolated git worktree"),
            ("--version, -V", "Show the version"),
            ("--help, -help, -h", "Show this help message"),
        ])
        _section("Examples", [
            ("cmdai code --run \"fix failing tests\"", "Run headless task in current directory"),
            ("cmdai code --run --format stream-json -f src/app.py \"explain\"", "Stream NDJSON events with file"),
            ("cmdai code --sdk --background --port 4096", "Run the SDK server on port 4096"),
            ("cmdai code --ci review --base origin/main --post", "Review PR diff & post GitHub comment"),
        ])
        console.print(f"  [dim]{REPO_URL}[/]\n", markup=True, highlight=False)
    except Exception:
        print(get_plain_logo())
        print("\n" + tagline.center(width))
        print(CLI_HELP.format(repo=REPO_URL))


# Flags that consume the next argument. Everything else starting with "-" is
# a switch and takes no value.
_VALUE_FLAGS = {
    "--workdir", "--provider", "--model", "-m",
    "-s", "--session", "--resume", "--worktree",
    "--format", "--output-format", "-f", "--file",
    "--allowed-tools", "--disallowed-tools",
    "--max-turns", "--max-budget-usd", "--json-schema",
    "--title", "--attach", "--port", "--host", "--token",
    "--base", "--pr",
}

_HELP_TOKENS = ("help", "-h", "-help", "--help", "-?", "/?")


def _bare_words(argv: List[str]) -> List[str]:
    """The positional words in the arguments, in order.

    A subcommand is never reliably at position 0. The global launcher
    (`cmdai.cmd`) and the npm wrapper (`bin/cmdai.js`) both inject
    `--workdir <path>` ahead of whatever the user typed, so `cmdai code --update`,
    `cmdai code --update` and `npx cmdai-code update` all arrive differently. The
    old `raw_args[0] == "update"` only ever matched one of those spellings, and
    the npm path fell through to argparse and tried to launch the TUI instead of
    updating.

    Flag values are skipped, or a directory called `update` would read as the
    update command.
    """
    words: List[str] = []
    skip_next = False
    for arg in argv:
        if skip_next:
            skip_next = False
            continue
        low = str(arg).lower()
        if low.startswith("-"):
            if "=" not in low and low in _VALUE_FLAGS:
                skip_next = True
            continue
        words.append(low)
    return words


_COMMANDS = frozenset({
    "run", "serve", "attach", "ci", "doctor", "map", "editor", "mcp",
    "tunnel", "addlocal", "update", "web", "tiny", "automations", "sdk",
})


def normalize_command_flags(argv: List[str]) -> List[str]:
    """Turn `cmdai code --update` into the argument list `update ...`.

    The command goes first and a leading `code`/`launch` is dropped, so both
    entry points see it at a fixed position even when a launcher put
    `--workdir <path>` in front. The bare form (`cmdai code update`) still
    works. Arguments without a command are returned unchanged.
    """
    skip_next = False
    for index, arg in enumerate(argv):
        low = arg.lower()
        if skip_next:
            skip_next = False
            continue
        name = low[2:] if low.startswith("--") else low
        # `--attach <url>` after a prompt flag is the option of a headless run.
        headless = name == "attach" and any(a in ("-p", "--print", "--prompt") for a in argv)
        if name in _COMMANDS and not headless:
            before = list(argv[:index])
            if before and before[-1].lower() in ("code", "launch"):
                before.pop()
            before = [a for a in before if a.lower() not in ("code", "launch")]
            return [name, *argv[index + 1:], *before]
        if low in ("code", "launch"):
            continue
        if not low.startswith("-"):
            break
        skip_next = low in _VALUE_FLAGS
    return list(argv)


def is_version_request(argv: List[str]) -> bool:
    """`cmdai --version`, `cmdai code -V`, `cmdai version`.

    Launchers inject `--workdir <path>`, so position 0 cannot be relied on.
    The editor handles its own flags.
    """
    words = _bare_words(argv)
    if "editor" in words[:2]:
        return False
    if words in (["version"], ["code", "version"]):
        return True
    only_prefix = all(w in ("code", "launch") for w in words)
    return only_prefix and any(a in ("--version", "-V") for a in argv)


def version_line() -> str:
    from . import __version__

    return f"CMDAI CODE {__version__}"


def _editor_target_args(argv: List[str]) -> List[str]:
    """Words meant for the editor: no flags, no flag values, no subcommand.

    `editor/main.py` is a separate application with its own options, so the
    launcher's own `--workdir` must not be forwarded to it.
    """
    return [a for a in _bare_words(argv) if a not in ("editor", "code", "launch")]


def handle_sdk(args: argparse.Namespace, server_only: bool) -> int:
    """`cmdai code --sdk`: the chat, only the server (`--background`), or `--stop`."""
    from .service.conversations import ServiceError
    from .service.server import DEFAULT_PORT, ensure_server, serve, stop_server

    workdir = os.path.abspath(normalize_separators(args.workdir))
    try:
        if args.stop:
            stopped, text = stop_server()
            print(f"  ⌬  {text}")
            return 0 if stopped else 1
        if server_only:
            return serve(workdir, args.host, args.port, args.token, args.sandbox)
        if args.host != "127.0.0.1" or args.port != DEFAULT_PORT or args.token:
            print("[!] --host, --port and --token are for the server alone. Add --background.", file=sys.stderr)
            return 1
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            print("[!] The chat needs a terminal. For the server alone: cmdai code --sdk --background", file=sys.stderr)
            return 1
        state = ensure_server(workdir, args.sandbox)
        from .sdk import CMDAIClient
        from .service.screen import run_screen
        return run_screen(CMDAIClient(workdir, args.provider, args.model, state["url"], state["token"]))
    except ServiceError as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 1


def main():
    setup_crash_logger()
    # Windows PL console (cp1250) can't encode box glyphs — force UTF-8 output.
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        if "acp" in sys.argv[1:4] and hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    raw_args = [a.lower() for a in sys.argv[1:]]
    words = _bare_words(sys.argv[1:])
    first = words[0] if words else ""

    sys.argv[1:] = normalize_command_flags(sys.argv[1:])
    if is_version_request(sys.argv[1:]):
        print(version_line())
        return

    # `help` / `-h` / `--help` print the CMDAI CODE help. Handled before
    # argparse so it never falls through to its own "usage: cmdai.py" output.
    # Both `cmdai code --editor` and `cmdai code --editor` mean the editor, and that
    # application handles its own `--help`; the app help must not swallow it.
    # Only the first two words are considered, so a `code`/`launch` prefix in
    # front of `editor` is skipped without letting a later argument disable the
    # app help.
    editor_early = bool(words[:2]) and "editor" in words[:2]
    if not editor_early and any(a in _HELP_TOKENS for a in raw_args):
        print_cli_help()
        return

    if "acp" in words[:2]:
        from cmdai.acp import ACPServer
        ACPServer(workdir=os.getcwd()).serve_stdio()
        return

    if "update" in words:
        sys.exit(handle_update(sys.argv[1:]))

    if "tunnel" in words or "tunel" in words:
        import secrets
        from .core.tunnel import find_cloudflared, launch_tunnel_terminal
        if not find_cloudflared():
            print("[!] cloudflared is not installed. Run /tunnel inside CMDAI CODE once to auto-install it.")
            sys.exit(1)
        tok = secrets.token_urlsafe(18)
        pin = f"{secrets.randbelow(1_000_000):06d}"
        launch_tunnel_terminal(mode="tunnel", token=tok, pin=pin)
        print(f"  ⌬  CMDAI CODE Remote Tunnel opened in a new terminal window (PIN: {pin}).")
        print("     Close that terminal window or press [Q] inside it to disconnect.")
        sys.exit(0)

    if "addlocal" in words or "add-model" in words:
        sys.exit(handle_add_local_model())

    if "mcp" in words:
        index = sys.argv[1:].index("mcp")
        sys.exit(handle_mcp(sys.argv[index + 2:]))

    parser = argparse.ArgumentParser(prog="cmdai code", add_help=False,
                                     description="CMDAI CODE - Next-gen Terminal Code Agent")
    parser.add_argument("command", nargs="?", default="launch", help="Command (code, launch)")
    parser.add_argument("--workdir", default=os.getcwd(), help="Target project working directory")
    parser.add_argument("--provider", default="", help="LLM Provider ID")
    parser.add_argument("-m", "--model", default="", help="Model ID")
    parser.add_argument("--worktree", nargs="?", const="session", default="", help="Start TUI inside an isolated git worktree (.cmdaicode/worktrees/<name>)")
    parser.add_argument("-c", "--continue", dest="continue_last", action="store_true", help="Resume the most recent session in the workspace")
    parser.add_argument("-s", "--session", "--resume", dest="resume", nargs="?", const="__latest__", default="", help="Resume a saved session by ID or prefix")
    parser.add_argument("-p", "--print", dest="print_mode", action="store_true", help="Run headless prompt without TUI")
    parser.add_argument("--format", "--output-format", dest="output_format", default="text", help="Output format: text|default|json|stream-json")
    parser.add_argument("-f", "--file", dest="files", action="append", default=[], help="Attach file(s) to prompt")
    parser.add_argument("--allowed-tools", dest="allowed_tools", default="", help="Comma-separated allowed tools")
    parser.add_argument("--disallowed-tools", dest="disallowed_tools", default="", help="Comma-separated disallowed tools")
    parser.add_argument("--max-turns", dest="max_turns", type=int, default=0, help="Max agent turns (0 = no limit)")
    parser.add_argument("--max-budget-usd", dest="max_budget_usd", type=float, default=0.0, help="Max estimated USD budget")
    parser.add_argument("--json-schema", dest="json_schema", default="", help="JSON schema string or path")
    parser.add_argument("--title", default="", help="Custom session title")
    parser.add_argument("--attach", default="", help="Attach to running cmdai code --serve URL")
    parser.add_argument("--port", type=int, default=4096, help="Port for cmdai code --sdk --background")
    parser.add_argument("--host", default="127.0.0.1", help="Host for cmdai code --sdk --background")
    parser.add_argument("--token", default="", help="Access token for the SDK server and --attach (or CMDAI_SERVER_TOKEN)")
    parser.add_argument("--background", action="store_true", help="With --sdk: only the server, without the chat")
    parser.add_argument("--stop", action="store_true", help="With --sdk: stop the server and every chat")
    parser.add_argument("--sandbox", action=argparse.BooleanOptionalAction, default=None, help="With --sdk: run commands isolated")
    parser.add_argument("--base", default="origin/main", help="Base git ref for cmdai code --ci review")
    parser.add_argument("--post", action="store_true", help="Post review comment to GitHub PR")
    parser.add_argument("--pr", default="", help="PR number for cmdai code --ci review")
    parser.add_argument("--install-launcher", action="store_true", help="Install global Windows PATH launcher")
    parser.add_argument("--install-bash", action="store_true", help="Download Bash for the command tool (Windows)")
    args, unknown = parser.parse_known_args()
    # Out of the environment, or every command the agent starts would inherit it.
    args.token = args.token or os.environ.pop("CMDAI_SERVER_TOKEN", "")

    if args.install_bash:
        from cmdai.core.shell import install_bash
        sys.exit(0 if install_bash() else 1)

    if args.install_launcher:
        install_global_launcher(silent=False)
        return

    try:
        install_global_launcher(silent=True)
    except Exception:
        pass

    # `cmdai code --editor` -> EDYTOR CMDAI (osobna aplikacja w `editor/`).
    #
    # To jest DODATKOWA gałąź, nie zamiana. Gałąź poniżej
    # (`if "editor" in raw_args`) obsługuje `cmdai code --editor` i
    # celowo zostaje nietknięta - to inna aplikacja, inny kod
    # (`cmdai.editor.editor_app`), inne zachowanie. Użytkownik
    # wyraźnie poprosił, żeby CMDAI CODE było niezależne.
    #
    # Uruchamiamy `editor/main.py` jako PROCES POTOMNY w tym samym
    # terminalu, a nie `import` - edytor ma własny `main()`,
    # własne ustawienia kodowania (SetConsoleOutputCP) i własny
    # `sys.path`. `import` przeplatałby te trzy rzeczy z CLI.
    subcmd = words[1] if len(words) > 1 and words[0] in ("code", "launch") else first
    sub_rest = words[2:] if len(words) > 1 and words[0] in ("code", "launch") else words[1:]

    if subcmd in ("sdk", "serve"):
        sys.exit(handle_sdk(args, server_only=subcmd == "serve" or args.background))

    if subcmd == "attach":
        from .core.local_auth import is_loopback
        from .sdk import CMDAIClient
        from .service.conversations import ServiceError
        if not sub_rest:
            print("Usage: cmdai code --attach <url> --token <token> [prompt]", file=sys.stderr)
            sys.exit(1)
        # As typed, not from `sub_rest`: those words are in lower case.
        target_url = next((a for a in unknown if a.lower() == sub_rest[0]), sub_rest[0])
        prompt = " ".join(a for a in unknown if a not in ("code", "launch", "attach", target_url)).strip()
        if not target_url.startswith(("http://", "https://")):
            target_url = f"http://{target_url}"
        # A folder of this computer means nothing to a server somewhere else.
        local = is_loopback(target_url.split("//", 1)[1].split("/", 1)[0])
        workdir = os.path.abspath(normalize_separators(args.workdir)) if local else "."
        client = CMDAIClient(workdir=workdir, provider=args.provider, model=args.model, base_url=target_url, token=args.token)
        try:
            client.health()
            if not prompt:
                from .service.screen import run_screen
                sys.exit(run_screen(client, owner=False))
            res = client.run(prompt, max_turns=args.max_turns, max_budget_usd=args.max_budget_usd)
        except ServiceError as exc:
            print(f"[!] {exc}", file=sys.stderr)
            sys.exit(1)
        if res.response:
            print(res.response)
        if res.error:
            print(f"Error: {res.error}", file=sys.stderr)
        sys.exit(0 if res.ok else 1)

    if subcmd == "ci" and sub_rest and sub_rest[0] == "review":
        from .core.ci_review import run_ci_review
        workdir = os.path.abspath(normalize_separators(args.workdir))
        res = run_ci_review(
            workdir=workdir,
            base_ref=args.base,
            provider=args.provider,
            model=args.model,
            post_comment=bool(args.post),
            pr_number=args.pr or None,
            max_turns=args.max_turns,
            max_budget_usd=args.max_budget_usd,
        )
        if res.get("response"):
            print(res["response"])
        if res.get("post_error"):
            print(f"[!] Failed to post PR comment: {res['post_error']}", file=sys.stderr)
        sys.exit(0 if res.get("ok") else 1)

    if subcmd == "run" or args.command == "run" or args.print_mode:
        import json as _json
        from .core.headless import combine_prompt_and_stdin, print_headless_result, run_headless

        prompt_tokens = [a for a in unknown if a not in ("code", "launch", "run")]
        raw_prompt = " ".join(prompt_tokens).strip()
        stdin_txt = ""
        try:
            if sys.stdin is not None and not sys.stdin.isatty():
                stdin_txt = sys.stdin.read()
        except Exception:
            stdin_txt = ""
        prompt = combine_prompt_and_stdin(raw_prompt, stdin_txt)
        if not prompt:
            print("Usage: cmdai code --run <prompt>", file=sys.stderr)
            sys.exit(1)

        workdir = os.path.abspath(normalize_separators(args.workdir))
        if args.attach:
            from .sdk import CMDAIClient
            client = CMDAIClient(workdir=workdir, provider=args.provider, model=args.model, base_url=args.attach, token=args.token)
            res = client.run(prompt, files=list(args.files or []), max_turns=args.max_turns, max_budget_usd=args.max_budget_usd)
            if res.response:
                print(res.response)
            if res.error:
                print(f"Error: {res.error}", file=sys.stderr)
            sys.exit(0 if res.ok else 1)

        schema_obj = None
        if args.json_schema:
            raw_schema = str(args.json_schema).strip()
            if os.path.isfile(raw_schema):
                with open(raw_schema, "r", encoding="utf-8") as sf:
                    schema_obj = _json.load(sf)
            else:
                schema_obj = _json.loads(raw_schema)

        allowed = [t.strip() for t in str(args.allowed_tools or "").split(",") if t.strip()] or None
        disallowed = [t.strip() for t in str(args.disallowed_tools or "").split(",") if t.strip()] or None
        fmt = (args.output_format or "text").strip().lower()
        is_stream = fmt in ("stream-json", "stream_json", "ndjson")

        def _ndjson_ev(ev: Dict[str, Any]) -> None:
            print(_json.dumps(ev, ensure_ascii=False), flush=True)

        sid = "" if args.resume in ("", "__latest__") else str(args.resume)
        cont = bool(args.continue_last or args.resume == "__latest__")
        res = run_headless(
            prompt=prompt,
            workdir=workdir,
            provider=args.provider,
            model=args.model,
            continue_session=cont,
            session_id=sid,
            title=args.title,
            files=list(args.files or []),
            output_format=fmt,
            max_turns=args.max_turns,
            allowed_tools=allowed,
            disallowed_tools=disallowed,
            max_budget_usd=args.max_budget_usd,
            json_schema=schema_obj,
            on_event=_ndjson_ev if is_stream else None,
        )
        sys.exit(print_headless_result(res, output_format=fmt))

    if first == "editor":
        sys.exit(launch_cmdaieditor(_editor_target_args(sys.argv[1:])))

    if "editor" in words:
        sys.exit(launch_cmdaieditor(_editor_target_args(sys.argv[1:])))

    settings = get_settings()
    if args.provider:
        settings.config["default_provider"] = args.provider
    if args.model:
        settings.config["default_model"] = args.model

    workdir = os.path.abspath(normalize_separators(args.workdir))
    if getattr(args, "worktree", ""):
        from .core.worktree import create_worktree
        wt_res = create_worktree(workdir, args.worktree)
        if not wt_res.get("ok"):
            print(f"[!] Worktree error: {wt_res.get('error', 'Failed to create worktree')}")
            sys.exit(1)
        workdir = wt_res["path"]
        print(f"  ⌬  Isolated git worktree active: {wt_res['branch']} -> {workdir}")
    try:
        sys.stdout.write("\x1b]11;#000000\x07")
        sys.stdout.flush()
    except Exception:
        pass

    resume_target = (
        "__latest__"
        if getattr(args, "continue_last", False)
        else str(getattr(args, "resume", "") or "").strip()
    )
    import time as _time
    _started_at = _time.monotonic()
    app = None
    try:
        app = CMDAICodeTUI(workdir=workdir, resume_session=resume_target)
        app.run()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            sys.stdout.write("\x1b]111\x07")
            sys.stdout.flush()
        except Exception:
            pass
        if app is not None:
            try:
                _stats = getattr(app, "stats", {}) or {}
                _sess_name = str(getattr(app, "session_title", "") or getattr(app, "current_session_id", "") or "New session")
                print_exit_summary(
                    session_name=_sess_name,
                    duration_sec=_time.monotonic() - _started_at,
                    tokens_in=int(_stats.get("tokens_in", 0) or 0),
                    tokens_out=int(_stats.get("tokens_out", 0) or 0),
                )
            except Exception:
                pass


if __name__ == "__main__":
    main()
