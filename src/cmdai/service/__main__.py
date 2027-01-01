"""The background server process, started by `cmdai code --sdk`."""

import os
import sys


def main() -> int:
    # Started by its path: a project must not be able to put its own `cmdai` package in the way.
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    from cmdai.service.server import serve

    isolation = True if "--sandbox" in sys.argv else False if "--no-sandbox" in sys.argv else None
    # The token is for the person who starts the server by hand; a log is no place for it.
    return serve(sys.argv[1], isolation=isolation, background=True,
                 say=lambda text: None if "Token" in text else print(text, flush=True))


if __name__ == "__main__":
    sys.exit(main())
