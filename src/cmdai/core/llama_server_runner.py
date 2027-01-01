"""Subprocess `llama-server` proxy with DSpark speculative decoding & new-arch GGUF support.

Provides `LlamaServerProxy` as a drop-in replacement for `llama_cpp.Llama`
(`create_chat_completion`, `n_ctx()`, `tokenize()`, `close()`) backed by
mainline `llama.cpp`'s `llama-server.exe`, enabling:
  1. New GGUF architectures not yet in `llama-cpp-python` (e.g. `inkling2_loop`).
  2. DSpark block-speculative decoding (`--spec-type draft-dspark -md <drafter>`).
"""

from __future__ import annotations

from .children import adopt as adopt_child
import atexit
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Generator, List, Optional, Tuple


_DSPARK_UNSUPPORTED_ARCHS = frozenset({"inkling2_loop"})


def is_dspark_sidecar(filename: str) -> bool:
    """Return True if `filename` is a DSpark speculative drafter GGUF, not a chat model."""
    low = os.path.basename(str(filename or "")).lower()
    if not low.endswith(".gguf"):
        return False
    return (
        low.startswith(("dspark-", "dspark_"))
        or "-dspark-drafter" in low
        or "_dspark_drafter" in low
    )


def read_gguf_arch_fast(model_path: str) -> str:
    """Read `general.architecture` from the GGUF header in <1 ms without external deps."""
    try:
        with open(model_path, "rb") as f:
            if f.read(4) != b"GGUF":
                return ""

            ver_b = f.read(4)
            if len(ver_b) < 4:
                return ""

            version = struct.unpack("<I", ver_b)[0]
            if version == 1:
                counts_b = f.read(8)
                if len(counts_b) < 8:
                    return ""

                _, kv_count = struct.unpack("<II", counts_b)
                u64_len = False
            else:
                counts_b = f.read(16)
                if len(counts_b) < 16:
                    return ""

                _, kv_count = struct.unpack("<QQ", counts_b)
                u64_len = True

            def _read_len() -> int:
                b = f.read(8 if u64_len else 4)
                return struct.unpack("<Q" if u64_len else "<I", b)[0]

            def _read_str() -> str:
                n = _read_len()
                if n > 262_144:
                    raise ValueError("implausible GGUF string")
                return f.read(n).decode("utf-8", errors="ignore")

            scalar_sz = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}

            def _skip(vtype: int) -> None:
                if vtype in scalar_sz:
                    f.seek(scalar_sz[vtype], os.SEEK_CUR)
                    return
                if vtype == 8:
                    n = _read_len()
                    f.seek(n, os.SEEK_CUR)
                    return
                if vtype == 9:
                    et = struct.unpack("<I", f.read(4))[0]
                    arr_n = _read_len()
                    if et in scalar_sz:
                        f.seek(scalar_sz[et] * arr_n, os.SEEK_CUR)
                    else:
                        for _ in range(arr_n):
                            _skip(et)
                    return
                raise ValueError("unknown GGUF type")

            for _ in range(min(int(kv_count), 64)):
                key = _read_str()
                vtype = struct.unpack("<I", f.read(4))[0]
                if key == "general.architecture" and vtype == 8:
                    return _read_str().strip().lower()
                _skip(vtype)
    except Exception:
        pass
    return ""




def read_gguf_has_moe(model_path: str) -> bool:
    """Return True if the GGUF header declares `.expert_count > 0` (sparse MoE)."""
    try:
        with open(model_path, "rb") as f:
            if f.read(4) != b"GGUF":
                return False
            ver_b = f.read(4)
            if len(ver_b) < 4:
                return False
            version = struct.unpack("<I", ver_b)[0]
            if version == 1:
                counts_b = f.read(8)
                if len(counts_b) < 8:
                    return False
                _, kv_count = struct.unpack("<II", counts_b)
                u64_len = False
            else:
                counts_b = f.read(16)
                if len(counts_b) < 16:
                    return False
                _, kv_count = struct.unpack("<QQ", counts_b)
                u64_len = True

            def _read_len() -> int:
                b = f.read(8 if u64_len else 4)
                return struct.unpack("<Q" if u64_len else "<I", b)[0]

            def _read_str() -> str:
                n = _read_len()
                if n > 262_144:
                    raise ValueError("implausible GGUF string")
                return f.read(n).decode("utf-8", errors="ignore")

            scalar_fmt = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<B", 10: "<Q", 11: "<q", 12: "<d"}
            scalar_sz = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}

            def _skip(vtype: int) -> None:
                if vtype in scalar_sz:
                    f.seek(scalar_sz[vtype], os.SEEK_CUR)
                    return
                if vtype == 8:
                    n = _read_len()
                    f.seek(n, os.SEEK_CUR)
                    return
                if vtype == 9:
                    et = struct.unpack("<I", f.read(4))[0]
                    arr_n = _read_len()
                    if et in scalar_sz:
                        f.seek(scalar_sz[et] * arr_n, os.SEEK_CUR)
                    else:
                        for _ in range(arr_n):
                            _skip(et)
                    return
                raise ValueError("unknown GGUF type")

            for _ in range(min(int(kv_count), 96)):
                key = _read_str()
                vtype = struct.unpack("<I", f.read(4))[0]
                if key.endswith(".expert_count") and vtype in (0, 1, 2, 3, 4, 5, 10, 11):
                    val = struct.unpack(scalar_fmt[vtype], f.read(scalar_sz[vtype]))[0]
                    return int(val) > 0
                _skip(vtype)
    except Exception:
        pass
    return False

