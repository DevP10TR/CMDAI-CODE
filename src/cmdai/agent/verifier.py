import ast
import json
import os
import re
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple


def verify_code_syntax(filepath: str, content: str) -> Tuple[bool, str]:
    ext = os.path.splitext(filepath)[1].lower()

    if ext in (".py", ".pyw"):
        try:
            ast.parse(content, filename=filepath)
            if os.path.exists(filepath):
                try:
                    from .lsp_client import run_file_diagnostics, format_diagnostics_summary
                    diags = run_file_diagnostics(filepath)
                    error_diags = [d for d in diags if d.get("severity") == "error"]
                    if error_diags:
                        return False, format_diagnostics_summary(error_diags)
                except Exception:
                    pass
            return True, ""
        except SyntaxError as e:
            lineno = e.lineno or 1
            offset = e.offset or 0
            text_line = (e.text or "").strip()
            msg = e.msg or "Syntax error"
            detail = f"SyntaxError in {filepath} at line {lineno} (col {offset}): {msg}"
            if text_line:
                detail += f"\n  -> {text_line}"
            return False, detail
        except Exception as e:
            return False, f"Verification failed for {filepath}: {str(e)}"


    elif ext == ".json":
        try:
            json.loads(content)
            return True, ""
        except json.JSONDecodeError as e:
            return False, f"JSONDecodeError in {filepath} at line {e.lineno} (col {e.colno}): {e.msg}"
        except Exception as e:
            return False, f"JSON verification failed: {str(e)}"

    elif ext == ".toml":
        try:
            try:
                import tomllib
                tomllib.loads(content)
                return True, ""
            except ImportError:
                import tomli
                tomli.loads(content)
                return True, ""
        except Exception as e:
            return False, f"TOML syntax error in {filepath}: {str(e)}"

    elif ext in (".js", ".mjs", ".cjs"):
        # Fast real syntax check via `node --check` when available; never use naive regex bracket counting.
        import shutil
        import tempfile

        node_bin = shutil.which("node")
        if not node_bin:
            return True, ""
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile("w", suffix=ext, encoding="utf-8", delete=False) as tf:
                tf.write(content)
                tmp_path = tf.name
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            proc = subprocess.run(
                [node_bin, "--check", tmp_path],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                creationflags=flags,
            )
            if proc.returncode != 0:
                err_out = (proc.stderr or proc.stdout or "").strip()
                if "Cannot use import statement outside a module" in err_out or "Unexpected token 'export'" in err_out:
                    return True, ""
                short_err = "\n".join(err_out.splitlines()[:4])
                return False, f"JavaScript syntax error in {filepath}: {short_err}"
        except Exception:
            return True, ""
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
        return True, ""

    elif ext in (".ts", ".jsx", ".tsx", ".css", ".html"):
        # Do not run naive regex bracket counting on TS/JSX/HTML/CSS (causes false positives on
        # template literals, regex literals, JSX attributes, and prose parentheses in HTML).
        return True, ""

    return True, ""


