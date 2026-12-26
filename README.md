<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
  <img src="assets/logo-light.svg" alt="CMDAI CODE logo" width="140">
</picture>

<h1>CMDAI CODE Web</h1>

<p><strong>The browser interface of CMDAI CODE.</strong><br>
The same agent as in the terminal, with projects, side chat, voice and a phone layout.</p>

<p>
  <a href="https://rustup.rs"><img src="https://img.shields.io/badge/Host-Rust-3b82f6?style=flat-square" alt="Rust"></a>
  <img src="https://img.shields.io/badge/Branch-web-3b82f6?style=flat-square" alt="Branch web">
  <a href="https://github.com/DevP10TR/CMDAI-CODE/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-Personal%20%2F%20Non--Commercial-52525b?style=flat-square" alt="License"></a>
</p>

<p>
  <a href="#install">Install</a> ·
  <a href="#features">Features</a> ·
  <a href="#build-from-source">Build</a> ·
  <a href="#how-it-works">How it works</a>
</p>

</div>

![A conversation in the CMDAI CODE web UI](assets/screenshots/web.png)

> [!NOTE]
> This branch holds only the web UI. The agent and the terminal app are on [`main`](https://github.com/DevP10TR/CMDAI-CODE/tree/main).

## Install

You need CMDAI CODE and [Rust](https://rustup.rs). There is no need to clone this branch, the CLI downloads and builds it:

```text
cmdai code --web install     install the web UI
cmdai code --web             start it at http://127.0.0.1:8787
```

The first build takes a few minutes. Later `cmdai code --update` refreshes the CLI and the web UI together.

If Rust was already there when you installed CMDAI CODE, the installer has added the web UI too.

## Features

- **Projects.** Conversations are grouped by folder, and you can add or hide projects.
- **Side chat.** A second conversation next to the main one, with its own thinking level, voice and images.
- **Changes under control.** See which files the agent changed, review the diff, then accept or revert it.
- **Worktrees.** Let the agent work on a separate branch of your project.
- **Voice.** Speak where you type. Recording stops after 3 seconds of silence.
- **Context at a glance.** A ring next to the input shows how full the context is, and a long conversation can be summarized.
- **Models.** Local GGUF models and cloud providers, shared with the CLI.
- **Phone layout.** Slide-out menu and panels made for touch.
- **Light and dark theme.**

<p align="center">
  <img src="assets/screenshots/home.png" alt="The start screen" width="77%">
  <img src="assets/screenshots/phone.png" alt="The web UI on a phone" width="20.85%">
</p>

## Build from source

```bash
cargo build --release --manifest-path web/Cargo.toml
```

The program is written to `web/target/release/cmdai-web` (`cmdai-web.exe` on Windows).

## How it works

```text
browser  ->  cmdai-web (Rust, 127.0.0.1:8787)  ->  desktop_bridge (Python, part of the CLI)
```

`cmdai-web` is a small host. It serves the files from `web/ui/` and passes `/api` calls to the Python backend. The agent, providers and sessions all stay in the CLI.

```text
web/
├── Cargo.toml
├── src/main.rs        web host and /api proxy
└── ui/
    ├── index.html
    ├── app.js         interface
    ├── editor.js      code editor
    ├── map.js         project map
    └── styles.css
```

## License

Personal and non-commercial use. See [LICENSE](https://github.com/DevP10TR/CMDAI-CODE/blob/main/LICENSE) for the full terms.

Copyright (c) 2026 DevP10TR. All Rights Reserved.
