<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
  <img src="assets/logo-light.svg" alt="CMDAI CODE logo" width="140">
</picture>

<h1>CMDAI CODE</h1>

<p><strong>An autonomous coding agent for your terminal and your browser.</strong><br>
Run it fully offline with local GGUF models, or plug in the cloud provider you already use.</p>

<p>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.10%2B-3b82f6?style=flat-square" alt="Python 3.10+"></a>
  <a href="https://github.com/ggml-org/llama.cpp"><img src="https://img.shields.io/badge/Local-GGUF%20%2F%20llama.cpp-3b82f6?style=flat-square" alt="llama.cpp"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Source--Available%2C%20no%20resale-52525b?style=flat-square" alt="License"></a>
</p>

<p>
  <a href="#install">Install</a> ·
  <a href="#features">Features</a> ·
  <a href="#web-ui">Web UI</a> ·
  <a href="#commands">Commands</a> ·
  <a href="#shortcuts">Shortcuts</a> ·
  <a href="#updating">Updating</a>
</p>

</div>

![CMDAI CODE fixing a bug in the terminal](assets/screenshots/cli.png)

## Install

Download the installer, read it, then run it.

**Windows (PowerShell)**, no Git or Node.js needed:

```powershell
irm https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/main/install.ps1 -OutFile install.ps1
notepad install.ps1
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

**Linux / macOS** (needs Git and Python 3.10+):

```bash
curl -fsSL https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/main/install.sh -o install.sh
less install.sh
bash install.sh
```

The installer checks every Python package against a fixed SHA-256 checksum. On Windows it asks before it changes your PATH, and it does not start the program.

Or in one line, without reading it first:

```powershell
irm https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/main/install.ps1 | iex
```

```bash
curl -fsSL https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/main/install.sh | bash
```

Then open your project and start it:

```text
cd path/to/your-project
cmdai code
```

### Other ways to install

```bash
# try it without installing
npx github:DevP10TR/CMDAI-CODE

# npm
npm install -g github:DevP10TR/CMDAI-CODE

# pip
pip install git+https://github.com/DevP10TR/CMDAI-CODE.git

