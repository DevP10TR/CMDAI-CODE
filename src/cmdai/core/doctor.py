import os
import shutil
import subprocess
import sys
from typing import List, Tuple


def run_doctor() -> int:
    import psutil
    from . import secret_store
    from .branding import get_hero_logo, get_plain_logo
    from .providers import PROVIDERS_CATALOG, load_custom_providers
    from .resource_limits import get_dynamic_context_limit
    from .settings import get_settings

    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    settings = get_settings()
    cfg = settings.config
    try:
        load_custom_providers()
    except Exception:
        pass

    # ── 1. System & Runtime ──────────────────────────────────────────────────
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 10)

    git_ver = "Not installed"
    git_ok = False
    try:
        git_ver = subprocess.check_output(["git", "--version"], stderr=subprocess.DEVNULL, text=True).strip()
        git_ok = True
    except Exception:
        pass

    vm = psutil.virtual_memory()
    total_ram_gb = vm.total / (1024**3)
    avail_ram_gb = vm.available / (1024**3)
    ram_ok = avail_ram_gb >= 2.0

    vulkan_installed = bool(
        os.environ.get("VULKAN_SDK") or shutil.which("vulkan-1.dll") or os.path.exists(r"C:\VulkanSDK")
    )

    llama_ok = False
    try:
        import llama_cpp
        llama_ok = True
        llama_ver = getattr(llama_cpp, "__version__", "installed")
    except Exception:
        llama_ver = "Not installed"

    # ── 2. Active Configuration & Voice ──────────────────────────────────────
    active_loader = str(cfg.get("active_loader", "cpu") or "cpu").upper()
    flash_attn = bool(cfg.get("flash_attn", True))
    kv_type = str(cfg.get("kv_cache_type", "auto") or "auto")
    use_kr = bool(cfg.get("settings", {}).get("use_system_keyring", True)) and secret_store.available()
    key_warning = settings.key_storage_warning()

    def_prov = str(cfg.get("default_provider", "local_gguf") or "local_gguf")
    def_mod = str(cfg.get("default_model", "") or "(not set)")
    def_mod_disp = def_mod
    eff_prov, eff_mod = def_prov, def_mod
    if def_prov == "orchestrator":
        preset = settings.get_orchestrator_preset(def_mod)
        if preset:
            p_name = str(preset.get("name") or "Orchestrator").strip()
            p_mod_full = str(preset.get("planner_model") or "").strip()
            c_mod_full = str(preset.get("coder_model") or "").strip()
            p_short = p_mod_full.split("/")[-1]
            c_short = c_mod_full.split("/")[-1]
            if len(p_short) > 22:
                p_short = p_short[:21] + "…"
            if len(c_short) > 22:
                c_short = c_short[:21] + "…"
            def_mod_disp = f"{p_name} ({p_short} → {c_short})"
            eff_prov = str(preset.get("planner_provider") or def_prov)
            eff_mod = p_mod_full or def_mod
    dyn_limit = get_dynamic_context_limit(eff_mod, eff_prov)

    vcfg = cfg.get("voice", {}) if isinstance(cfg.get("voice"), dict) else {}
    v_prov = str(vcfg.get("provider", "local") or "local")
    v_mod = str(vcfg.get("model", "small") or "small")
    v_lang = str(vcfg.get("language", "auto") or "auto")
    try:
        from .voice import is_voice_model_ready
        v_ready, _ = is_voice_model_ready()
    except Exception:
        v_ready = False

    # ── 3. All API & Local Providers ─────────────────────────────────────────
    all_pids = list(PROVIDERS_CATALOG.keys())
    ready_rows: List[Tuple[str, str]] = []
    unset_rows: List[Tuple[str, str]] = []

    for pid in all_pids:
        pinfo = PROVIDERS_CATALOG[pid]
        pname = str(getattr(pinfo, "name", pid) or pid)
        if len(pname) > 28:
            pname = pname[:25] + "..."
        key_val = settings.get_api_key(pid)
        key_src = settings.get_api_key_source(pid)
        is_local_or_keyless = (
            pid in ("local_gguf", "localllmapi", "ollama", "lmstudio", "opencode")
            or not getattr(pinfo, "requires_key", True)
        )
        if is_local_or_keyless and not key_val:
            ready_rows.append((pname, "Local / Keyless"))
        elif key_val:
            masked = key_val[:4] + "..." + key_val[-3:] if len(key_val) > 8 else "***"
            src_tag = f", {key_src}" if key_src else ""
            ready_rows.append((pname, f"Configured ({masked}{src_tag})"))
        else:
            unset_rows.append((pname, "Not set"))

    base_dir = getattr(settings, "base_dir", "") or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    )
    sessions_dir = os.path.join(base_dir, "app", "sessions")
    sess_count = 0
    if os.path.exists(sessions_dir):
        sess_count = sum(1 for f in os.listdir(sessions_dir) if f.endswith(".json"))

    # ── Render using the same Rich layout as `cmdai code --help` ───────────────
    logo = get_hero_logo()
    plain_lines = get_plain_logo().splitlines()
    width = max((len(l) for l in plain_lines), default=0)
    tagline = "System & Provider Diagnostics"
    pad = " " * max(0, (width - len(tagline)) // 2)

    try:
        from rich import box
        from rich.console import Console
        from rich.markup import escape as _esc
        from rich.table import Table

        console = Console(highlight=False)
        for line in logo.splitlines():
            console.print(line)
        console.print(f"\n{pad}[bold white]{tagline}[/]\n", markup=True, highlight=False)

        def _section(title: str, rows: List[Tuple[str, str, str]]) -> None:
            tbl = Table(
                title=f"[bold #58a6ff]{_esc(title)}[/]",
                title_justify="left",
                box=box.SIMPLE_HEAD,
                show_header=False,
                pad_edge=True,
                padding=(0, 2),
                expand=False,
            )
            tbl.add_column("Item", style="bold #e6edf3", no_wrap=True)
            tbl.add_column("Value")
            for icon, label, val in rows:
                tbl.add_row(f"{icon}  {_esc(label)}", val)
            console.print(tbl)

        _section("System & Runtime", [
            ("[#7ee787]✔[/]" if py_ok else "[#f85149]✖[/]", "Python", f"{_esc(py_ver)} [dim]({_esc(sys.executable)})[/]"),
            ("[#7ee787]✔[/]" if git_ok else "[#f85149]✖[/]", "Git", _esc(git_ver)),
            ("[#7ee787]✔[/]" if ram_ok else "[#d29922]![/]", "System RAM", f"{avail_ram_gb:.1f} GB free [dim]/ {total_ram_gb:.1f} GB total[/]"),
            ("[#7ee787]✔[/]" if vulkan_installed else "[#d29922]![/]", "Vulkan SDK", "[#7ee787]Detected[/]" if vulkan_installed else "[dim]Not detected (CPU mode)[/]"),
            ("[#7ee787]✔[/]" if llama_ok else "[#d29922]![/]", "llama-cpp-python", _esc(llama_ver)),
        ])

        _section("Active Configuration", [
            ("[#58a6ff]·[/]", "Default Provider", _esc(def_prov)),
            ("[#58a6ff]·[/]", "Default Model", f"{_esc(def_mod_disp)} [dim](L_ctx: {dyn_limit:,} tokens)[/]"),
            ("[#58a6ff]·[/]", "GGUF Runtime", f"loader={_esc(active_loader)} · flash_attn={'ON' if flash_attn else 'OFF'} · kv={_esc(kv_type)}"),
            ("[#58a6ff]·[/]", "API Keyring", "ON (system password store)" if use_kr else "[dim]OFF (config.json / env)[/]"),
            *([("[#d29922]![/]", "API Keys", _esc(key_warning))] if key_warning else []),
            ("[#7ee787]✔[/]" if v_ready else "[#d29922]![/]", "Voice Dictation", f"{_esc(v_prov)}:{_esc(v_mod)} ({_esc(v_lang)}) — " + ("[#7ee787]Ready[/]" if v_ready else "[#d29922]Not installed / no key[/]")),
        ])

        prov_rows: List[Tuple[str, str, str]] = []
        for pname, status in ready_rows:
            prov_rows.append(("[#7ee787]●[/]", pname, f"[#7ee787]{_esc(status)}[/]"))
        for pname, status in unset_rows:
            prov_rows.append(("[dim]○[/]", pname, f"[dim]{_esc(status)}[/]"))
        _section(f"Providers ({len(all_pids)})", prov_rows)

        console.print(
            f"  [bold #7ee787]✔ Doctor complete[/]  [dim]·  Ready providers: {len(ready_rows)}/{len(all_pids)}  ·  Saved sessions: {sess_count}[/]\n",
            markup=True,
            highlight=False,
        )
    except Exception:
        print(get_plain_logo())
        print("\n" + tagline.center(width))
        print(f"\n  Python: {py_ver} | Git: {git_ver} | RAM: {avail_ram_gb:.1f}/{total_ram_gb:.1f} GB")
        print(f"  Provider: {def_prov} | Model: {def_mod_disp}")
        print(f"  Ready providers: {len(ready_rows)}/{len(all_pids)} | Saved sessions: {sess_count}\n")

    return 0
