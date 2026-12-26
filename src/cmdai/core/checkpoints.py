"""Content-addressed workspace checkpoints with full snapshot & restore."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, fields
from typing import Dict, List, Optional, Tuple

from .project_scope import GLOBAL_DOT_EXCLUSIONS, is_unsafe_global_dir


_IGNORED_DIRS = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cmdai_code_project",
    ".cmdaicode",
    ".cmdai",
    "dist",
    "build",
    "models",
    "appdata",
}) | frozenset(d.lower() for d in GLOBAL_DOT_EXCLUSIONS)

_MAX_BLOB_BYTES = 10 * 1024 * 1024  # 10 MB per file
_MAX_SNAPSHOT_FILES = 2500

# Cross-instance digest cache. A new CheckpointManager is created per turn, so
# an instance cache would never hit; hashing every file in the workspace on
# every turn is what made "Send" feel like it hung for seconds.
_DIGEST_CACHE: Dict[str, Tuple[int, int, str]] = {}
_DIGEST_LOCK = threading.Lock()


@dataclass
class Checkpoint:
    id: str
    prompt: str
    timestamp: float
    files_changed: List[str]
    stats: Dict[str, int]
    diff: str
    is_active: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Checkpoint":
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        values.setdefault("diff", "")
        return cls(**values)


class CheckpointManager:
    """Manage content-addressed file snapshots for reliable checkpoint rollback."""

    def __init__(self, workdir: str = "."):
        self.workdir = os.path.abspath(workdir)
        self._disabled: bool = is_unsafe_global_dir(self.workdir)
        self.checkpoints_dir = os.path.join(self.workdir, ".cmdai_code_project", "checkpoints")
        self.blobs_dir = os.path.join(self.checkpoints_dir, "blobs")
        self.snapshots_dir = os.path.join(self.checkpoints_dir, "snapshots")
        self.diffs_dir = os.path.join(self.checkpoints_dir, "diffs")
        self.active_checkpoint_id: Optional[str] = None
        if not self._disabled:
            os.makedirs(self.checkpoints_dir, exist_ok=True)
            os.makedirs(self.blobs_dir, exist_ok=True)
            os.makedirs(self.snapshots_dir, exist_ok=True)
            os.makedirs(self.diffs_dir, exist_ok=True)
            self._load_active()

    def _meta_file(self) -> str:
        return os.path.join(self.checkpoints_dir, "checkpoints.json")

    def _snapshot_file(self, checkpoint_id: str) -> str:
        return os.path.join(self.snapshots_dir, f"{checkpoint_id}.json")

    def _blob_path(self, digest: str) -> str:
        return os.path.join(self.blobs_dir, digest)

    def _diff_file(self, checkpoint_id: str) -> str:
        return os.path.join(self.diffs_dir, f"{checkpoint_id}.diff")

    def _load_active(self) -> None:
        mf = self._meta_file()
        if os.path.exists(mf):
            try:
                with open(mf, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.active_checkpoint_id = data.get("active_id")
            except Exception:
                pass

    @staticmethod
    def _write_atomic(path: str, text: str) -> None:
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8", errors="surrogatepass", newline="") as f:
                f.write(text)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def load_diff(self, checkpoint: Checkpoint) -> str:
        """Diff of one checkpoint. `list_checkpoints` leaves it out to stay fast."""
        if checkpoint.diff or self._disabled or not checkpoint.id:
            return checkpoint.diff
        try:
            with open(self._diff_file(checkpoint.id), "r", encoding="utf-8",
                      errors="surrogatepass", newline="") as f:
                return f.read()
        except OSError:
            return ""

    def _save_checkpoints(self, checkpoints: List[Checkpoint], new_id: str = "") -> None:
        """Store the list, and every diff in a file of its own.

        All diffs used to live in checkpoints.json; it reached 60 MB and was read
        and written in full on every turn. Entries in the old format still carry
        their diff and are moved out here. The list is replaced only after all
        diffs are on disk, so a failure cannot lose one.
        """
        mf = self._meta_file()
        try:
            entries = []
            legacy = False
            for c in checkpoints:
                entry = c.to_dict()
                diff = entry.pop("diff") or ""
                if diff:
                    if not os.path.exists(self._diff_file(c.id)):
                        self._write_atomic(self._diff_file(c.id), diff)
                        legacy = legacy or c.id != new_id
                entries.append(entry)
            if legacy and os.path.exists(mf) and not os.path.exists(mf + ".old-format.bak"):
                shutil.copyfile(mf, mf + ".old-format.bak")
            self._write_atomic(mf, json.dumps(
                {"active_id": self.active_checkpoint_id, "checkpoints": entries},
                indent=2, ensure_ascii=False,
            ))
        except Exception:
            return
        self._remove_unlisted_diffs({c.id for c in checkpoints})

    def _remove_unlisted_diffs(self, listed: set) -> None:
        """Delete diffs of checkpoints that dropped off the list (50 are kept)."""
        try:
            for name in os.listdir(self.diffs_dir):
                if name.startswith("cp_") and name.endswith(".diff") and name[:-5] not in listed:
                    os.remove(os.path.join(self.diffs_dir, name))
        except OSError:
            pass

    def list_checkpoints(self) -> List[Checkpoint]:
        if self._disabled:
            return []
        mf = self._meta_file()
        if not os.path.exists(mf):
            return []
        try:
            with open(mf, "r", encoding="utf-8") as f:
                data = json.load(f)
                cps = [Checkpoint.from_dict(d) for d in data.get("checkpoints", [])]
                for c in cps:
                    c.is_active = c.id == self.active_checkpoint_id
                return cps
        except Exception:
            return []

    @staticmethod
    def _sha256_file(path: str) -> Optional[str]:
        try:
            if os.path.getsize(path) > _MAX_BLOB_BYTES:
                return None
            h = hashlib.sha256()
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
            return h.hexdigest()
        except Exception:
            return None

    def _walk_workspace_relpaths(self) -> List[Tuple[str, str]]:
        """Return [(posix_relpath, abs_path)] for all non-ignored workspace files."""
        if self._disabled:
            return []
        results: List[Tuple[str, str]] = []
        for root, dirs, files in os.walk(self.workdir):
            dirs[:] = [d for d in dirs if d.lower() not in _IGNORED_DIRS]
            for fn in files:
                abs_p = os.path.join(root, fn)
                if os.path.islink(abs_p):
                    continue
                rel = os.path.relpath(abs_p, self.workdir).replace("\\", "/")
                results.append((rel, abs_p))
                if len(results) > _MAX_SNAPSHOT_FILES:
                    return []
        return results

    def _capture_manifest(self) -> Dict[str, str]:
        """Store unique file blobs and return {posix_relpath: sha256}."""
        manifest: Dict[str, str] = {}
        for rel, abs_p in self._walk_workspace_relpaths():
            digest = None
            try:
                st = os.stat(abs_p)
                sig = (int(st.st_size), int(st.st_mtime_ns))
                with _DIGEST_LOCK:
                    cached = _DIGEST_CACHE.get(abs_p)
                if cached and cached[0] == sig[0] and cached[1] == sig[1]:
                    digest = cached[2]
                else:
                    digest = self._sha256_file(abs_p)
                    if digest:
                        with _DIGEST_LOCK:
                            _DIGEST_CACHE[abs_p] = (sig[0], sig[1], digest)
            except Exception:
                digest = self._sha256_file(abs_p)
            if not digest:
                continue
            manifest[rel] = digest
            bpath = self._blob_path(digest)
            if not os.path.exists(bpath):
                try:
                    shutil.copyfile(abs_p, bpath)
                except Exception:
                    pass
        return manifest

    def _load_snapshot_manifest(self, checkpoint_id: str) -> Optional[Dict[str, str]]:
        sf = self._snapshot_file(checkpoint_id)
        if not os.path.exists(sf):
            return None
        try:
            with open(sf, "r", encoding="utf-8") as f:
                data = json.load(f)
            files_map = data.get("files") if isinstance(data, dict) else None
            return dict(files_map) if isinstance(files_map, dict) else None
        except Exception:
            return None

    def _diff_against_manifest(
        self, prev_manifest: Dict[str, str], curr_manifest: Dict[str, str]
    ) -> Tuple[List[str], str]:
        """Compute changed files and unified diff between two snapshot manifests."""
        all_paths = sorted(set(prev_manifest.keys()) | set(curr_manifest.keys()))
        changed: List[str] = []
        diff_chunks: List[str] = []
        for rel in all_paths:
            old_h = prev_manifest.get(rel)
            new_h = curr_manifest.get(rel)
            if old_h == new_h:
                continue
            changed.append(rel)
            old_lines: List[str] = []
            new_lines: List[str] = []
            if old_h and os.path.exists(self._blob_path(old_h)):
                try:
                    with open(self._blob_path(old_h), "r", encoding="utf-8", errors="replace") as f:
                        old_lines = f.read().splitlines()
                except Exception:
                    old_lines = []
            if new_h and os.path.exists(self._blob_path(new_h)):
                try:
                    with open(self._blob_path(new_h), "r", encoding="utf-8", errors="replace") as f:
                        new_lines = f.read().splitlines()
                except Exception:
                    new_lines = []
            ud = list(
                difflib.unified_diff(
                    old_lines,
                    new_lines,
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                    lineterm="",
                )
            )
            if ud:
                diff_chunks.append("\n".join(ud))
        return changed, "\n".join(diff_chunks)

    def create_checkpoint(self, prompt: str) -> Checkpoint:
        ts = time.time()
        if self._disabled:
            return Checkpoint(
                id="",
                prompt=prompt[:200],
                timestamp=ts,
                files_changed=[],
                stats={"added": 0, "removed": 0},
                diff="",
                is_active=False,
            )
        p_hash = hashlib.sha256(f"{prompt}_{ts}".encode()).hexdigest()[:8]
        time_str = time.strftime("%Y%m%d_%H%M%S", time.localtime(ts))
        cid = f"cp_{time_str}_{p_hash}"

        prev_cps = self.list_checkpoints()
        manifest = self._capture_manifest()
        try:
            with open(self._snapshot_file(cid), "w", encoding="utf-8") as f:
                json.dump({"id": cid, "files": manifest}, f, ensure_ascii=False)
        except Exception:
            pass

        files_changed: List[str] = []
        diff_text = ""
        added = 0
        removed = 0

        prev_manifest = self._load_snapshot_manifest(prev_cps[0].id) if prev_cps else None
        if prev_manifest is not None and prev_manifest == manifest:
            # Nothing on disk changed since the last checkpoint. Skip two git
            # subprocesses entirely: this is the common case for a chat turn,
            # and they were a large part of the delay before the next queued
            # prompt could start.
            git_ok = True
        else:
            git_ok = False
            try:
                _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                res = subprocess.run(
                    ["git", "diff", "HEAD"],
                    cwd=self.workdir,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    creationflags=_flags,
                )
                if res.returncode == 0:
                    git_ok = True
                    diff_text = res.stdout or ""
                st_res = subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=self.workdir,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    creationflags=_flags,
                )
                if st_res.returncode == 0:
                    git_ok = True
                    for line in st_res.stdout.splitlines():
                        if line.strip():
                            files_changed.append(line[2:].strip().strip('"'))
            except Exception:
                git_ok = False

            if not git_ok and prev_cps:
                if prev_manifest is not None:
                    files_changed, diff_text = self._diff_against_manifest(prev_manifest, manifest)

        for line in diff_text.splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                added += 1
            elif line.startswith("-") and not line.startswith("---"):
                removed += 1

        cp = Checkpoint(
            id=cid,
            prompt=prompt[:200],
            timestamp=ts,
            files_changed=files_changed,
            stats={"added": added, "removed": removed},
            diff=diff_text,
            is_active=True,
        )

        self.active_checkpoint_id = cid
        for old_c in prev_cps:
            old_c.is_active = False
        prev_cps.insert(0, cp)
        prev_cps = prev_cps[:50]
        self._save_checkpoints(prev_cps, new_id=cid)
        return cp

    def revert_checkpoint(self, checkpoint_id: str) -> bool:
        if self._disabled or not checkpoint_id:
            return False
        cps = self.list_checkpoints()
        target = next((c for c in cps if c.id == checkpoint_id), None)
        if not target:
            return False

        target_manifest = self._load_snapshot_manifest(checkpoint_id)
        if target_manifest is None:
            # Legacy checkpoint fallback without snapshot manifest
            try:
                _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                subprocess.run(
                    ["git", "checkout", "."],
                    cwd=self.workdir,
                    stdin=subprocess.DEVNULL,
                    creationflags=_flags,
                    check=True,
                )
                self.active_checkpoint_id = checkpoint_id
                self._save_checkpoints(cps)
                return True
            except Exception:
                return False

        try:
            # 1. Remove files created after the target checkpoint
            for rel, abs_p in self._walk_workspace_relpaths():
                if rel not in target_manifest:
                    try:
                        os.remove(abs_p)
                    except Exception:
                        pass

            # 2. Restore every file in target_manifest from content-addressed blobs
            for rel, digest in target_manifest.items():
                bpath = self._blob_path(digest)
                if not os.path.exists(bpath):
                    continue
                dest = os.path.normpath(os.path.join(self.workdir, rel))
                if os.path.exists(dest) and self._sha256_file(dest) == digest:
                    continue
                os.makedirs(os.path.dirname(dest) or self.workdir, exist_ok=True)
                shutil.copyfile(bpath, dest)

            self.active_checkpoint_id = checkpoint_id
            self._save_checkpoints(cps)
            return True
        except Exception:
            return False
