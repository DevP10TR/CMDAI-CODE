import argparse
import os
import sys
import traceback

APP_ROOT = os.path.dirname(os.path.abspath(__file__))
SRC_PATH = os.path.join(APP_ROOT, "src")
if APP_ROOT not in sys.path:
    sys.path.append(APP_ROOT)
if SRC_PATH not in sys.path:
    sys.path.insert(0, SRC_PATH)
else:
    sys.path.remove(SRC_PATH)
    sys.path.insert(0, SRC_PATH)

from cmdai.core.launcher import install_global_launcher
from cmdai.core.path_utils import normalize_separators
from cmdai.core.settings import get_settings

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


def handle_update():
    """Updates CMDAI CODE from GitHub repository with CC branding and animated progress bar."""
    try:
        from cmdai.cli import handle_update as _cli_update
        return _cli_update(sys.argv[1:])
    except Exception as e:
        print(f"\n[!] Update error: {e}")
        return 1


def handle_add_local_model():
    """Opens Windows File Explorer dialog to pick a local model (*.gguf) and imports it into models/."""
    import shutil
    import json

    try:
        from cmdai.core.branding import get_hero_logo, get_plain_logo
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
        print("\n  CMDAI CODE — Add Local Model (GGUF)\n")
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
    models_dir = os.path.join(APP_ROOT, "models")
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
            print("[✔] Copying completed successfully!")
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
            print(f"[✔] Updated config.json — model '{model_filename}' set as default local model!")
        except Exception as e:
            print(f"[!] Warning updating config: {e}")

    print("\n[✔] Success: Model is ready for use in CMDAI CODE.")
    print("    Launch the assistant by running: cmdai code\n")
    return 0

