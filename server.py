"""Direct launcher for `cmdai-server` without requiring pip install or Docker."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from cmdai.server_app.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
