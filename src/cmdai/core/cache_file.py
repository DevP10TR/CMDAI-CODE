"""One JSON cache file shared by several threads.

Both model caches used to be read, changed and rewritten in place with no lock.
Two providers listed at once could catch each other mid-write, read the file as
empty, and save that over everything the other one knew.
"""
import json
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator


def write_json_atomic(path: str, data: Any) -> None:
    """Replace `path` in one step. On failure the old file stays as it was."""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=2, ensure_ascii=False))
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows: somebody is reading it right now.
                time.sleep(0.02 * (attempt + 1))
    except Exception:
        pass
    try:
        os.remove(tmp)
    except OSError:
        pass


class MergedCache:
    """Merges entries into a cache file under a lock."""

    def __init__(self, load: Callable[[], Dict[str, Any]], save: Callable[[Dict[str, Any]], None]) -> None:
        self._load = load
        self._save = save
        self._lock = threading.RLock()
        self._local = threading.local()

    def update(self, changes: Dict[str, Any]) -> None:
        """Store entries; a value of None removes the key."""
        pending = getattr(self._local, "pending", None)
        if pending is not None:
            pending.update(changes)
            return
        with self._lock:
            cache = self._load()
            if all(cache.get(k) == v for k, v in changes.items()):
                return
            for key, item in changes.items():
                if item is None:
                    cache.pop(key, None)
                else:
                    cache[key] = item
            self._save(cache)

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Hold this thread's updates and write once: a provider can list 500 models."""
        if getattr(self._local, "pending", None) is not None:
            yield
            return
        self._local.pending = {}
        try:
            yield
        finally:
            pending, self._local.pending = self._local.pending, None
            if pending:
                self.update(pending)