# pipx
pipx run --spec git+https://github.com/DevP10TR/CMDAI-CODE.git cmdai code
```

```powershell
# Git (Windows)
git clone https://github.com/DevP10TR/CMDAI-CODE.git
cd CMDAI-CODE
.\install.bat
```

## Why CMDAI CODE

- **Your models, your rules.** Load `.gguf` weights through `llama.cpp` (Vulkan / CPU), or switch mid-session to OpenRouter, OpenCode Zen, Anthropic, OpenAI, Gemini, Ollama, vLLM, [LocalLLMAPI](https://github.com/DevP10TR/LocalLLMAPI) or any OpenAI-compatible API.
- **You see what it is doing.** Every step is listed in the chat. Long builds and dev servers go to the background with `Ctrl+B`, and their output stays one key away.
- **Made for more than one task.** Run subagents in parallel, ask questions in a side chat and keep working in the main one.
- **Careful with tokens.** Very long tool results go to a file, and old ones are not sent to the model over and over.

## Features

| Feature | What you get |
| :--- | :--- |
| **Local models** | Finds `.gguf` files in `models/`, checks whether they fit in RAM and downloads new ones from Hugging Face with `/hf`. |
| **Modes** | `plan`, `code` and `auto`, switched with `Shift+Tab`. The Orchestrator can use one model to plan and another to write code. |
| **Subagents and background jobs** | Hand independent work to isolated subagents and follow running commands live in `/bg`. |
| **Foldable steps** | Finished tool steps fold into one line. `Ctrl+O` opens or folds all of them. |
| **Safe edits** | Review changes in `/diff`, go back with `/checkpoints`, and run checks with `/verify`. |
| **Side chat** | Ask about the code next to the main conversation, without interrupting it. |
| **Voice** | Dictate with `F2` using local Whisper, or Groq, OpenAI and OVH. Recording stops after 3 seconds of silence. |
| **Context and memory** | Pin files, keep project notes, and write your own rules for the agent in `AGENTS.md` with `/rules`. |
| **MCP and browser** | Connect external tools over Model Context Protocol, and let the agent inspect a running web app with `/browser`. |
| **Sessions** | Searchable history with automatic titles. `/sleep` pauses the screen while the agents keep working. |

## Web UI

The same agent in your browser: projects, side chat, voice, worktrees and a layout made for phones. It is optional: the installer adds it if you have [Rust](https://rustup.rs), and you can install it later at any time.

![The CMDAI CODE web UI](assets/screenshots/web.png)

```text
cmdai code --web install     install or update the web UI
cmdai code --web             start it at http://127.0.0.1:8787
```

The code lives on the [`web`](https://github.com/DevP10TR/CMDAI-CODE/tree/web) branch.

## Commands

**In your terminal**

```text
cmdai code [dir]             open a project
cmdai code --web             start the web UI
cmdai code --update          update CMDAI CODE
cmdai code --editor [file]   open the terminal file editor
cmdai code --mcp <command>   manage MCP servers
cmdai code --addlocal        add a local .gguf model
cmdai code --doctor          check the system, GPU, voice and API setup
cmdai code --help            list everything
```

**In the chat**

| Command | What it does |
| :--- | :--- |
| `/models` | Switch the model, provider or Orchestrator preset |
| `/sessions` | Browse, rename and resume conversations |
| `/diff` | Review file changes |
| `/checkpoints` | Restore an earlier state of the project |
| `/bg` | Background commands and subagents |
| `/side` | Open the side chat |
| `/ctx` | Context usage and pinned files |
| `/summarize` | Shorten a long conversation |
| `/settings` | Appearance, permissions, shortcuts and more |
| `/help` | Full list of commands and shortcuts |

### More commands

| Command | What it does |
| :--- | :--- |
| `/hf` | Find and download `.gguf` models from Hugging Face |
| `/mode` | Switch between `auto`, `plan` and `code` |
| `/memory`, `/rules` | Project notes and `AGENTS.md` instructions |
| `/worktree` | Work in a separate Git worktree |
| `/verify` | Run syntax and project checks |
| `/browser` | Browser agent and its live view |
| `/map` | Map of the project and its dependencies |
| `/mcp` | MCP servers |
| `/voicemodel` | Voice dictation settings |
| `/usage` | Token usage |
| `/sleep` | Sleeping mode |

## Shortcuts

| Key | Action |
| :--- | :--- |
| `Enter` / `Shift+Enter` | Send / new line |
| `Shift+Tab` | Change mode |
| `Ctrl+O` | Fold or open the agent's steps |
| `Ctrl+B` | Send the running command to the background |
| `Alt+B` | Background tasks |
| `Ctrl+\` | Side chat |
| `F2` | Voice dictation |
| `F3` / `F4` | Sessions / models |
| `F8` / `F10` | Usage / settings |
| `Esc` twice | Stop the agent |

You can change the shortcuts in `/settings`.

## Updating

```text
cmdai code --update
```

It shows the new version and the list of changes, then asks. Nothing is installed without your yes (`--yes` skips the question). It covers the CLI, and the web UI too if you have it installed.

### Channels and single components

| Component | `stable` | `demo` |
| :--- | :--- | :--- |
| `cli` | `main` branch | `demo` branch |
| `web` | `web` branch | `web` branch |

```text
cmdai code --update --component cli                    only the CLI
cmdai code --update --component web                    only the web UI
cmdai code --update --component cli --channel demo     the CLI from the demo channel
```

The installers take the same options:

```powershell
.\install.ps1 -Component all -Channel demo
```

```bash
bash install.sh --component all --channel demo
```

## Project structure

```text
CMDAI-CODE/
├── cmdai.py               main entry point
├── install.ps1, .sh       installers
├── bin/                   npm / npx launcher
├── assets/                logo and screenshots
├── tests/
└── src/cmdai/
    ├── agent/             agent loop, tools, subagents and background tasks
    ├── core/              sessions, settings, providers, checkpoints and updates
    ├── tui/               terminal interface
    ├── desktop_bridge/    backend of the web UI
    ├── browser/           browser agent
    ├── editor/            terminal file editor
    └── mcp/               Model Context Protocol client
```

## Security

- **Web UI and `--serve`** answer only requests that carry a secret token. `cmdai code --web` opens the browser with it; the plain address answers `401`. For `--serve`, pass the printed token with `--token` or `CMDAI_SERVER_TOKEN`.
- **API keys** are kept in the password store of your system (for example Windows Credential Manager). Without one they stay in a file only you can read, and the app warns you. `cmdai code --doctor` shows where they are.
- **`/tunnel`** gives remote access to your files and commands to anyone who has the link and the PIN. Do not share them.
- **GitHub Copilot sign-in** appears only when you set your own OAuth app in `CMDAI_GITHUB_COPILOT_CLIENT_ID`.

## License

CMDAI CODE is **source-available, not open source**: the code is public, but reselling it is not allowed.

| | |
| :--- | :--- |
| Use it for free, privately and at work | ✅ |
| Read the code and change your own copy | ✅ |
| Fork it to send a change here as a Pull Request | ✅ |
| Publish your own version somewhere else | ❌ |
| Sell it, charge for access or put it in your product | ❌ |

What you make with CMDAI CODE is yours. The full terms are in [LICENSE](LICENSE), and [CONTRIBUTING.md](CONTRIBUTING.md) explains how to send a change.

Copyright (c) 2026 DevP10TR.

## CMDAI Code as a library

The agent runs inside your Python program. No server or port is needed.

```python
from cmdai_code import CMDAICode

with CMDAICode.create() as code:
    session = code.sessions.create(directory=".")
    print(code.sessions.prompt(session.id, "What does this project do?").response)
```

By default the agent only reads. `mode="auto"` lets it write files and run commands; `on_approval(tool, target)` lets your program decide about each change. `code.sessions.stream()` gives text and tool events while the agent works.

For a ready terminal look (tools and spacing, no input): `from cmdai_code import display`, then `display.show(code.sessions.stream(session.id, text))`. Give `tool_line=my_function(name, target, ok, error)` to change how tools look.

Full documentation: [src/cmdai_code/readme_sdk.md](src/cmdai_code/readme_sdk.md).
