#!/usr/bin/env bash
# CMDAI CODE installer for Linux and macOS
# Usage: curl -fsSL https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/main/install.sh | bash
set -euo pipefail

REPO_URL="${CMDAI_REPO_URL:-https://github.com/DevP10TR/CMDAI-CODE.git}"
INSTALL_DIR="${CMDAI_INSTALL_DIR:-$HOME/.cmdai-code}"
VENV_DIR="$INSTALL_DIR/venv"
BIN_DIR="${CMDAI_BIN_DIR:-$HOME/.local/bin}"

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

"$VENV_DIR/bin/python" -m pip install --upgrade pip >/dev/null

# 3. Install from local checkout if pyproject.toml is present, else from GitHub
if [ -f "./pyproject.toml" ] && grep -q "cmdai" "./pyproject.toml" 2>/dev/null; then
  echo "==> Installing from local directory..."
  "$VENV_DIR/bin/pip" install -e .
else
  echo "==> Installing from $REPO_URL ..."
  "$VENV_DIR/bin/pip" install "git+${REPO_URL}"
fi

# 4. Link global `cmdai` launcher
ln -sf "$VENV_DIR/bin/cmdai" "$BIN_DIR/cmdai"
chmod +x "$BIN_DIR/cmdai"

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
