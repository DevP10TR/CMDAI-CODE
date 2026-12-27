# Contributing to CMDAI CODE

Thank you for taking the time to contribute to CMDAI CODE! I welcome community bug reports, feature suggestions, and pull requests.

Please read through this guide before submitting contributions. It outlines how I manage the project, code quality expectations, and licensing terms.

---

## 1. How it works

You cannot change the project directly, and you do not need to. Instead:

1. You make your own copy of the repository on GitHub (a **fork**).
2. You change the code in your copy.
3. You send me the change as a **Pull Request**. I look at it and decide whether to merge it.

Once merged, your change is part of CMDAI CODE and everyone gets it with the next update.

### Licensing

CMDAI CODE is source-available under its own [LICENSE](LICENSE): everyone may use it for free and change their own copy, nobody may sell it, and changes are published only here. A fork is fine for preparing a Pull Request, but not as a separate version of the program.

By opening a Pull Request you confirm that:
1. **Authorship:** You wrote the code, or you have the right to submit it.
2. **Your rights:** You keep the copyright to your contribution.
3. **License to me:** You give me (**DevP10TR**) the license described in section 3(c) of the [LICENSE](LICENSE). It lets me use and distribute your contribution as part of CMDAI CODE, also under a different license in the future, including commercially.

---

## 2. Getting Started

### Fork and Branch
1. Fork the repository to your own GitHub account.
2. Clone your fork locally:
   ```bash
   git clone https://github.com/<your-username>/CMDAI-CODE.git
   cd CMDAI-CODE
   ```
3. Create a descriptive branch for your work:
   ```bash
   git checkout -b feature/your-feature-name
   # or
   git checkout -b fix/issue-description
   ```

### Local Development Environment
1. Set up a Python virtual environment:
   ```bash
   python -m venv .venv
   ```
2. Activate the virtual environment:
   * **Windows (PowerShell):**
     ```powershell
     .\.venv\Scripts\Activate.ps1
     ```
   * **Windows (CMD):**
     ```cmd
     .\.venv\Scripts\activate.bat
     ```
   * **Linux / macOS:**
     ```bash
     source .venv/bin/activate
     ```
3. Install project dependencies and testing tools:
   ```bash
   pip install --require-hashes -r requirements.lock
   pip install --no-deps -e .
   pip install pytest pytest-asyncio httpx2
   ```
   After changing the dependencies in `pyproject.toml`, regenerate both lock files with the commands at the top of `requirements.lock` and `requirements-voice.lock`.

---

## 3. Development Guidelines & Code Standards

* **Code Style:** Write clean, readable Python code adhering to [PEP 8](https://peps.python.org/pep-0008/).
* **Scope:** Keep Pull Requests small, atomic, and focused on a single bug fix or feature. Large PRs that touch multiple unrelated areas take longer to review and may be rejected.
* **Testing:**
  * Add or update tests in the `tests/` directory for any new logic or bug fixes.
  * Run the test suite before opening a PR to ensure nothing is broken:
    ```bash
    pytest
    ```
* **Security & Cleanliness:**
  * Never commit secrets, personal API tokens, `config.json`, private sessions, or model artifacts.
  * Verify that `.gitignore` is respected before staging files.

---

## 4. Submitting Pull Requests

1. **Open an Issue First:** For non-trivial features or major architectural changes, please open an Issue first so we can discuss the approach before you invest time writing code.
2. **Clear Commit Messages:** Use concise and descriptive commit messages (e.g. `feat: add model selector support` or `fix: resolve crash on missing config`).
3. **Fill Out the PR Template:** Complete all sections of the provided PR template, including the checklist confirming that tests pass and licensing conditions are accepted.
4. **Be Patient During Review:** I review PRs as soon as possible. I may suggest adjustments or ask for additional tests before merging.

Thank you again for helping me improve CMDAI CODE!
