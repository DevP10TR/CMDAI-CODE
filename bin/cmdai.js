#!/usr/bin/env node
// npm/npx launcher: runs cmdai.py from this package with the caller's working
// directory and arguments. Status messages go to stderr so that stdout stays
// clean for `cmdai -p ... --output-format json` and `cmdai acp`.

const { spawn, spawnSync } = require('child_process');
const path = require('path');
const fs = require('fs');

const isWin = process.platform === 'win32';
const rootDir = path.resolve(__dirname, '..');
const venvDir = path.join(rootDir, '.venv');
const venvPython = isWin
    ? path.join(venvDir, 'Scripts', 'python.exe')
    : path.join(venvDir, 'bin', 'python');

const VERSION_CHECK = 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)';
const DEPS_CHECK = 'import textual, rich, requests, pydantic, psutil, gguf, fastapi, uvicorn, websockets';

function fail(message) {
    console.error(`[!] ${message}`);
    process.exit(1);
}

// A Python is [executable, ...leading args], because `py` needs `-3`.
function pythonRuns(py, code) {
    const res = spawnSync(py[0], [...py.slice(1), '-c', code], { stdio: 'ignore', windowsHide: true });
    return !res.error && res.status === 0;
}

function runSetup(py, args, what) {
    // Child stdout is sent to our stderr (fd 2).
    const res = spawnSync(py[0], [...py.slice(1), ...args], { stdio: ['ignore', 2, 2] });
    if (res.error || res.status !== 0) {
        fail(`${what} failed${res.error ? `: ${res.error.message}` : ` (exit code ${res.status})`}. Folder: ${rootDir}`);
    }
}

function resolvePython() {
    const venv = [venvPython];
    const venvUsable = fs.existsSync(venvPython) && pythonRuns(venv, VERSION_CHECK);
    if (venvUsable && pythonRuns(venv, DEPS_CHECK)) return venv;

    const candidates = isWin ? [['python'], ['py', '-3']] : [['python3'], ['python']];
    const system = candidates.find((py) => pythonRuns(py, VERSION_CHECK));
    if (system && pythonRuns(system, DEPS_CHECK)) return system;

    if (!venvUsable) {
        if (!system) {
            fail('Python 3.10 or newer is required. Install it from https://www.python.org/downloads/ and make sure it is on PATH.');
        }
        console.error('[>] First run: creating a Python environment...');
        runSetup(system, ['-m', 'venv', venvDir], 'Creating the Python environment');
    }
    console.error('[>] Installing Python dependencies (this can take a few minutes)...');
    runSetup(
        venv,
        ['-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--require-hashes', '-r', path.join(rootDir, 'requirements.lock')],
        'Installing Python dependencies'
    );
    // Voice dictation is optional: some systems have no build of it.
    const voice = spawnSync(
        venvPython,
        ['-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--require-hashes', '-r', path.join(rootDir, 'requirements-voice.lock')],
        { stdio: 'ignore', windowsHide: true }
    );
    if (voice.status !== 0) console.error('[!] Voice dictation is not available on this system. Everything else works.');
    if (isWin) {
        // Bash for the agent's commands; skipped when Git Bash is already there.
        spawnSync(venvPython, [path.join(rootDir, 'cmdai.py'), '--install-bash'], { stdio: ['ignore', 2, 2], windowsHide: true });
    }
    return venv;
}

const python = resolvePython();
const child = spawn(
    python[0],
    [...python.slice(1), path.join(rootDir, 'cmdai.py'), ...process.argv.slice(2)],
    { stdio: 'inherit' }
);

// Ctrl+C belongs to the app: it reaches the child through the terminal, and
// this wrapper must stay alive until the child decides to exit.
process.on('SIGINT', () => {});
process.on('SIGTERM', () => child.kill('SIGTERM'));

child.on('error', (err) => fail(`Could not start Python: ${err.message}`));
child.on('exit', (code) => process.exit(code === null ? 1 : code));
