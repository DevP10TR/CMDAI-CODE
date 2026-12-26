<div align="center">
  <img src="assets/banner.png" alt="CMDAI CODE" width="100%" />

  <p align="center">
    <a href="#"><img src="https://img.shields.io/badge/Python-3.10%2B-blue.svg?style=flat-square&logo=python" alt="Python 3.10+"></a>
    <a href="#"><img src="https://img.shields.io/badge/Local%20Inference-GGUF%20%2F%20llama.cpp-brightgreen.svg?style=flat-square" alt="llama.cpp"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Personal%20%2F%20Non--Commercial-blue.svg?style=flat-square" alt="License"></a>
  </p>

  <p><strong>An autonomous coding agent that lives in your terminal.</strong><br />
  Run completely offline with local GGUF models, or plug in any cloud provider you already use.</p>

  <p>
    <a href="#install">Install</a> ·
    <a href="#why-cmdai-code">Why CMDAI CODE</a> ·
    <a href="#core-features">Features</a> ·
    <a href="#slash-commands">Commands</a> ·
    <a href="#keybindings">Shortcuts</a> ·
    <a href="#project-structure">Structure</a>
  </p>
</div>

---

## Install

Pick whichever way you prefer — every method gives you the global `cmdai` command.

### PowerShell *(recommended — no Git or Node.js required)*
```powershell
irm https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/main/install.ps1 | iex
```

### npx *(run instantly without installing)*
```bash
npx github:DevP10TR/CMDAI-CODE
```

### npm
```bash
npm install -g github:DevP10TR/CMDAI-CODE
```

### pip
```bash
pip install git+https://github.com/DevP10TR/CMDAI-CODE.git
```

### pipx
```bash
pipx run --spec git+https://github.com/DevP10TR/CMDAI-CODE.git cmdai code
```

### Git Clone
```powershell
git clone https://github.com/DevP10TR/CMDAI-CODE.git
cd CMDAI-CODE
.\install.bat
```

### Quick Start
```powershell
cd path\to\your-project
cmdai code
```

---

## Why CMDAI CODE

Most terminal agents force you into one cloud vendor, freeze on heavy streams, or hide what your background servers are actually doing. **CMDAI CODE** is built to stay fast, transparent, and under your control:

