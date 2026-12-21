# CMDAI CODE — Web UI branch

This branch holds **only** the CMDAI CODE web UI: the Rust `cmdai-web` host and
its browser assets.

```text
web/Cargo.toml      Rust manifest
web/src/main.rs     Rust web host + reverse proxy
web/ui/             browser UI (index.html, app.js, editor.js, map.js, styles.css)
```

The CLI (Python terminal app) lives on `main` and `demo`. The web UI is
installed and updated independently — `cmdai update --component web` fetches
this branch and checks out only the `web/` directory, so updating the web UI
never touches the CLI.

Build:

```bash
cargo build --release --manifest-path web/Cargo.toml
```