def handle_mcp(mcp_args: list) -> int:
    """Command-line interface for managing Model Context Protocol (MCP) servers."""
    from cmdai.mcp.client import MCPClient, sanitize_name

    client = MCPClient()
    cfg_path = client.config_file(APP_ROOT)
    servers = client.load_config(APP_ROOT)

    if not mcp_args or mcp_args[0] in ("-h", "--help", "help"):
        print("\n" + "=" * 65)
        print("  ⌬  CMDAI CODE — Model Context Protocol (MCP)")
        print("=" * 65 + "\n")
        print(f"  Plik konfiguracyjny / Config: {cfg_path}\n")
        print("Użycie / Usage:")
        print("  cmdai code --mcp list                  Lista skonfigurowanych serwerów MCP")
        print("  cmdai code --mcp add <nazwa> --url <url>   Dodanie serwera HTTP (np. xph-docs)")
        print("  cmdai code --mcp add <nazwa> <komenda> [arg...]  Dodanie serwera stdio")
        print("  cmdai code --mcp remove <nazwa>        Usunięcie serwera")
        print("  cmdai code --mcp enable <nazwa>        Włączenie serwera")
        print("  cmdai code --mcp disable <nazwa>       Wyłączenie serwera")
        print("  cmdai code --mcp test <nazwa>          Test połączenia i lista narzędzi")
        print()
        return 0

    sub = mcp_args[0].lower()

    if sub in ("list", "ls", "status"):
        print("\n" + "=" * 65)
        print("  ⌬  CMDAI CODE — Serwery MCP / MCP Servers")
        print("=" * 65)
        print(f"  Konfiguracja / Config: {cfg_path}\n")
        if not servers:
            print("  [i] Brak skonfigurowanych serwerów MCP.")
            print("      Dodaj serwer np.: cmdai code --mcp add xph-docs --url http://127.0.0.1:8765/mcp\n")
            return 0

        print(f"  {'Nazwa / Name':<18} {'Typ':<8} {'Status/URL/Komenda':<32} {'Autostart':<10}")
        print("  " + "-" * 70)
        for name, s in sorted(servers.items()):
            stype = s.get("type") or ("http" if s.get("url") else "stdio")
            details = s.get("url") or (s.get("command", "") + " " + " ".join(s.get("args", []))).strip()
            if len(details) > 30:
                details = details[:29] + "…"
            enabled = s.get("enabled", True)
            auto = "tak" if s.get("autostart", True) else "nie"
            status_str = f"[{'aktywny' if enabled else 'wyłączony'}] {details}"
            print(f"  {name:<18} {stype:<8} {status_str:<32} {auto:<10}")
        print()
        return 0

    if sub == "add":
        if len(mcp_args) < 2:
            print("[!] Użycie: cmdai code --mcp add <nazwa> [--url <url> | <komenda> [args]]")
            return 1
        name = sanitize_name(mcp_args[1])
        rest = mcp_args[2:]
        if "--url" in rest:
            u_idx = rest.index("--url")
            if u_idx + 1 >= len(rest):
                print("[!] Brak adresu URL po fladze --url.")
                return 1
            url = rest[u_idx + 1]
            entry = {"type": "http", "url": url, "autostart": True, "enabled": True}
        elif any(a.startswith("http://") or a.startswith("https://") for a in rest):
            url = [a for a in rest if a.startswith("http://") or a.startswith("https://")][0]
            entry = {"type": "http", "url": url, "autostart": True, "enabled": True}
        else:
            if not rest:
                print("[!] Podaj URL (--url http://...) lub komendę (np. npx, python).")
                return 1
            cmd = rest[0]
            c_args = rest[1:]
            entry = {
                "type": "stdio",
                "command": cmd,
                "args": c_args,
                "autostart": True,
                "enabled": True,
            }

        servers[name] = entry
        if client.save_config(servers, APP_ROOT):
            print(f"\n[✔] Pomyślnie dodano serwer MCP '{name}' do konfiguracji: {cfg_path}\n")
            return 0
        else:
            print(f"[!] Błąd zapisu konfiguracji: {client.load_error}")
            return 1

    if sub in ("remove", "rm", "delete"):
        if len(mcp_args) < 2:
            print("[!] Użycie: cmdai code --mcp remove <nazwa>")
            return 1
        name = sanitize_name(mcp_args[1])
        if name not in servers:
            print(f"[!] Nie znaleziono serwera '{name}'. Dostępne: {', '.join(servers.keys()) or 'brak'}")
            return 1
        del servers[name]
        if client.save_config(servers, APP_ROOT):
            print(f"\n[✔] Serwer MCP '{name}' został usunięty z konfiguracji.\n")
            return 0
        else:
            print(f"[!] Błąd zapisu: {client.load_error}")
            return 1

    if sub in ("enable", "disable"):
        if len(mcp_args) < 2:
            print(f"[!] Użycie: cmdai code --mcp {sub} <nazwa>")
            return 1
        name = sanitize_name(mcp_args[1])
        if name not in servers:
            print(f"[!] Nie znaleziono serwera '{name}'.")
            return 1
        servers[name]["enabled"] = (sub == "enable")
        if client.save_config(servers, APP_ROOT):
            state_pl = "włączony" if sub == "enable" else "wyłączony"
            print(f"\n[✔] Serwer MCP '{name}' został {state_pl}.\n")
            return 0
        else:
            print(f"[!] Błąd zapisu: {client.load_error}")
            return 1

    if sub in ("test", "check"):
        if len(mcp_args) < 2:
            print("[!] Użycie: cmdai code --mcp test <nazwa>")
            return 1
        name = sanitize_name(mcp_args[1])
        if name not in servers:
            print(f"[!] Nie znaleziono serwera '{name}'. Dostępne: {', '.join(servers.keys()) or 'brak'}")
            return 1
        print(f"\n[*] Łączenie z serwerem MCP '{name}'...")
        client.configure(APP_ROOT)
        server = client.servers.get(name)
        if not server:
            print("[!] Nie można utworzyć instancji serwera.")
            return 1
        ok = server.connect()
        if ok:
            print(f"[✔] Połączono pomyślnie z '{name}'!")
            print(f"    Informacje: {server.server_info.get('name', name)} v{server.server_info.get('version', '?')}")
            print(f"    Liczba narzędzi: {len(server.tools)}")
            for t in server.tools:
                print(f"      - {t.get('name')}: {t.get('description', '')[:60]}")
            print()
            server.stop()
            return 0
        else:
            print(f"[!] Błąd połączenia z '{name}': {server.error}\n")
            return 1

    print(f"[!] Nieznane polecenie mcp: '{sub}'. Wpisz: cmdai code --mcp help")
    return 1


