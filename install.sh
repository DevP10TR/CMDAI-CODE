#!/usr/bin/env bash
# CMDAI CODE Server installer for Linux and macOS
set -euo pipefail

BRANCH="${CMDAI_SERVER_BRANCH:-cmdai-code-server}"
INSTALL_DIR="${CMDAI_SERVER_INSTALL_DIR:-$HOME/.cmdai-code-server}"
REPO_URL="https://github.com/DevP10TR/CMDAI-CODE.git"
BIN_DIR="${CMDAI_BIN_DIR:-$HOME/.local/bin}"

OS="$(uname -s)"
ARCH="$(uname -m)"
echo "==> Installing CMDAI CODE Server ($OS / $ARCH)"

# 1. Verify Python 3.10+
PYTHON_BIN=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
      PYTHON_BIN="$cand"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo "Error: Python 3.10+ is required." >&2
  exit 1
fi

# 2. Locate local repo or clone branch cmdai-code-server
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/pyproject.toml" ]; then
  REPO_DIR="$SCRIPT_DIR"
  echo "==> Using local directory: $REPO_DIR"
else
  if ! command -v git >/dev/null 2>&1; then
    echo "Error: git is required to clone $BRANCH." >&2
    exit 1
  fi
  REPO_DIR="$INSTALL_DIR"
  if [ -d "$REPO_DIR/.git" ]; then
    echo "==> Updating repository ($BRANCH)..."
    git -C "$REPO_DIR" fetch origin "$BRANCH" --quiet
    git -C "$REPO_DIR" checkout "$BRANCH" --quiet
    git -C "$REPO_DIR" pull --ff-only origin "$BRANCH" --quiet
  else
    echo "==> Downloading CMDAI CODE Server ($BRANCH)..."
    git clone --branch "$BRANCH" --single-branch --quiet "$REPO_URL" "$REPO_DIR"
  fi
fi

# 3. Create .venv and install lightweight server dependencies
VENV_DIR="$REPO_DIR/.venv"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  echo "==> Creating virtual environment..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

echo "==> Installing server packages..."
"$VENV_DIR/bin/python" -m pip install --quiet --disable-pip-version-check -e "$REPO_DIR"

# 4. Expose command in ~/.local/bin so `cmdai-code-server` works directly
mkdir -p "$BIN_DIR"
ln -sf "$VENV_DIR/bin/cmdai-code-server" "$BIN_DIR/cmdai-code-server"

echo ""
echo "  CMDAI CODE Server is installed in $REPO_DIR"
case ":$PATH:" in
  *":$BIN_DIR:"*)
    echo "  Run: cmdai-code-server start" ;;
  *)
    echo "  Add to PATH if not already present: export PATH=\"$BIN_DIR:\$PATH\""
    echo "  Run: cmdai-code-server start" ;;
esac
echo "  Run a task:   cmdai-code-server run \"your prompt\""
echo "  Update later: cmdai-code-server update"
echo ""
