<div align="center">
  <img src="https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/main/assets/banner.png" alt="CMDAI CODE" width="100%" />

  <p align="center">
    <a href="#"><img src="https://img.shields.io/badge/Rust-1.75%2B-orange.svg?style=flat-square&logo=rust" alt="Rust"></a>
    <a href="#"><img src="https://img.shields.io/badge/Web%20UI-branch%20web-blue.svg?style=flat-square" alt="Web UI"></a>
    <a href="https://github.com/DevP10TR/CMDAI-CODE/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-Personal%20%2F%20Non--Commercial-blue.svg?style=flat-square" alt="License"></a>
  </p>

  <p><strong>The web UI of CMDAI CODE — a lightweight Rust host that serves the browser interface.</strong><br />
  This branch holds the web part only. The terminal app lives on <code>main</code> and <code>demo</code>.</p>

  <p>
    <a href="#what-is-this-branch">What is this branch</a> ·
    <a href="#install">Install</a> ·
    <a href="#build">Build</a> ·
    <a href="#how-it-runs">How it runs</a> ·
    <a href="#project-structure">Structure</a>
  </p>
</div>

---

## What is this branch

`web` contains **only** the CMDAI CODE web UI — the Rust `cmdai-web` host and the
browser assets it serves. There is no Python application here, no CLI, no TUI.

| Branch | Contents |
| :--- | :--- |
| `main` | CMDAI CODE CLI (terminal app) — stable |
| `demo` | CMDAI CODE CLI (terminal app) — beta |
| **`web`** | **Web UI only** (this branch) |

The CLI and the web UI are installed and updated independently, so refreshing
one never moves the other.

---

## Install

You do not install this branch by hand — CMDAI CODE fetches it for you.

### From the CLI

```text
cmdai update --component web            # update the web UI to the newest revision
cmdai code web                          # start the web UI (installs it if missing)
```

### From inside the app

- `/update` — updates every component; the web UI is skipped when already current
- **Settings → System → Web UI** — shows the branch (`web`), the install status,
  and an **Install / Update Web UI** action

### With the installer script

```powershell
.\install.ps1 -Component web
```

```bash
curl -fsSL https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/main/install.sh | bash -s -- --component web
```

The web UI is installed **only when the binary is missing** — an existing build
is never rebuilt or re-downloaded.

---

## Build

Building from source needs a Rust toolchain:

```bash
cargo build --release --manifest-path web/Cargo.toml
```

The binary lands in `web/target/release/cmdai-web` (or `cmdai-web.exe` on Windows).

---

## How it runs

When CMDAI CODE starts the web UI it launches two processes:

```text
cmdai-web  (Rust, 127.0.0.1:8787)  ->  serves the UI and reverse-proxies /api
    |
    v
desktop_bridge (Python, FastAPI)   ->  the real backend, owned by the CLI
```

`cmdai-web` is a thin host: it serves `web/ui/` and forwards API calls to the
Python backend. All agent logic, providers and sessions stay in the CLI — this
branch only carries what the browser needs.

---

## Project Structure

```text
CMDAI-CODE/  (branch: web)
└── web/
    ├── Cargo.toml            # Rust manifest (cmdai-web)
    ├── Cargo.lock
    ├── src/
    │   └── main.rs           # Web host, static serving & /api reverse proxy
    └── ui/
        ├── index.html        # Browser entry point
        ├── app.js            # Main UI logic
        ├── editor.js         # In-browser code editor
        ├── map.js            # Mind-map view
        └── styles.css        # Stylesheet
```

---

## License

Provided under a custom personal and non-commercial license. See [LICENSE](https://github.com/DevP10TR/CMDAI-CODE/blob/main/LICENSE) for full terms and restrictions.

Copyright (c) 2026 DevP10TR. All Rights Reserved.