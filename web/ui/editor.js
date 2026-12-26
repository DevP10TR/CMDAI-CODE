/**
 * Files panel: the project's files and a read-only view of one of them.
 * Files are changed by the agent, so there is nothing to edit or save here.
 */

const KEYWORDS = /\b(def|async|await|class|return|import|from|as|if|elif|else|for|while|try|except|catch|finally|with|yield|lambda|pass|break|continue|True|False|None|true|false|null|fn|let|mut|pub|struct|enum|impl|use|mod|match|crate|const|var|function|export|default|interface|type|new|throw)\b/g;
const HASH_COMMENTS = new Set(["py", "pyw", "sh", "toml", "yaml", "yml", "ps1", "rb"]);
const SLASH_COMMENTS = new Set(["rs", "js", "mjs", "ts", "tsx", "jsx", "css", "go", "java", "c", "cpp", "cs"]);
const PLAIN = new Set(["md", "txt", "log", "csv", ""]);

const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function highlightLine(raw, ext) {
  let s = escapeHtml(raw);
  if (!s || PLAIN.has(ext)) return s;
  const start = raw.trimStart();
  if ((HASH_COMMENTS.has(ext) && start.startsWith("#")) || (SLASH_COMMENTS.has(ext) && /^(\/\/|\/\*|\*)/.test(start))) return `<span class="tok-com">${s}</span>`;
  const kept = [];
  const keep = (cls, text) => `\x00${kept.push(`<span class="${cls}">${text}</span>`) - 1}\x01`;
  s = s.replace(/(&quot;.*?&quot;|&#39;.*?&#39;)/g, (m) => keep("tok-str", m));
  s = s.replace(/(^|\s)(@[A-Za-z_][\w.]*)/g, (_, gap, name) => gap + keep("tok-dec", name));
  s = s.replace(KEYWORDS, (m) => keep("tok-kw", m));
  s = s.replace(/\b([A-Za-z_]\w*)(?=\s*\()/g, (m) => keep("tok-fn", m));
  s = s.replace(/(^|[^\w\x00#&])(\d+(?:\.\d+)?)\b/g, (_, before, num) => before + keep("tok-num", num));
  while (/\x00\d+\x01/.test(s)) s = s.replace(/\x00(\d+)\x01/g, (_, i) => kept[Number(i)]);
  return s;
}

export class FileViewer {
  // hooks: { onToast, onShowChanges(path), renderMarkdown(text), fileIcon(name), sessionFiles() }
  constructor(hooks) {
    this.hooks = hooks;
    this.entries = [];
    this.file = null;
    this.asSource = false;
    const el = (id) => document.getElementById(id);
    this.el = { list: el("fv-list"), rows: el("fv-rows"), filter: el("fv-filter"), view: el("fv-view"), back: el("fv-back"), name: el("fv-name"), dir: el("fv-dir"), changes: el("fv-changes"), mode: el("fv-mode"), copy: el("fv-copy") };
    this.el.filter.addEventListener("input", () => this.renderList());
    this.el.back.addEventListener("click", () => this.showList());
    this.el.changes.addEventListener("click", () => this.hooks.onShowChanges(this.file.path));
    this.el.mode.addEventListener("click", () => {
      this.asSource = !this.asSource;
      this.renderFile();
    });
    this.el.copy.addEventListener("click", async () => {
      const ok = await navigator.clipboard.writeText(this.file.content).then(() => true, () => false);
      this.hooks.onToast(ok ? "File copied" : "Couldn't copy this file");
    });
    this.showList();
  }

  renderTree(entries) {
    this.entries = entries.filter((e) => e.kind === "file");
    this.renderList();
  }

  renderList() {
    const q = this.el.filter.value.trim().toLowerCase();
    const row = (path) => {
      const cut = path.lastIndexOf("/");
      const name = path.slice(cut + 1);
      return `<button type="button" class="fv-row" data-path="${escapeHtml(path)}" title="${escapeHtml(path)}">${this.hooks.fileIcon(name)}<span>${escapeHtml(name)}</span><small>${escapeHtml(cut > 0 ? path.slice(0, cut) : "")}</small></button>`;
    };
    const hit = (p) => !q || p.toLowerCase().includes(q);
    const mine = this.hooks.sessionFiles().filter(hit);
    const rest = this.entries.map((e) => e.path).filter((p) => hit(p) && !mine.includes(p));
    const group = (label, paths) => (paths.length ? `<div class="fv-label">${label}</div>${paths.slice(0, 200).map(row).join("")}` : "");
    this.el.rows.innerHTML = group("Written in this chat", mine) + group("Project", rest) || `<div class="fv-label">${q ? "No files match" : "No files in this project"}</div>`;
    this.el.rows.querySelectorAll(".fv-row").forEach((b) => b.addEventListener("click", () => this.openFile(b.dataset.path)));
  }

  showList() {
    this.file = null;
    this.el.list.classList.remove("hidden");
    this.el.view.classList.add("hidden");
    [this.el.back, this.el.changes, this.el.mode, this.el.copy].forEach((b) => b.classList.add("hidden"));
    this.el.name.textContent = "Files";
    this.el.dir.textContent = "";
    this.renderList();
  }

  async openFile(path, line = 0) {
    const resp = await fetch(`/api/editor/file?path=${encodeURIComponent(path)}`).catch(() => null);
    if (!resp?.ok) {
      this.hooks.onToast(resp?.status === 404 ? `${path} no longer exists` : `Couldn't open ${path}`);
      return;
    }
    this.file = await resp.json();
    this.asSource = Boolean(line);
    this.renderFile(line);
  }

  renderFile(line = 0) {
    const { path, name, content, diff } = this.file;
    const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
    const isDoc = ext === "md";
    this.el.list.classList.add("hidden");
    this.el.view.classList.remove("hidden");
    this.el.back.classList.remove("hidden");
    this.el.copy.classList.toggle("hidden", Boolean(this.file.is_binary));
    this.el.name.textContent = name;
    this.el.dir.textContent = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
    const changed = Number(diff?.added || 0) + Number(diff?.removed || 0) > 0;
    this.el.changes.classList.toggle("hidden", !changed);
    if (changed) this.el.changes.innerHTML = `Changes <span class="fc-add">+${diff.added}</span> <span class="fc-del">-${diff.removed}</span>`;
    this.el.mode.classList.toggle("hidden", !isDoc);
    this.el.mode.textContent = this.asSource ? "Preview" : "Source";
    if (isDoc && !this.asSource) {
      this.el.view.innerHTML = `<div class="fv-doc assistant-md">${this.hooks.renderMarkdown(content)}</div>`;
    } else {
      const rows = content.split("\n").map((l, i) => `<div class="fv-line${i + 1 === line ? " hit" : ""}"><i>${i + 1}</i><code>${highlightLine(l.replace(/\r$/, ""), ext) || " "}</code></div>`);
      this.el.view.innerHTML = `<div class="fv-code">${rows.join("")}</div>`;
    }
    this.el.view.scrollTop = 0;
    if (line > 1) this.el.view.querySelector(".fv-line.hit")?.scrollIntoView({ block: "center" });
  }

  applyPreferences({ fontSize = 13, tabSize = 4 } = {}) {
    this.el.view.style.fontSize = `${Math.max(10, Math.min(24, Number(fontSize) || 13))}px`;
    this.el.view.style.tabSize = String(tabSize || 4);
  }
}