def _tokenize_stem(name: str) -> List[str]:
    stem = os.path.splitext(os.path.basename(name))[0].lower()
    raw = [t for t in re.split(r"[-_.\s]+", stem) if t]
    ignore = {
        "gguf", "dspark", "drafter", "mmproj", "q2", "q3", "q4", "q5", "q6", "q8",
        "k", "m", "s", "xl", "xs", "xxs", "f16", "bf16", "f32", "iq1", "iq2",
        "iq3", "iq4", "ud", "0", "it", "instruct", "mainline",
    }
    return [t for t in raw if t not in ignore]


def find_matching_dspark(model_path: str, extra_dirs: Optional[List[str]] = None) -> Optional[str]:
    """Find a matching DSpark drafter `.gguf` sidecar for `model_path`."""
    if not model_path or not os.path.isfile(model_path):
        return None
    if is_dspark_sidecar(model_path):
        return None

    search_dirs: List[str] = []
    model_dir = os.path.dirname(os.path.abspath(model_path))
    if os.path.isdir(model_dir):
        search_dirs.append(model_dir)
    for d in extra_dirs or []:
        if d and os.path.isdir(d) and os.path.abspath(d) not in search_dirs:
            search_dirs.append(os.path.abspath(d))

    candidates: List[str] = []
    for d in search_dirs:
        try:
            for fn in sorted(os.listdir(d)):
                low = fn.lower()
                if is_dspark_sidecar(fn) and "_old" not in low:
                    candidates.append(os.path.join(d, fn))
        except OSError:
            continue

    if not candidates:
        return None

    m_tokens = _tokenize_stem(model_path)
    if not m_tokens:
        return None

    best_path: Optional[str] = None
    best_score = -1
    for cand in candidates:
        c_tokens = set(_tokenize_stem(cand))
        overlap = sum(1 for t in m_tokens if t in c_tokens)
        if overlap < min(2, len(m_tokens)):
            continue
        # Prefer Q8_0 over BF16/F16 at equal token overlap to save VRAM.
        q_bonus = 1 if "q8_0" in os.path.basename(cand).lower() else 0
        score = overlap * 10 + q_bonus
        if score > best_score:
            best_score = score
            best_path = cand
    return best_path


