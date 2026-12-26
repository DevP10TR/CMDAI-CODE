"""Keep oversized tool results out of the conversation.

Every tool result is re-sent to the model with each following request, so one
huge result is paid for again and again. A large result is written to a file
instead; the model gets a short preview and the path, and reads what it needs.
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Optional, Tuple

MAX_RESULT_CHARS = 30_000
PREVIEW_CHARS = 2_000
FAILED_OUTPUT_CHARS = 10_000
_RETENTION_SEC = 7 * 24 * 3600
_CLEANED_DIRS: set = set()


def head_tail(text: str, limit: int) -> str:
    """Return the start and the end of `text`, about `limit` characters in total."""
    if len(text) <= limit:
        return text
    half = max(1, limit // 2)
    return f"{text[:half]}\n... [{len(text) - 2 * half} characters omitted] ...\n{text[-half:]}"


def _cleanup_old_outputs(folder: str) -> None:
    if folder in _CLEANED_DIRS:
        return
    _CLEANED_DIRS.add(folder)
    cutoff = time.time() - _RETENTION_SEC
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if not (entry.name.startswith("tool_") and entry.name.endswith(".txt")):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False) and entry.stat().st_mtime < cutoff:
                        os.remove(entry.path)
                except OSError:
                    pass
    except OSError:
        pass


def save_tool_output(text: str, tool_name: str, workdir: str) -> Optional[str]:
    """Write the full result inside the project's data folder; None when impossible."""
    from .project_scope import is_unsafe_global_dir

    base = os.path.abspath(workdir or ".")
    if is_unsafe_global_dir(base) or not os.path.isdir(base):
        return None
    folder = os.path.join(base, ".cmdai_code_project", "tool-output")
    try:
        os.makedirs(folder, exist_ok=True)
        # Command output can hold private data: never let it reach a commit.
        ignore = os.path.join(folder, ".gitignore")
        if not os.path.exists(ignore):
            with open(ignore, "w", encoding="utf-8") as f:
                f.write("*\n")
        _cleanup_old_outputs(folder)
        safe = "".join(c for c in tool_name if c.isalnum() or c == "_")[:30] or "result"
        path = os.path.join(folder, f"tool_{safe}_{uuid.uuid4().hex[:8]}.txt")
        with open(path, "w", encoding="utf-8", errors="replace", newline="") as f:
            f.write(text)
        return path.replace("\\", "/")
    except OSError:
        return None


def cap_tool_text(text: str, tool_name: str, workdir: str) -> str:
    """Replace an oversized result with a preview and the path of the full copy."""
    if len(text) <= MAX_RESULT_CHARS:
        return text
    path = save_tool_output(text, tool_name, workdir)
    if path is None:
        return head_tail(text, FAILED_OUTPUT_CHARS)
    return (
        f"Output too large ({len(text)} characters). Full output saved to: {path}\n"
        "Read only the part you need with `read` (lines) or find it with `search` (path).\n"
        f"Preview:\n{head_tail(text, PREVIEW_CHARS)}"
    )


def page_file_content(content: str, start_line: int, total_lines: int) -> Tuple[str, str]:
    """Return (first page, notice); the notice is empty when everything fits."""
    if len(content) <= MAX_RESULT_CHARS:
        return content, ""
    cut = content.rfind("\n", 0, MAX_RESULT_CHARS) + 1
    if cut <= 0:
        return content[:MAX_RESULT_CHARS], (
            f"PARTIAL: line {start_line} is longer than {MAX_RESULT_CHARS} characters and was cut. "
            "Use `search` with this path to find a specific part."
        )
    page = content[:cut]
    end_line = start_line + page.count("\n") - 1
    return page, (
        f"PARTIAL: showing lines {start_line}-{end_line} of {total_lines}. "
        f"Continue with lines=\"{end_line + 1}-{min(total_lines, end_line + 400)}\" "
        "or use `search` to find a specific part."
    )
