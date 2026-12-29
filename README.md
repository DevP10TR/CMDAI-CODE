<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
  <img src="assets/logo-light.svg" alt="CMDAI CODE Server logo" width="140">
</picture>

<h1>CMDAI CODE Server</h1>

<p><strong>Standalone headless coding agent server for your PC, scripts, and CI/CD.</strong><br>
No TUI, no Web UI, no Docker required — just a lightweight HTTP/SSE server and CLI runner.</p>

<p>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.10%2B-3b82f6?style=flat-square" alt="Python 3.10+"></a>
  <a href="https://fastapi.tiangolo.com/"><img src="https://img.shields.io/badge/API-FastAPI%20%2F%20SSE-3b82f6?style=flat-square" alt="FastAPI / SSE"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Source--Available%2C%20no%20resale-52525b?style=flat-square" alt="License"></a>
</p>

<p>
  <a href="#install">Install</a> ·
  <a href="#commands">Commands</a> ·
  <a href="#api">HTTP &amp; SSE API</a> ·
  <a href="#updating">Updating</a> ·
  <a href="#security">Security</a>
</p>

</div>

## Install

**Windows (PowerShell)**:

```powershell
irm https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/cmdai-code-server/install.ps1 | iex
```

**Linux / macOS**:

```bash
curl -fsSL https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/cmdai-code-server/install.sh | bash
```

**From a local clone**:

```powershell
.\install.bat
```

The installer creates a local `.venv`, installs only the lightweight server dependencies (`fastapi`, `uvicorn`, `pydantic`, `requests`, `psutil`), and adds `cmdai-code-server` to your `PATH`.

## Commands

```text
cmdai-code-server start [--host 127.0.0.1] [--port 8790] [--token ...]
cmdai-code-server status
cmdai-code-server stop
cmdai-code-server run "prompt" [--json] [-q] [--workdir DIR] [--max-steps N] [--file FILE]
cmdai-code-server update [--check] [--yes]
```

You can also run it directly from the repository without installing:

```powershell
python server.py start
python server.py run "write unit tests for auth.py"
```

### Script & CI usage (`run`)

```bash
# Human-readable progress
cmdai-code-server run "fix linter errors in src/"

# JSONL event stream for scripts and CI
cmdai-code-server run "fix tests" --json --max-steps 10

# Pipe stdin + quiet output (-q)
git diff | cmdai-code-server run -q "write a commit message"
```

## API

All `/api/v1/*` endpoints require `Authorization: Bearer <token>`. Server state and token are stored in `~/.cmdai-server/state.json` (separate from `~/.cmdai`).

| Endpoint | Method | Description |
| :--- | :--- | :--- |
| `/health` | `GET` | Server health, version, and active session count (no auth) |
| `/api/v1/run` | `POST` | Run a single task (`stream: true` for SSE, `false` for JSON) |
| `/api/v1/sessions` | `GET` / `POST` | List sessions or create a new session |
| `/api/v1/sessions/{id}/messages` | `POST` | Send a prompt to an existing session |
| `/api/v1/sessions/{id}/events` | `GET` | Live SSE event stream (`tool_start`, `tool_end`, `result`) |
| `/api/v1/sessions/{id}/stop` | `POST` | Stop a running session |

Example with `curl`:

```bash
curl -X POST http://127.0.0.1:8790/api/v1/run \
  -H "Authorization: Bearer $CMDAI_SERVER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"prompt": "explain src/app.py", "workdir": "."}'
```

## Updating

```text
cmdai-code-server update           # check for updates, show commits, confirm & install
cmdai-code-server update --check   # check only
cmdai-code-server update --yes     # update without confirmation
```

## Security

- Default bind host is `127.0.0.1:8790` (separate from `--web` on `8787`).
- Every `/api/v1/*` request requires a generated Bearer token (`cmdai_srv_...`), verified in constant time.
- State files are isolated in `~/.cmdai-server/` (`CMDAI_SERVER_HOME` to override).

## License

CMDAI CODE Server is **source-available, not open source** — see [LICENSE](LICENSE).

Copyright (c) 2026 DevP10TR.