def find_llama_server_binary() -> Optional[str]:
    """Locate `llama-server.exe` (or `llama-server`) installed with CMDAI / LocalLLMAPI."""
    exe_name = "llama-server.exe" if os.name == "nt" else "llama-server"
    here = os.path.abspath(os.path.dirname(__file__))
    candidates = [
        os.path.abspath(os.path.join(here, "..", "..", "..", "bin", "llama-vulkan", exe_name)),
        os.path.abspath(os.path.join(here, "..", "bin", "llama-vulkan", exe_name)),
        os.path.join(r"E:\CMDAI CODE\bin\llama-vulkan", exe_name),
        os.path.join(r"C:\LocalLLMAPI\bin\llama-vulkan", exe_name),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return shutil.which(exe_name)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def needs_llama_server_proxy(model_path: str) -> bool:
    """Return True when `llama-server` should handle this GGUF instead of `llama-cpp-python`."""
    arch = read_gguf_arch_fast(model_path)
    if arch in _DSPARK_UNSUPPORTED_ARCHS:
        return True
    if find_matching_dspark(model_path) is not None:
        return True
    return False


class LlamaServerProxy:
    """Drop-in `llama_cpp.Llama`-compatible proxy backed by `llama-server.exe`."""

    def __init__(
        self,
        model_path: str,
        n_gpu_layers: int = -1,
        n_ctx: int = 8192,
        mmproj_path: Optional[str] = None,
        dspark_path: Optional[str] = None,
        server_exe: Optional[str] = None,
        startup_timeout: float = 180.0,
    ) -> None:
        self.model_path = os.path.abspath(model_path)
        self._n_ctx = max(2048, int(n_ctx or 8192))
        self.n_gpu_layers = int(n_gpu_layers)
        self.mmproj_path = os.path.abspath(mmproj_path) if mmproj_path and os.path.isfile(mmproj_path) else None
        self.dspark_path = os.path.abspath(dspark_path) if dspark_path and os.path.isfile(dspark_path) else None
        self.server_exe = server_exe or find_llama_server_binary()
        if not self.server_exe or not os.path.isfile(self.server_exe):
            raise RuntimeError("llama-server.exe not found; cannot load model via llama.cpp proxy.")

        self._proc: Optional[subprocess.Popen] = None
        self._port: int = 0
        self._base_url: str = ""
        self._stderr_path: str = ""
        self._closed: bool = False
        self._lock = threading.Lock()
        self.dspark_active: bool = False

        atexit.register(self.close)
        self._start_with_dspark_fallback(startup_timeout)

    @staticmethod
    def _get_vulkan_free_mib(server_exe: str) -> Optional[int]:
        """Return free MiB on Vulkan0 via `llama-server --list-devices`, or None."""
        import re
        try:
            kwargs: Dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "timeout": 8,
                "encoding": "utf-8",
                "errors": "replace",
            }
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run([server_exe, "--list-devices"], **kwargs)
            out = (res.stdout or "") + "\n" + (res.stderr or "")
            for line in out.splitlines():
                if "Vulkan" in line:
                    m = re.search(r"(\d+)\s*MiB\s+free", line)
                    if m:
                        return int(m.group(1))
        except Exception:
            pass
        return None

    def _build_attempts(self) -> List[Tuple[bool, str]]:
        want_gpu = self.n_gpu_layers != 0
        gpu_modes: List[str] = []
        if want_gpu and self.server_exe:
            vk_free = self._get_vulkan_free_mib(self.server_exe)
            try:
                model_mib = os.path.getsize(self.model_path) // (1024 * 1024)
            except OSError:
                model_mib = 0
            try:
                dspark_mib = (
                    os.path.getsize(self.dspark_path) // (1024 * 1024)
                    if self.dspark_path
                    else 0
                )
            except OSError:
                dspark_mib = 0

            is_moe = read_gguf_has_moe(self.model_path)
            needed_mib = model_mib + dspark_mib + 1400
            if vk_free is not None and model_mib > 0 and needed_mib > vk_free:
                if is_moe and (model_mib + dspark_mib + 512) < vk_free:
                    gpu_modes.append("cmoe")
                else:
                    print(
                        f"[LlamaServer] {os.path.basename(self.model_path)} ({model_mib} MiB + KV/DSpark) "
                        f"exceeds Vulkan free memory ({vk_free} MiB); starting directly in UMA CPU + DSpark mode.",
                        flush=True,
                    )
            else:
                gpu_modes.append("full")
                if is_moe:
                    gpu_modes.append("cmoe")
        elif want_gpu:
            gpu_modes.append("full")
            if read_gguf_has_moe(self.model_path):
                gpu_modes.append("cmoe")

        attempts: List[Tuple[bool, str]] = []
        for gm in gpu_modes:
            if self.dspark_path:
                attempts.append((True, gm))
            attempts.append((False, gm))
        if self.dspark_path:
            attempts.append((True, "cpu"))
        attempts.append((False, "cpu"))
        return attempts

    def _start_with_dspark_fallback(self, startup_timeout: float) -> None:
        attempts = self._build_attempts()

        last_exc: Optional[BaseException] = None
        for use_dspark, gpu_mode in attempts:
            try:
                self._launch(use_dspark=use_dspark, gpu_mode=gpu_mode, startup_timeout=startup_timeout)
                self.dspark_active = bool(use_dspark)
                return
            except Exception as exc:
                last_exc = exc
                first_line = str(exc).splitlines()[0][:180] if str(exc) else type(exc).__name__
                print(
                    f"[LlamaServer] Attempt (dspark={use_dspark}, gpu={gpu_mode}) failed: {first_line}",
                    flush=True,
                )
                self._stop_proc()
        if last_exc is not None:
            raise last_exc

    def _launch(self, *, use_dspark: bool, gpu_mode: str, startup_timeout: float) -> None:
        port = _pick_free_port()
        cmd: List[str] = [
            self.server_exe,  # type: ignore[list-item]
            "-m", self.model_path,
            "--host", "127.0.0.1",
            "--port", str(port),
            "-np", "1",
            "-c", str(self._n_ctx),
            "-b", "512",
            "-ub", "256",
            "--jinja",
            "-fa", "on",
            "-ctk", "q8_0",
            "-ctv", "q8_0",
        ]
        if gpu_mode == "full":
            cmd.extend(["-fit", "on", "-fitt", "2048"])
        elif gpu_mode == "cmoe":
            cmd.extend(["-cmoe", "-fit", "on", "-fitt", "2560"])
        else:
            cmd.extend(["-dev", "none", "-ngl", "0"])
        if self.mmproj_path:
            cmd.extend(["--mmproj", self.mmproj_path])
        if use_dspark and self.dspark_path:
            cmd.extend([
                "-md", self.dspark_path,
                "--spec-type", "draft-dspark",
                "--spec-draft-n-max", "3",
            ])
            if gpu_mode == "cpu":
                cmd.extend(["-ngld", "0"])

        fd, log_path = tempfile.mkstemp(prefix="llama_srv_", suffix=".log")
        os.close(fd)
        self._stderr_path = log_path
        log_f = open(log_path, "w", encoding="utf-8", errors="replace")

        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self._port = port
        self._base_url = f"http://127.0.0.1:{port}"
        self._proc = adopt_child(subprocess.Popen(
            cmd,
            cwd=os.path.dirname(self.server_exe),  # type: ignore[arg-type]
            stdout=log_f,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        ))
        log_f.close()

        deadline = time.time() + max(10.0, float(startup_timeout))
        while time.time() < deadline:
            if self._proc.poll() is not None:
                tail = self._read_log_tail()
                raise RuntimeError(
                    f"llama-server exited with code {self._proc.returncode}: {tail or 'no output'}"
                )
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.15):
                    req = urllib.request.Request(f"{self._base_url}/health", method="GET")
                    with urllib.request.urlopen(req, timeout=1.5) as resp:
                        if resp.status == 200:
                            return
            except Exception:
                pass
            time.sleep(0.3)

        self._stop_proc()
        raise TimeoutError(f"llama-server did not become healthy within {startup_timeout:.0f}s.")

    def _read_log_tail(self, max_chars: int = 800) -> str:
        if not self._stderr_path or not os.path.exists(self._stderr_path):
            return ""

        try:
            with open(self._stderr_path, "r", encoding="utf-8", errors="replace") as f:
                txt = f.read().strip()
            return txt[-max_chars:] if len(txt) > max_chars else txt
        except Exception:
            return ""


    def n_ctx(self) -> int:
        return self._n_ctx

    def tokenize(self, text_bytes: bytes, add_bos: bool = False) -> List[int]:
        try:
            s = text_bytes.decode("utf-8", errors="replace")
        except Exception:
            s = ""
        est = max(1, len(s) // 4) if s else 0
        return [1] * est

    def create_chat_completion(
        self,
        messages: List[Dict[str, Any]],
        temperature: float = 0.6,
        top_p: Optional[float] = None,
        top_k: Optional[int] = None,
        min_p: Optional[float] = None,
        max_tokens: Optional[int] = None,
        stream: bool = False,
        stop: Optional[Any] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[Any] = None,
        response_format: Optional[Dict[str, Any]] = None,
        chat_template_kwargs: Optional[Dict[str, Any]] = None,
        reasoning_effort: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        if self._closed or not self._proc or self._proc.poll() is not None:
            raise RuntimeError("llama-server process is not running.")

        payload: Dict[str, Any] = {
            "messages": messages,
            "temperature": float(temperature if temperature is not None else 0.6),
            "stream": bool(stream),
        }
        if max_tokens is not None and int(max_tokens) > 0:
            payload["max_tokens"] = int(max_tokens)
        explicit_opts = {
            "top_p": top_p,
            "top_k": top_k,
            "min_p": min_p,
            "stop": stop,
            "tools": tools,
            "tool_choice": tool_choice,
            "response_format": response_format,
            "chat_template_kwargs": chat_template_kwargs,
            "reasoning_effort": reasoning_effort,
        }
        for k, v in explicit_opts.items():
            if v is not None:
                payload[k] = v
        for k in ("top_p", "top_k", "min_p", "stop", "tools", "tool_choice", "response_format", "chat_template_kwargs", "reasoning_effort"):
            if k in kwargs and kwargs[k] is not None and k not in payload:
                payload[k] = kwargs[k]
        if stream:
            payload["stream_options"] = {"include_usage": True}

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self._base_url}/v1/chat/completions",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        if not stream:
            with urllib.request.urlopen(req, timeout=600.0) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))

        def _sse_iter() -> Generator[Dict[str, Any], None, None]:
            try:
                with urllib.request.urlopen(req, timeout=600.0) as resp:
                    while True:
                        raw_line = resp.readline()
                        if not raw_line:
                            break
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            yield json.loads(data_str)
                        except Exception:
                            continue
            except urllib.error.HTTPError as he:
                err_body = he.read().decode("utf-8", errors="replace") if he.fp else str(he)
                raise RuntimeError(f"llama-server HTTP {he.code}: {err_body}") from he

        return _sse_iter()

    def _stop_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except Exception:
                        proc.kill()
            except Exception:
                pass
        if self._stderr_path and os.path.exists(self._stderr_path):
            try:
                os.remove(self._stderr_path)
            except Exception:
                pass
            self._stderr_path = ""

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop_proc()
