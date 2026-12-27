#!/usr/bin/env bash
# CMDAI CODE installer for Linux and macOS
# Usage: download it, read it, then run: bash install.sh
set -euo pipefail

REPO_URL="${CMDAI_REPO_URL:-https://github.com/DevP10TR/CMDAI-CODE.git}"
INSTALL_DIR="${CMDAI_INSTALL_DIR:-$HOME/.cmdai-code}"
VENV_DIR="$INSTALL_DIR/venv"
# The program itself: this folder when run from a checkout, else a clone.
if [ -f "./pyproject.toml" ] && grep -q "cmdai" "./pyproject.toml" 2>/dev/null; then
  APP_DIR="$PWD"
else
  APP_DIR="$INSTALL_DIR/app"
fi
BIN_DIR="${CMDAI_BIN_DIR:-$HOME/.local/bin}"

# Which part to install: cli (terminal app), web (Rust web UI) or all.
# Anything already installed is skipped - this never reinstalls.
COMPONENT="all"
# Release channel: main (stable) or demo (beta).
CHANNEL="main"

while [ $# -gt 0 ]; do
  case "$1" in
    --component|-c) COMPONENT="${2:-all}"; shift 2 ;;
    --component=*) COMPONENT="${1#*=}"; shift ;;
    --channel|-b)   CHANNEL="${2:-main}"; shift 2 ;;
    --channel=*)    CHANNEL="${1#*=}"; shift ;;
    --help|-h)
      echo "Usage: install.sh [--component cli|web|all] [--channel main|demo]"
      exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

case "$COMPONENT" in cli|web|all) ;; *) echo "Invalid --component: $COMPONENT" >&2; exit 2 ;; esac
case "$CHANNEL" in main|demo) ;; *) echo "Invalid --channel: $CHANNEL" >&2; exit 2 ;; esac

BRANCH_CLI="$CHANNEL"
# The web UI lives on one dedicated branch holding only the web code.
BRANCH_WEB="web"

web_built() {
  [ -f "$APP_DIR/web/target/release/cmdai-web" ]
}

install_web_component() {
  if web_built; then
    echo "==> Web UI already installed - skipping."
    return 0
  fi
  if ! command -v cargo >/dev/null 2>&1; then
    echo "==> Rust/cargo not found - skipping Web UI build." >&2
    echo "    Install Rust, or run 'cmdai code --web' for the exact command." >&2
    return 1
  fi
  echo "==> Building Web UI ($BRANCH_WEB)..."
  # The web branch holds only the web code: pull it into web/, leaving the
  # rest of the working tree (the CLI) untouched.
  if [ ! -f "$APP_DIR/web/Cargo.toml" ] && [ -d "$APP_DIR/.git" ]; then
    git -C "$APP_DIR" fetch origin "$BRANCH_WEB:refs/remotes/origin/$BRANCH_WEB" --quiet || return 1
    git -C "$APP_DIR" restore --source "origin/$BRANCH_WEB" --worktree -- web || return 1
  fi
  cargo build --release --locked --manifest-path "$APP_DIR/web/Cargo.toml"
}

OS="$(uname -s)"
ARCH="$(uname -m)"

echo "==> Installing CMDAI CODE ($OS / $ARCH)"

# 1. Locate Python 3.10+
PYTHON_BIN=""
for cand in python3.12 python3.11 python3.10 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      PYTHON_BIN="$cand"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo "Error: Python 3.10+ is required." >&2
  if [ "$OS" = "Darwin" ]; then
    echo "Install with Homebrew: brew install python@3.12" >&2
  else
    echo "Install via your package manager (e.g. sudo apt install python3 python3-venv)." >&2
  fi
  exit 1
fi

echo "==> Using $PYTHON_BIN ($($PYTHON_BIN --version))"

# 2. Create virtual environment
mkdir -p "$INSTALL_DIR" "$BIN_DIR"
if [ ! -d "$VENV_DIR" ]; then
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

# 3. CLI component (skipped when only the web UI was requested)
if [ "$COMPONENT" = "cli" ] || [ "$COMPONENT" = "all" ]; then
  if [ "$APP_DIR" = "$PWD" ]; then
    echo "==> Installing CLI from local directory..."
  elif [ -d "$APP_DIR/.git" ]; then
    echo "==> Already downloaded to $APP_DIR (update it with: cmdai code --update)"
  else
    command -v git >/dev/null 2>&1 || { echo "Error: git is required." >&2; exit 1; }
    echo "==> Downloading CLI from $REPO_URL ($BRANCH_CLI)..."
    git clone --quiet --branch "$BRANCH_CLI" "$REPO_URL" "$APP_DIR"
  fi
  # Exact versions, each file checked against its SHA-256.
  "$VENV_DIR/bin/python" -m pip install --quiet --require-hashes -r "$APP_DIR/requirements.lock"
  "$VENV_DIR/bin/python" -m pip install --quiet --no-deps -e "$APP_DIR"
  # Voice dictation is optional: some systems have no build of it.
  "$VENV_DIR/bin/python" -m pip install --quiet --require-hashes -r "$APP_DIR/requirements-voice.lock" 2>/dev/null \
    || echo "==> Voice dictation is not available on this system. Everything else works."
else
  echo "==> CLI not requested - skipping."
fi

# 3b. Web UI component (only when missing)
if [ "$COMPONENT" = "web" ] || [ "$COMPONENT" = "all" ]; then
  install_web_component || true
fi

# 4. Link global `cmdai` launcher (only when the CLI was installed)
if [ -x "$VENV_DIR/bin/cmdai" ]; then
  ln -sf "$VENV_DIR/bin/cmdai" "$BIN_DIR/cmdai"
  chmod +x "$BIN_DIR/cmdai"
else
  echo "==> No CLI launcher to link (CLI not installed)."
fi

echo ""
echo "CMDAI CODE installed to $BIN_DIR/cmdai"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    echo "Add $BIN_DIR to your PATH:"
    echo "  export PATH=\"$BIN_DIR:\$PATH\""
    ;;
esac
echo "Run: cmdai code"