- **Your models, your rules** — Load quantized `.gguf` weights locally via `llama.cpp` (Vulkan / CPU) or pair with [LocalLLMAPI](https://github.com/DevP10TR/LocalLLMAPI), or switch mid-session to OpenRouter, OpenCode Zen, Anthropic, OpenAI, Gemini, Ollama, vLLM, or any custom OpenAI-compatible API.
- **No blind waits** — Send long builds and dev servers to the background with `Ctrl+B`, watch them in the quiet `&bg <N>` indicator next to your context counter, and expand any command card to tail live output — even when it writes to a redirected log file (`> dev.log 2>&1`).
- **Built for real multitasking** — Spawn parallel, subprocess-isolated subagents (reviewers, testers, refactors), keep working while they run, and switch between `auto`, `plan`, and `code` modes with a single `Shift+Tab`.
- **Smooth TUI that survives long sessions** — Frame-paced rendering, automatic Windows console input recovery, and an idle **Sleeping Mode** (`/sleep`) that pauses UI redraws when you step away while your agents and background jobs keep working.

---

## Core Features

| Feature | What you get |
| :--- | :--- |
| **Local GGUF + Hugging Face (`/hf`)** | Auto-discovers `.gguf` files in `models/`, checks RAM fit, downloads weights with live progress, and lets you tune Flash Attention and KV cache quantization (`auto`, `f16`, `q8_0`, `q4_0`). |
| **Modes & Orchestrator (`Shift+Tab`)** | Move cleanly between `plan`, `code`, and `auto` modes, or configure planner/coder Orchestrator presets in `/models`. |
| **Subagent Teams & Background Jobs (`Ctrl+B` / `Alt+B`)** | Delegate independent work to isolated subagents or run dev servers in the background with live log tailing, ANSI cleanup, head+tail truncation, and explicit exit codes. |
| **Browser Agent (`/browser`)** | Inspect running web apps with a built-in headless browser agent and live viewer. |
| **Offline Voice Dictation (`F2` / `/voicemodel`)** | Dictate prompts directly in the terminal using local Whisper (`faster-whisper`) with live audio feedback, or connect Groq / OpenAI / OVH. |
| **Safe Edits (`/diff`, `/checkpoints`, `/verify`)** | Review syntax-highlighted diffs before accepting, roll back to workspace checkpoints anytime, and run quick syntax/test checks. |
| **Context, Memory & MCP (`/ctx`, `/memory`, `/rules`, `/system`, `/mcp`)** | Pin files, choose or write your own system prompt, persist project notes in `.cmdaicode/memory.md`, load `AGENTS.md` instructions, and connect external tools over Model Context Protocol. |
| **Sessions & Sleeping Mode (`/sessions`, `/sleep`)** | Persistent, searchable conversations with automatic AI titles, plus configurable idle sleep (`/settings` → `System` → `Idle & Power`) that wakes right back into your live chat. |

---

## CLI

```text
cmdai code [dir]          Launch CMDAI CODE in the current or specified workspace
cmdai code --editor [file]       Open the built-in terminal file editor
cmdai code --mcp [command]       Manage MCP servers (list, add, remove, test)
cmdai code --update              Check for and install the latest updates from GitHub
cmdai code --addlocal            Interactive wizard to download or configure local .gguf models
cmdai --install-launcher  Register the global Windows terminal launcher
```

### Components: CLI and Web UI are separate

CMDAI CODE ships as two independently installable, independently updatable
components, each on its own channel branch:

| Component | `stable` | `demo` |
| :--- | :--- | :--- |
| `cli` (Python terminal app) | `main` | `demo` |
| `web` (Rust `cmdai-web` host) | `web` | `web` |

The web UI has no channel split: it lives on its own dedicated `web` branch
holding only the web code, so it is updated separately from the CLI code. A plain update also refreshes
the web UI when it is installed, and never installs it for you.

Installation happens **only when a component is missing** - an existing build is
never rebuilt or re-downloaded. Updates fast-forward the component's own branch
to its newest revision and skip the work when nothing moved.

```text
cmdai code --update                            # the CLI, and the web UI if it is installed
cmdai code --update --component cli            # terminal app only
cmdai code --update --component web            # Rust web UI only
cmdai code --update --component all --channel demo   # both, on the demo channel
```

The same selection is available in the TUI: `/update`, `/update demo`,
`/update main`, and in **Settings → System**, in the groups *Updates* (CLI
channel) and *Web UI* (Web UI Channel / Web UI Status / Install / Update Web UI).

Installer scripts accept the same options:

```powershell
# Windows
.\install.ps1 -Component all -Channel demo
```

```bash
# Linux / macOS
curl -fsSL https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/main/install.sh | bash -s -- --component web --channel demo
```

---

## Slash Commands

| Command | Description |
| :--- | :--- |
| `/models` | Switch local GGUF model, cloud provider, or Orchestrator preset |
| `/hf` | Search and download `.gguf` models from Hugging Face |
| `/mode` | Switch agent mode (`auto`, `plan`, `code`) |
| `/sessions` | Browse, filter, rename, and resume saved sessions |
| `/bg` | Manage background commands, subagents, and live logs |
| `/diff` | Review proposed file changes with accept/reject |
| `/checkpoints` | Browse and restore workspace checkpoints |
| `/verify` | Run syntax and project verification checks |
| `/ctx` | Inspect context usage and pinned files |
| `/browser` | Run or open the built-in browser agent viewer |
| `/voicemodel` | Configure offline Whisper or API voice dictation |
| `/sleep` | Enter Sleeping Mode while agents and background tasks continue |
| `/settings` | Appearance, permissions, keybinds, and Idle & Power |
| `/help` | Full command and shortcut reference |

---

## Keybindings

| Key | Action |
| :--- | :--- |
| `Enter` / `Shift+Enter` | Submit prompt / insert new line |
| `Shift+Tab` | Cycle mode (`auto` / `plan` / `code`) |
| `Ctrl+B` | Send running command or subagent to background |
| `Alt+B` | Open background tasks manager |
| `Esc` (×2) | Cancel active generation |
| `F2` | Toggle voice dictation |
| `F3` / `F4` | Open sessions / models |
| `F8` / `F10` | Open usage stats / settings |

---

## Project Structure

```text
CMDAI-CODE/
├── cmdai.py                  # Main CLI entry point
├── cmdai code.bat            # Windows batch launcher
├── install.ps1               # Automated PowerShell installer
├── install.bat               # Local installation batch wrapper
├── package.json              # NPM package definition (supports npx github:...)
├── bin/                      # Launcher wrappers (Node.js & Windows)
├── assets/                   # Banners and visual assets
├── src/cmdai/
│   ├── agent/                # Agent loop, tools, subagents, background tasks & rendering
│   ├── browser/              # Headless browser engine & agent viewer
│   ├── core/                 # Sessions, settings, providers, checkpoints & updater
│   ├── editor/               # In-app file editor and diff engine
│   ├── mcp/                  # Model Context Protocol (MCP) client
│   └── tui/                  # Textual UI, modals, widgets, input health & UIUpdateBus
└── models/                   # Optional local .gguf model weights
```

---

## License

Provided under a custom personal and non-commercial license. See [LICENSE](LICENSE) for full terms and restrictions.

Copyright (c) 2026 DevP10TR. All Rights Reserved.