def main():
    setup_crash_logger()
    try:
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    from cmdai.cli import is_version_request, normalize_command_flags, version_line
    sys.argv[1:] = normalize_command_flags(sys.argv[1:])
    if is_version_request(sys.argv[1:]):
        print(version_line())
        return

    raw_args = [a.lower() for a in sys.argv[1:]]
    args_joined = " ".join(raw_args)

    if len(raw_args) >= 1 and raw_args[0] == "mcp":
        sys.exit(handle_mcp(sys.argv[2:]))
    if len(raw_args) >= 2 and raw_args[0] == "code" and raw_args[1] == "mcp":
        sys.exit(handle_mcp(sys.argv[3:]))

    if "code update" in args_joined or (len(raw_args) >= 1 and raw_args[0] == "update"):
        sys.exit(handle_update())

    if "code addlocal" in args_joined or "addlocal" in args_joined or "add-model" in args_joined:
        sys.exit(handle_add_local_model())

    from cmdai.cli import _HELP_TOKENS, _bare_words, print_cli_help
    bare = _bare_words(sys.argv[1:])
    if (
        any(h in raw_args for h in _HELP_TOKENS)
        or "help" in bare[:2]
    ) and "editor" not in bare[:2]:
        print_cli_help()
        return

    _sub = bare[1] if len(bare) >= 2 and bare[0] in ("code", "launch") else (bare[0] if bare else "")
    if _sub in ("run", "serve", "attach", "ci", "acp", "sdk") or "-p" in raw_args or "--print" in raw_args:
        from cmdai.cli import main as _cli_main
        _cli_main()
        return

    parser = argparse.ArgumentParser(
        prog="cmdai",
        description="CMDAI CODE - Next-gen Terminal Code Agent",
        add_help=False,
    )
    parser.add_argument("command", nargs="?", default="", help="Command (code, update, addlocal, editor)")
    parser.add_argument("path", nargs="?", default="", help="Optional project directory or file")
    parser.add_argument("--workdir", default="", help="Target project working directory")
    parser.add_argument("--provider", default="", help="LLM Provider ID")
    parser.add_argument("--model", default="", help="Model ID")
    parser.add_argument("--port", type=int, default=8787, help="Port for `cmdai code --web` (default: 8787)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser in `cmdai code --web`")
    parser.add_argument("-p", "--prompt", default="", help="Run a single headless prompt and exit")
    parser.add_argument("--resume", "-r", default="", help="Resume a saved session by title or ID")
    parser.add_argument("--continue", dest="continue_session", action="store_true", help="Continue the latest session")
    parser.add_argument("--output-format", default="text", choices=["text", "json"], help="Headless output format")
    parser.add_argument("--install-launcher", action="store_true", help="Install global Windows PATH launcher")
    parser.add_argument("--install-bash", action="store_true", help="Download Bash for the command tool (Windows)")
    parser.add_argument("-h", "--help", action="store_true", help="Show help message")
    args, unknown = parser.parse_known_args()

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

    if (
        args.help
        or args.command in ("help", "-h", "--help")
        or (args.command == "code" and args.path in ("help", "-h", "--help"))
    ):
        print_usage = True
    else:
        print_usage = False

    if args.command in ("update", "code-update") or "code update" in args_joined:
        sys.exit(handle_update())

    if args.command == "doctor" or (args.command == "code" and str(args.path or "").lower() == "doctor") or "code doctor" in args_joined:
        from cmdai.core.doctor import run_doctor
        sys.exit(run_doctor())

    if args.command == "tiny" or (args.command == "code" and str(args.path or "").lower() == "tiny"):
        from cmdai.core.tiny_cli import run_tiny_cli
        extra_dir = ""
        for idx_a, raw_a in enumerate(sys.argv[1:]):
            if raw_a.lower() == "tiny" and idx_a + 1 < len(sys.argv[1:]):
                cand = sys.argv[1 + idx_a + 1]
                if not cand.startswith("-"):
                    extra_dir = cand
                break
        tiny_wd = os.path.abspath(normalize_separators(args.workdir or extra_dir or os.getcwd()))
        sys.exit(
            run_tiny_cli(
                workdir=tiny_wd,
                provider=args.provider,
                model=args.model,
                continue_session=args.continue_session,
            )
        )

    words = [str(w or "").lower() for w in (args.command, args.path, *unknown)]
    if "automations" in words[:2] and words[0] in ("code", "automations"):
        from cmdai.core.automations_part import run_command
        rest = words[words.index("automations") + 1:]
        sys.exit(run_command(next((w for w in rest if w in ("install", "update", "remove")), "")))

    web_target = args.command == "web" or (
        args.command == "code" and str(args.path or "").lower() in ("web", "webui")
    )
    wants_install = "install" in [str(u).lower() for u in (args.path, *unknown)]

    if web_target and wants_install:
        # `cmdai code --web install` - an explicit install, never triggered by
        # merely starting the web UI.
        from cmdai.core.web_runner import install_web_ui
        sys.exit(install_web_ui())

    if args.command == "web" or (args.command == "code" and str(args.path or "").lower() == "web"):
        from cmdai.core.web_runner import run_web_ui
        # Do NOT force terminal CWD as workspace; let web_runner use saved workspace
        # unless the user explicitly passed --workdir.
        explicit_wd = os.path.abspath(normalize_separators(args.workdir)) if args.workdir else ""
        sys.exit(
            run_web_ui(
                workdir=explicit_wd,
                port=args.port,
                open_browser=(not args.no_browser),
                provider=args.provider,
                model=args.model,
            )
        )

    if args.command in ("tunnel", "tunel") or (args.command == "code" and str(args.path or "").lower() in ("tunnel", "tunel")):
        import secrets
        from cmdai.core.tunnel import find_cloudflared, launch_tunnel_terminal
        if not find_cloudflared():
            print("[!] cloudflared is not installed. Run /tunnel inside CMDAI CODE once to auto-install it.")
            sys.exit(1)
        if args.workdir:
            try:
                os.chdir(os.path.abspath(args.workdir))
            except Exception:
                pass
        tok = secrets.token_urlsafe(18)
        pin = f"{secrets.randbelow(1_000_000):06d}"
        launch_tunnel_terminal(mode="tunnel", token=tok, pin=pin)
        print(f"  ⌬  CMDAI CODE Remote Tunnel opened in a new terminal window (PIN: {pin}).")
        print("     Close that terminal window or press [Q] inside it to disconnect.")
        sys.exit(0)

    if args.command in ("addlocal", "add-model", "code-addlocal") or "code addlocal" in args_joined:
        sys.exit(handle_add_local_model())

    if args.command == "map" or (len(sys.argv) > 1 and sys.argv[1].lower() == "map"):
        from cmdai.tui.map_app import CMDAIMapApp
        target_dir = normalize_separators(args.path or args.workdir or os.getcwd())
        CMDAIMapApp(workdir=os.path.abspath(target_dir)).run()
        return

    if args.command == "editor" or (len(sys.argv) > 1 and sys.argv[1].lower() == "editor"):
        try:
            from editor.ui.app import CMDAIEditorApp
            editor_cls = CMDAIEditorApp
        except Exception:
            from cmdai.editor.editor_app import CMDAICodeEditor
            editor_cls = CMDAICodeEditor
        target_file = args.path or "."
        for a in (sys.argv[2:] if sys.argv[1].lower() == "editor" else sys.argv[1:]):
            if not a.startswith("-") and a.lower() != "editor":
                target_file = a
                break
        target_file = normalize_separators(target_file)
        app = editor_cls(initial_path=os.path.abspath(target_file))
        app.run()
        return

    # Check if a directory or file was passed as first argument instead of 'code'
    if args.command and args.command not in ("code", "app") and not print_usage:
        if os.path.exists(args.command) and not args.path:
            args.path = args.command
            args.command = "code"

    if print_usage or (args.command and args.command not in ("code", "app", "")):
        print("""
  \x1b[97m██████╗███╗   ███╗██████╗  █████╗ ██╗   ██████╗ ██████╗ ██████╗ ███████╗
 ██╔════╝████╗ ████║██╔══██╗██╔══██╗██║  ██╔════╝██╔═══██╗██╔══██╗██╔════╝
 ██║     ██╔████╔██║██║  ██║███████║██║  ██║     ██║   ██║██║  ██║█████╗  
 ██║     ██║╚██╔╝██║██║  ██║██╔══██║██║  ██║     ██║   ██║██║  ██║██╔══╝  
 ╚██████╗██║ ╚═╝ ██║██████╔╝██║  ██║██║  ╚██████╗╚██████╔╝██████╔╝███████╗
  ╚═════╝╚═╝     ╚═╝╚═════╝ ╚═╝  ╚═╝╚═╝   ╚═════╝ ╚═════╝ ╚═════╝ ╚══════╝\x1b[0m

  \x1b[1;36m⌬  CMDAI CODE\x1b[0m \x1b[90m· Autonomous Terminal Coding Agent · Local GGUF · Cloud · Voice\x1b[0m
  \x1b[90m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\x1b[0m

  \x1b[1;97mUsage\x1b[0m
  \x1b[90m────────────────────────────────────────────────────────────────\x1b[0m
    \x1b[36mcmdai code [dir]\x1b[0m               Launch CMDAI CODE in the workspace
    \x1b[36mcmdai code --tiny [dir]\x1b[0m        Launch inline lightweight terminal mode (no alt-screen)
    \x1b[36mcmdai code --automations install\x1b[0m Install scheduled automations (also: update, remove)
    \x1b[36mcmdai code --web [--port 8787]\x1b[0m Launch Rust-hosted CMDAI CODE Web UI locally
    \x1b[36mcmdai code --tunnel\x1b[0m            Open Remote Tunnel (QR + PIN) in a new terminal
    \x1b[36mcmdai code --help\x1b[0m              Show this CLI help without starting TUI
    \x1b[36mcmdai code --doctor\x1b[0m            Run system, GPU, voice & API provider diagnostics
    \x1b[36mcmdai code --editor [file]\x1b[0m     Open the built-in terminal code editor
    \x1b[36mcmdai code --map [dir]\x1b[0m         Interactive AST Mind Map & dependency graph
    \x1b[36mcmdai code --mcp <cmd>\x1b[0m         Manage MCP servers (list, add, remove, test)
    \x1b[36mcmdai code --addlocal\x1b[0m          Import a local .gguf model
    \x1b[36mcmdai code --update\x1b[0m            Pull latest updates & sync dependencies
    \x1b[36mcmdai --install-launcher\x1b[0m       Install global Windows PATH launcher

  \x1b[1;97mHeadless CLI Mode (no TUI)\x1b[0m
  \x1b[90m────────────────────────────────────────────────────────────────\x1b[0m
    cmdai -p "find bugs in auth.py"           Run a single prompt and exit
    cmdai -p "continue" --continue            Continue latest session in workdir
    git diff | cmdai -p "review changes"      Read context from stdin pipe
    cmdai -p "analyze" --output-format json   Emit structured JSON output

  \x1b[1;97mOptions\x1b[0m
  \x1b[90m────────────────────────────────────────────────────────────────\x1b[0m
    --workdir <path>               Project working directory (default: current)
    --provider <id>                LLM provider ID (e.g. local_gguf, localllmapi, openrouter)
    --model <id>                   Model filename or provider model ID
    -p, --prompt <text>            Headless mode (run prompt without TUI)
    --resume, -r <id|title>        Resume a saved session by title or ID
    --continue                     Continue the latest session
    --output-format <fmt>          Headless output format: text | json
    -h, --help                     Show this help message

  \x1b[1;97mIn-App Slash Commands\x1b[0m
  \x1b[90m────────────────────────────────────────────────────────────────\x1b[0m
    \x1b[36m/models, /hf, /pull\x1b[0m            Switch models or download .gguf from Hugging Face
    \x1b[36m/voicemodel\x1b[0m                    Configure offline Whisper or API voice dictation (F2)
    \x1b[36m/mode, /thinking, /params\x1b[0m      Switch auto/plan/code, reasoning level & gen params
    \x1b[36m/sessions, /new, /branch\x1b[0m       Manage, switch, or branch conversation sessions
    \x1b[36m/tunnel, /share, /unshare\x1b[0m      Remote Rust Web UI (QR + Cloudflare) & session sharing
    \x1b[36m/git, /diff, /commit, /revert\x1b[0m  Inspect git diffs, commit, or revert checkpoints
    \x1b[36m/plan, /todo, /bg\x1b[0m              Manage task checklists & background subagents (Ctrl+B)
    \x1b[36m/ctx, /add, /drop, /memory\x1b[0m     Manage pinned context files & persistent memory
    \x1b[36m/editor, /map, /mcp, /plugins\x1b[0m  Built-in editor, AST map, MCP servers & plugins
    \x1b[36m/settings, /update, /help\x1b[0m      App settings (Flash Attn, KV cache, Keyring) & help

  \x1b[90m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\x1b[0m
  \x1b[90mhttps://github.com/DevP10TR/CMDAI-CODE\x1b[0m
""")
        return

    settings = get_settings()
    if args.provider:
        settings.config["default_provider"] = args.provider
    if args.model:
        settings.config["default_model"] = args.model

    workdir = os.path.abspath(normalize_separators(args.path or args.workdir or os.getcwd()))
    try:
        os.chdir(workdir)
    except Exception:
        pass

    stdin_text = ""
    try:
        if sys.stdin is not None and not sys.stdin.isatty():
            stdin_text = sys.stdin.read()
    except Exception:
        stdin_text = ""

    if args.prompt or stdin_text.strip():
        from cmdai.core.headless import combine_prompt_and_stdin, print_headless_result, run_headless
        combined_prompt = combine_prompt_and_stdin(args.prompt, stdin_text)
        res = run_headless(
            prompt=combined_prompt,
            workdir=workdir,
            provider=args.provider,
            model=args.model,
            continue_session=args.continue_session,
            output_format=args.output_format,
        )
        sys.exit(print_headless_result(res, output_format=args.output_format))
    try:
        sys.stdout.write("\x1b[2J\x1b[3J\x1b[H\x1b]11;#000000\x07")
        sys.stdout.flush()
    except Exception:
        pass

    resume_target = (
        "__latest__"
        if getattr(args, "continue_session", False)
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
                from cmdai.cli import print_exit_summary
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
    if "acp" in [a.lower() for a in sys.argv[1:3]]:
        from cmdai.acp import ACPServer
        ACPServer(workdir=os.getcwd()).serve_stdio()
        sys.exit(0)
    main()