def scan_project_bugs(workdir: str = ".") -> Dict[str, Any]:
    abs_workdir = os.path.abspath(workdir)
    errors_by_file: Dict[str, List[str]] = {}
    scanned_count = 0

    ignored_dirs = {
        ".git", ".svn", "node_modules", "venv", ".venv", "env",
        "__pycache__", ".pytest_cache", ".cmdai_code_project", ".cmdaicode", ".cmdai",
        "dist", "build", "target", ".idea", ".vscode"
    }

    for root, dirs, files in os.walk(abs_workdir):
        dirs[:] = [d for d in dirs if d not in ignored_dirs and not d.startswith(".")]

        for filename in files:
            ext = os.path.splitext(filename)[1].lower()
            if ext not in (".py", ".json", ".toml"):
                continue

            filepath = os.path.join(root, filename)
            scanned_count += 1
            try:
                with open(filepath, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
                
                is_valid, err_msg = verify_code_syntax(filepath, content)
                if not is_valid:
                    rel_p = os.path.relpath(filepath, abs_workdir)
                    errors_by_file[rel_p] = [err_msg]
            except Exception as e:
                rel_p = os.path.relpath(filepath, abs_workdir)
                errors_by_file[rel_p] = [f"File read error: {str(e)}"]

    return {
        "scanned_files": scanned_count,
        "error_files": len(errors_by_file),
        "errors": errors_by_file,
    }


def detect_verify_commands(workdir: str = ".") -> List[Dict[str, str]]:
    """Detect available verification commands for Python, Rust, Node, and built-in syntax scan."""
    wd = os.path.abspath(workdir or ".")
    checks: List[Dict[str, str]] = []
    seen_cmds: set[str] = set()

    def _add(label: str, cmd: str) -> None:
        if cmd not in seen_cmds:
            seen_cmds.add(cmd)
            checks.append({"label": label, "command": cmd})

    # Python (pytest / unittest)
    has_pytest_cfg = any(
        os.path.isfile(os.path.join(wd, fn))
        for fn in ("pytest.ini", "pyproject.toml", "setup.cfg", "conftest.py")
    )
    has_tests_dir = os.path.isdir(os.path.join(wd, "tests")) or os.path.isdir(os.path.join(wd, "test"))
    if has_pytest_cfg or has_tests_dir:
        _add("Python tests (pytest -q)", "pytest -q")

    # Rust (Cargo.toml in root or web/)
    if os.path.isfile(os.path.join(wd, "Cargo.toml")):
        _add("Rust tests (cargo test)", "cargo test")
        _add("Rust compile check (cargo check)", "cargo check")
    elif os.path.isfile(os.path.join(wd, "web", "Cargo.toml")):
        _add("Rust compile check (cargo check --manifest-path web/Cargo.toml)", "cargo check --manifest-path web/Cargo.toml")

    # Node / JS (vitest / npm test)
    pkg_path = os.path.join(wd, "package.json")
    if os.path.isfile(pkg_path):
        try:
            with open(pkg_path, "r", encoding="utf-8", errors="replace") as f:
                pkg = json.load(f)
            scripts = pkg.get("scripts") if isinstance(pkg, dict) else {}
            deps = {}
            if isinstance(pkg, dict):
                deps.update(pkg.get("dependencies") or {})
                deps.update(pkg.get("devDependencies") or {})
            if "vitest" in deps or any("vitest" in str(v) for v in (scripts or {}).values()):
                _add("Vitest suite (npx vitest run)", "npx vitest run")
            if isinstance(scripts, dict) and scripts.get("test") and "no test specified" not in str(scripts.get("test")):
                _add("Node test script (npm test)", "npm test")
        except Exception:
            pass

    _add("Syntax scan (Python / JSON / TOML)", "__syntax_scan__")
    return checks


def run_verify_command(workdir: str, command: str, timeout: int = 120) -> Dict[str, Any]:
    """Run a verification command (or built-in syntax scan) and return exit code, duration, and output."""
    wd = os.path.abspath(workdir or ".")
    cmd = (command or "").strip() or "syntax-scan"
    t0 = time.perf_counter()

    if cmd.lower() in ("__syntax_scan__", "syntax-scan"):
        scan = scan_project_bugs(wd)
        elapsed = round(time.perf_counter() - t0, 2)
        scanned = scan["scanned_files"]
        err_cnt = scan["error_files"]
        if err_cnt == 0:
            out = f"Syntax scan clean: checked {scanned} Python/JSON/TOML files, 0 errors."
            return {"ok": True, "returncode": 0, "elapsed": elapsed, "command": cmd, "output": out}
        lines = [f"Syntax scan found errors in {err_cnt} of {scanned} files:"]
        for rel_p, errs in list(scan["errors"].items())[:20]:
            lines.append(f"- {rel_p}: {' | '.join(errs)}")
        return {"ok": False, "returncode": 1, "elapsed": elapsed, "command": cmd, "output": "\n".join(lines)}

    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=wd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags,
        )
        elapsed = round(time.perf_counter() - t0, 2)
        combined = "\n".join(part for part in ((proc.stdout or "").strip(), (proc.stderr or "").strip()) if part).strip()
        if not combined:
            combined = f"(command exited with code {proc.returncode})"
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "elapsed": elapsed,
            "command": cmd,
            "output": combined[-8000:],
        }
    except subprocess.TimeoutExpired as exc:
        elapsed = round(time.perf_counter() - t0, 2)
        partial = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return {
            "ok": False,
            "returncode": -1,
            "elapsed": elapsed,
            "command": cmd,
            "output": f"Verification timed out after {timeout}s.\n{partial[-2000:]}".strip(),
        }
    except Exception as exc:
        elapsed = round(time.perf_counter() - t0, 2)
        return {
            "ok": False,
            "returncode": -1,
            "elapsed": elapsed,
            "command": cmd,
            "output": f"Failed to run verification command: {exc}",
        }
