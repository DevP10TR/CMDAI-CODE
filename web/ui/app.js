import { FileViewer } from "/editor.js?v=20261226c";
import { CustomMindMap } from "/map.js?v=20261225c";

function updateHeroTitle() {
  const el = document.querySelector(".hero-title");
  const name = state.scratchNoProject ? "" : document.getElementById("ctx-workdir-label").textContent;
  el.innerHTML = name ? `What should we build in <b>${escapeHtml(name)}</b>?` : "What should we build?";
}

const THEME_META = { light: "#f4f5f7", dark: "#0d1117" };

const DEFAULT_VISIBLE_MODELS = [
  "localllmapi:gemma-4-12B-it-Q4_K_M.gguf",
  "openrouter:deepseek/deepseek-r1:free",
  "openrouter:anthropic/claude-3.7-sonnet",
  "openrouter:google/gemini-2.5-pro-preview",
  "openai:gpt-4o",
  "openai:o3-mini",
  "deepseek:deepseek-reasoner",
];

const MODE_ORDER = ["auto", "code", "plan"];

// Only what steers the main agent. Panels live in Overview, setup in Settings and Models;
// their commands still run when typed in full (see runSlashCommand).
const SLASH_COMMANDS = [
  { cmd: "/new", icon: "sparkles", desc: "Start a fresh conversation" },
  { cmd: "/models", icon: "sparkles", desc: "Switch the model" },
  { cmd: "/mode", icon: "sparkles", desc: "Switch between auto, code and plan" },
  { cmd: "/thinking", icon: "bulb", desc: "Set the thinking level" },
  { cmd: "/todo", icon: "checkbox", desc: "Tasks for this conversation" },
  { cmd: "/loop", icon: "history", desc: "Repeat a prompt on an interval" },
  { cmd: "/summarize", icon: "file-text", desc: "Summarize the conversation to free context" },
  { cmd: "/commit", icon: "git-commit", desc: "Draft a commit message" },
  { cmd: "/add", icon: "checkup", desc: "Pin a file to the context" },
  { cmd: "/drop", icon: "eraser", desc: "Remove pinned files or images" },
  { cmd: "/ctx", icon: "bulb", desc: "See what fills the context" },
];

function getSlashCommandIconHtml(iconKey) {
  const icons = {
    sparkles: `<path d="M12 3l1.8 4.2l4.2 1.8l-4.2 1.8l-1.8 4.2l-1.8 -4.2l-4.2 -1.8l4.2 -1.8z"/><path d="M5 17l.9 2.1l2.1 .9l-2.1 .9l-.9 2.1l-.9 -2.1l-2.1 -.9l2.1 -.9z"/>`,
    "list-check": `<path d="M3.5 5.5l1.5 1.5l2.5 -2.5"/><path d="M3.5 11.5l1.5 1.5l2.5 -2.5"/><path d="M3.5 17.5l1.5 1.5l2.5 -2.5"/><path d="M11 6l9 0"/><path d="M11 12l9 0"/><path d="M11 18l9 0"/>`,
    "git-compare": `<path d="M6 6m-2 0a2 2 0 1 0 4 0a2 2 0 1 0 -4 0"/><path d="M18 18m-2 0a2 2 0 1 0 4 0a2 2 0 1 0 -4 0"/><path d="M11 6h5a2 2 0 0 1 2 2v8"/><path d="M14 9l-3 -3l3 -3"/><path d="M13 18h-5a2 2 0 0 1 -2 -2v-8"/><path d="M10 15l3 3l-3 3"/>`,
    "git-commit": `<path d="M12 12m-3 0a3 3 0 1 0 6 0a3 3 0 1 0 -6 0"/><path d="M12 3l0 6"/><path d="M12 15l0 6"/>`,
    minimize: `<path d="M15 19v-2a2 2 0 0 1 2 -2h2"/><path d="M15 5v2a2 2 0 0 0 2 2h2"/><path d="M5 15h2a2 2 0 0 1 2 2v2"/><path d="M5 9h2a2 2 0 0 0 2 -2v-2"/>`,
    "file-text": `<path d="M14 3v4a1 1 0 0 0 1 1h4"/><path d="M17 21h-10a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2h7l5 5v11a2 2 0 0 1 -2 2z"/><path d="M9 9l1 0"/><path d="M9 13l6 0"/><path d="M9 17l6 0"/>`,
    tool: `<path d="M7 10h3v-3l-3.5 -3.5a6 6 0 0 1 8 8l6 6a2 2 0 0 1 -3 3l-6 -6a6 6 0 0 1 -8 -8l3.5 3.5"/>`,
    bulb: `<path d="M3 12h1m8 -9v1m8 8h1m-15.4 -6.4l.7 .7m12.1 -.7l-.7 .7"/><path d="M9 16a5 5 0 1 1 6 0a3.5 3.5 0 0 0 -1 3a2 2 0 0 1 -4 0a3.5 3.5 0 0 0 -1 -3"/><path d="M9.7 17l4.6 0"/>`,
    checkup: `<path d="M9 5h-2a2 2 0 0 0 -2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2 -2v-12a2 2 0 0 0 -2 -2h-2"/><path d="M9 3m0 2a2 2 0 0 1 2 -2h2a2 2 0 0 1 2 2v0a2 2 0 0 1 -2 2h-2a2 2 0 0 1 -2 -2z"/><path d="M9 14l2 2l4 -4"/>`,
    checkbox: `<path d="M9 11l3 3l8 -8"/><path d="M20 12v6a2 2 0 0 1 -2 2h-12a2 2 0 0 1 -2 -2v-12a2 2 0 0 1 2 -2h9"/>`,
    history: `<path d="M12 8l0 4l2 2"/><path d="M3.05 11a9 9 0 1 1 .5 4m-.5 5v-5h5"/>`,
    eraser: `<path d="M19 20h-10.5l-4.21 -4.3a1 1 0 0 1 0 -1.41l10 -10a1 1 0 0 1 1.41 0l5 5a1 1 0 0 1 0 1.41l-9.2 9.3"/><path d="M18 13.3l-6.3 -6.3"/>`,
  };
  const body = icons[iconKey] || icons.sparkles;
  return `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0;color:var(--text-secondary);">${body}</svg>`;
}

const LOCAL_FIRST_IDS = ["local_gguf", "localllmapi", "ollama", "lmstudio", "vllm"];

const FILE_TYPE_META = {
  py: { color: "#2563eb", label: "py", kind: "code" },
  pyw: { color: "#2563eb", label: "py", kind: "code" },
  js: { color: "#d97706", label: "js", kind: "code" },
  mjs: { color: "#d97706", label: "js", kind: "code" },
  ts: { color: "#1d4ed8", label: "ts", kind: "code" },
  tsx: { color: "#1d4ed8", label: "tsx", kind: "code" },
  rs: { color: "#c2410c", label: "rs", kind: "code" },
  css: { color: "#7c3aed", label: "css", kind: "style" },
  scss: { color: "#7c3aed", label: "scss", kind: "style" },
  html: { color: "#ea580c", label: "html", kind: "markup" },
  htm: { color: "#ea580c", label: "html", kind: "markup" },
  json: { color: "#0d9488", label: "json", kind: "config" },
  toml: { color: "#0d9488", label: "toml", kind: "config" },
  yaml: { color: "#0d9488", label: "yml", kind: "config" },
  yml: { color: "#0d9488", label: "yml", kind: "config" },
  md: { color: "#475569", label: "md", kind: "doc" },
  txt: { color: "#64748b", label: "txt", kind: "doc" },
  png: { color: "#16a34a", label: "img", kind: "image" },
  jpg: { color: "#16a34a", label: "img", kind: "image" },
  jpeg: { color: "#16a34a", label: "img", kind: "image" },
  svg: { color: "#16a34a", label: "svg", kind: "image" },
  sh: { color: "#0f766e", label: "sh", kind: "code" },
  ps1: { color: "#2563eb", label: "ps", kind: "code" },
};

function getFileIconHtml(filename) {
  const name = String(filename || "").split(/[\\/]/).pop() || "";
  const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
  const spec = FILE_TYPE_META[ext] || { color: "#64748b", label: "file", kind: "doc" };

  if (spec.kind === "image") {
    return `<span class="file-type-ico" style="color:${spec.color};" title="${escapeHtml(ext || "image")}"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M15 8h.01"/><path d="M3 6a3 3 0 0 1 3 -3h12a3 3 0 0 1 3 3v12a3 3 0 0 1 -3 3h-12a3 3 0 0 1 -3 -3v-12z"/><path d="M3 16l5 -5c.928 -.893 2.072 -.893 3 0l5 5"/><path d="M14 14l1 -1c.928 -.893 2.072 -.893 3 0l3 3"/></svg></span>`;
  }
  if (spec.kind === "config" || spec.kind === "style") {
    return `<span class="file-type-ico" style="color:${spec.color};" title="${escapeHtml(ext || "file")}"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M7 4a2 2 0 0 0 -2 2v3a2 3 0 0 1 -2 3a2 3 0 0 1 2 3v3a2 2 0 0 0 2 2"/><path d="M17 4a2 2 0 0 1 2 2v3a2 3 0 0 0 2 3a2 3 0 0 0 -2 3v3a2 2 0 0 1 -2 2"/></svg></span>`;
  }
  if (spec.kind === "code" || spec.kind === "markup") {
    return `<span class="file-type-ico" style="color:${spec.color};" title="${escapeHtml(ext || "code")}"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3v4a1 1 0 0 0 1 1h4"/><path d="M17 21h-10a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2h7l5 5v11a2 2 0 0 1 -2 2z"/><path d="M10 13l-1.5 2l1.5 2"/><path d="M14 13l1.5 2l-1.5 2"/></svg></span>`;
  }
  return `<span class="file-type-ico" style="color:${spec.color};" title="${escapeHtml(ext || "document")}"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3v4a1 1 0 0 0 1 1h4"/><path d="M17 21h-10a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2h7l5 5v11a2 2 0 0 1 -2 2z"/><path d="M9 9h1"/><path d="M9 13h6"/><path d="M9 17h6"/></svg></span>`;
}

window.getCmdaiFileIconHtml = getFileIconHtml;

const state = {
  bootstrap: null,
  theme: "light",
  workdir: "",
  activeSessionId: null,
  openTabs: [{ tabId: "tab-init", sessionId: null, title: "New Chat" }],
  activeTabId: "tab-init",
  pinnedFiles: [],
  attachedImages: [],
  treeEntries: [],
  filePaths: [],
  sessions: [],
  workspaces: [],
  expandedWorkspaces: new Set(),
  expandedShowAllWorkspaces: new Set(),
  pinnedSessionIds: new Set(JSON.parse(localStorage.getItem("cmdai_pinned_sessions") || "[]")),
  projectLabels: JSON.parse(localStorage.getItem("cmdai_project_labels") || "{}"),
  recentWorkspaces: JSON.parse(localStorage.getItem("cmdai_recent_workspaces") || "[]"),
  selectedProjectSettingsPath: "",
  skillsCollapsed: false,
  selectedProvider: "localllmapi",
  modalProvider: "localllmapi",
  modelsNav: "show_in_input", // "show_in_input" | "engine" | "provider"
  visibleModels: new Set(JSON.parse(localStorage.getItem("cmdai_visible_models") || JSON.stringify(DEFAULT_VISIBLE_MODELS))),
  activeProvider: "localllmapi",
  activeModel: "",
  mode: "auto",
  modePermissions: JSON.parse(localStorage.getItem("cmdai_mode_permissions") || JSON.stringify({
    auto: { read: "allow", write: "allow", edit: "allow", command: "allow" },
    code: { read: "allow", write: "allow", edit: "allow", command: "ask" },
    plan: { read: "allow", write: "deny", edit: "deny", command: "deny" },
  })),
  reasoningLevel: "medium",
  capabilityCache: new Map(),
isGenerating: false,
  activeAbortController: null,
  turnChanges: [],
  dockChoice: null,
  dockTodos: [],
  turnChangesTurnId: "",
  secondaryView: null,
  openSubapps: [],
  acItems: [],
  acIndex: 0,
  acMode: null,
  acTokenStart: -1,
};

function modelKey(providerId, modelId) {
  return `${providerId}:${modelId}`;
}

function formatCapLabel(s) {
  const raw = String(s || "");
  return raw ? raw.charAt(0).toUpperCase() + raw.slice(1) : "";
}

function renderCapabilityIcons(model) {
  let html = "";
  if (model?.thinking) {
    const lvls = Array.isArray(model.levels) && model.levels.length ? ` (${model.levels.join(" / ")})` : "";
    html += `<span class="cap-icon-badge thinking" title="Thinking / Reasoning${escapeHtml(lvls)}">
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" role="img" aria-label="Reasoning"><path d="M12 5a3 3 0 0 0 -5.9 -.7a3.5 3.5 0 0 0 -2.6 5.2a3.6 3.6 0 0 0 .4 5.6a3.5 3.5 0 0 0 4.4 4.3a2.6 2.6 0 0 0 3.7 -2.4z"/><path d="M12 5a3 3 0 0 1 5.9 -.7a3.5 3.5 0 0 1 2.6 5.2a3.6 3.6 0 0 1 -.4 5.6a3.5 3.5 0 0 1 -4.4 4.3a2.6 2.6 0 0 1 -3.7 -2.4z"/><path d="M8 10a2.5 2.5 0 0 0 4 1"/><path d="M16 10a2.5 2.5 0 0 1 -4 1"/></svg>
    </span>`;
  }
  if (model?.vision) {
    html += `<span class="cap-icon-badge vision" title="Vision (Images &amp; Screenshots)">
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 12a2 2 0 1 0 4 0a2 2 0 0 0 -4 0"/><path d="M21 12c-2.4 4 -5.4 6 -9 6c-3.6 0 -6.6 -2 -9 -6c2.4 -4 5.4 -6 9 -6c3.6 0 6.6 2 9 6"/></svg>
    </span>`;
  }
  return html;
}

/* The mark: two C's, CMDAI CODE, on the CLI's hexagon. The blue one is the
   agent working inside your code. Same paths as assets/logo.svg. */
const LOGO_MARK = `<svg class="logo-mark" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path class="lm-c" pathLength="100" d="M20.6 7L12 2L3.4 7V17L12 22L20.6 17"/><path class="lm-p" pathLength="100" d="M16 10L12 7.7L8.2 9.9V14.1L12 16.3L16 14"/></svg>`;

/* While the agent works, loose dots join into the same mark. The delay keeps
   the motion in step when the element is drawn again. */
function workingMark() {
  const dots = [[20.6, 7], [12, 2], [3.4, 7], [3.4, 17], [12, 22], [20.6, 17]];
  return `<span class="work-mark" style="--at:-${Math.round(performance.now() % 2600)}ms">${LOGO_MARK.replace(
    "</svg>",
    `${dots.map(([x, y], i) => `<circle class="lm-d" style="--dx:${((x - 12) * 0.28).toFixed(1)}px;--dy:${((y - 12) * 0.28).toFixed(1)}px;--i:${i}" cx="${x}" cy="${y}" r="1.6"/>`).join("")}</svg>`
  )}</span>`;
}

function formatElapsed(sec) {
  return sec < 60 ? `${sec}s` : `${Math.floor(sec / 60)}m ${sec % 60}s`;
}

function applyTheme(themeName) {
  const clean = themeName === "dark" ? "dark" : "light";
  state.theme = clean;
  document.documentElement.setAttribute("data-theme", clean);
  const meta = document.getElementById("meta-theme-color");
  if (meta) meta.setAttribute("content", THEME_META[clean]);

  document.querySelectorAll(".ag-theme-card").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.themeChoice === clean);
  });
  if (mindMap.loaded) mindMap.draw();
}

function normalizeMode(raw) {
  const m = String(raw || "code").trim().toLowerCase();
  if (MODE_ORDER.includes(m)) return m;
  if (m === "turbo") return "auto";
  return "code";
}

const TOAST_ICONS = {
  info: '<path d="M12 12m-9 0a9 9 0 1 0 18 0a9 9 0 1 0 -18 0"/><path d="M12 8h.01"/><path d="M11 12h1v4h1"/>',
  ok: '<path d="M12 12m-9 0a9 9 0 1 0 18 0a9 9 0 1 0 -18 0"/><path d="M9 12l2 2l4 -4"/>',
  error: '<path d="M12 12m-9 0a9 9 0 1 0 18 0a9 9 0 1 0 -18 0"/><path d="M12 8v4"/><path d="M12 16h.01"/>',
};

function toast(msg, kind = "") {
  const host = document.getElementById("toast-container");
  if (!host) return;
  const text = String(msg);
  const type = kind || (/fail|couldn't|can't|cannot|error|not found|invalid|unknown/i.test(text) ? "error" : /saved|added|created|removed|approved|copied|enabled|disabled|dropped|pinned|initialized|merged|reverted/i.test(text) ? "ok" : "info");
  // The same notice again only stays longer.
  Array.from(host.children).find((n) => n.dataset.msg === text)?.remove();
  while (host.children.length >= 3) host.firstElementChild.remove();
  const el = document.createElement("div");
  el.className = `toast-msg ${type}`;
  el.dataset.msg = text;
  el.setAttribute("role", type === "error" ? "alert" : "status");
  el.innerHTML = `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${TOAST_ICONS[type]}</svg><span>${escapeHtml(text)}</span><button type="button" aria-label="Dismiss"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6l-12 12"/><path d="M6 6l12 12"/></svg></button>`;
  const close = () => {
    el.classList.add("fade-out");
    setTimeout(() => el.remove(), 180);
  };
  let timer = setTimeout(close, type === "error" ? 6000 : 3500);
  el.addEventListener("mouseenter", () => clearTimeout(timer));
  el.addEventListener("mouseleave", () => (timer = setTimeout(close, 1500)));
  el.querySelector("button").addEventListener("click", (e) => {
    e.stopPropagation();
    close();
  });
  host.appendChild(el);
  // Never cover the message box: sit above it when they would meet.
  const box = document.querySelector("#composer-dock")?.getBoundingClientRect();
  const meets = box?.width && box.right > window.innerWidth - host.offsetWidth - 28;
  host.style.bottom = meets && box.bottom > window.innerHeight - 160 ? `${window.innerHeight - box.top + 12}px` : "";
}

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function cleanMessageContent(raw) {
  let s = String(raw || "");
  s = s.replace(/^\[Active Mode:[^\]]*\]\s*/i, "");
  s = s.replace(/<tool_result\b[^>]*>[\s\S]*?<\/tool_result>/gi, "");
  s = s.replace(/<\|tool_call>[\s\S]*?(?:<tool_call\|>|<\/\|tool_call>|\/>|$)/gi, " ");
  s = s.replace(/\bcall:[a-zA-Z0-9_]+\{[\s\S]*?(?:\}(?:<tool_call\|>|<\/\|tool_call>)?|$)/gi, " ");
  s = s.replace(/\bcall:[a-zA-Z0-9_]*$/gi, " ");
  s = s.replace(/<\|?tool_call\|?>/gi, " ");
  s = s.replace(/<\|channel>thought[\s\S]*?(?:<\|channel>|$)/gi, "");
  s = s.replace(/<\|channel>[^>\n]*>?/gi, "");
  s = s.replace(/<tool(?::[a-zA-Z0-9_]+|[a-z]+)\b[^>]*>[\s\S]*?(?:<\/tool(?::[a-zA-Z0-9_]+|[a-z]+)>|$)/gi, "");
  s = s.replace(/<tool(?::[a-zA-Z0-9_]+|[a-z]+)\b[\s\S]*$/gi, "");
  s = s.replace(/<\/tool(?::[a-zA-Z0-9_]+|[a-z]+)>/gi, "");
  s = s.replace(/<tool:[^\n>]*\/>/gi, "");
  s = s.replace(/<function_calls>[\s\S]*?(?:<\/function_calls>|$)/gi, "");
  s = s.replace(/<invoke\b[^>]*>[\s\S]*?(?:<\/invoke>|$)/gi, "");
  s = s.replace(/<\|?$/g, "");
  // Tidy gaps left by removed tags, but keep line indentation: it is code and nested lists.
  return s.replace(/(\S)[ \t]{2,}(?=\S)/g, "$1 ").trim();
}

const imageUrl = (path) => `/api/image?path=${encodeURIComponent(path)}`;

/* A picture on its own line: ![caption](path). Only files of the project load;
   a web address stays a link, because loading it could send data out. */
function imageFigure(caption, target) {
  const label = caption.trim();
  if (/^(https?:)?\/\//i.test(target)) return `<p><a href="${target}" target="_blank" rel="noopener">${label || target}</a></p>`;
  let path = target.replace(/&lt;|&gt;/g, "").replace(/&quot;/g, '"').replace(/&#0?39;/g, "'").replace(/&amp;/g, "&").replace(/^file:\/{2,3}/i, "");
  try {
    path = decodeURIComponent(path);
  } catch {
    // a plain % in the name
  }
  return `<figure class="md-img">${label ? `<figcaption>${label}</figcaption>` : ""}<img src="${imageUrl(path)}" alt="${label || escapeHtml(path)}" data-path="${escapeHtml(path)}"></figure>`;
}

// Redrawing the text on every word must not load its pictures again.
function setMd(el, md) {
  const loaded = new Map(Array.from(el.querySelectorAll(".md-img img"), (img) => [img.getAttribute("src"), img]));
  el.innerHTML = md ? formatMd(md) : "";
  el.querySelectorAll(".md-img img").forEach((img) => {
    const old = loaded.get(img.getAttribute("src"));
    if (old) img.replaceWith(old);
  });
}

function formatMd(md) {
  const inline = (t) =>
    t
      .split(/(`[^`]+`)/)
      .map((part) =>
        part.length > 2 && part.startsWith("`") && part.endsWith("`")
          ? `<code>${part.slice(1, -1)}</code>`
          : part
              .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
              .replace(/(^|[\s(])\*([^*\s][^*]*)\*(?=[\s).,;:!?]|$)/g, "$1<em>$2</em>")
              .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
      )
      .join("");
  const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));

  // Escaped up front, so every tag below is ours.
  let inCode = false;
  const lines = escapeHtml(md).split("\n").flatMap((line) => {
    if (/^\s*```/.test(line)) inCode = !inCode;
    if (inCode || !line.includes("![") || /[`|]/.test(line)) return [line];
    // A picture inside a sentence or a list gets its own line.
    return line.split(/(!\[[^\]]*\]\((?:[^()]|\([^()]*\))+\))/).filter((part) => part.trim() && !/^\s*([-*+]|\d+[.)])\s*$/.test(part));
  });
  const out = [];
  let para = [];
  const flush = () => {
    if (para.length) out.push(`<p>${para.map(inline).join("<br>")}</p>`);
    para = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const fence = line.match(/^\s*```\s*([\w+#.-]*)/);
    if (fence) {
      flush();
      const code = [];
      while (++i < lines.length && !/^\s*```\s*$/.test(lines[i])) code.push(lines[i]);
      out.push(`<pre${fence[1] ? ` data-lang="${fence[1]}"` : ""}><code>${code.join("\n")}</code></pre>`);
      continue;
    }
    const pic = line.match(/^\s*!\[([^\]]*)\]\((.+)\)\s*$/);
    if (pic) {
      flush();
      out.push(imageFigure(pic[1], pic[2].trim()));
      continue;
    }
    const head = line.match(/^(#{1,6})\s+(.+)$/);
    if (head) {
      flush();
      const lvl = Math.min(head[1].length + 1, 5);
      out.push(`<h${lvl}>${inline(head[2])}</h${lvl}>`);
      continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      flush();
      out.push("<hr>");
      continue;
    }
    if (line.includes("|") && /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$/.test(lines[i + 1] || "")) {
      flush();
      const rows = [];
      const headCells = cells(line);
      i += 2;
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(cells(lines[i++]));
      i--;
      out.push(`<div class="md-table"><table><thead><tr>${headCells.map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${rows
        .map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`)
        .join("")}</tbody></table></div>`);
      continue;
    }
    const isItem = (l) => /^\s*([-*+]|\d+[.)])\s+/.test(l || "");
    if (isItem(line)) {
      flush();
      const items = [];
      while (i < lines.length && (isItem(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && !/^\s*```/.test(lines[i])))) {
        const m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
        if (m) items.push({ depth: Math.min(3, Math.floor(m[1].length / 2)), num: /\d/.test(m[2]) ? parseInt(m[2], 10) : 0, text: m[3] });
        else items[items.length - 1].text += ` ${lines[i].trim()}`;
        i++;
      }
      i--;
      out.push(`<ul class="md-list">${items
        .map((it) => `<li style="--d:${it.depth}" data-mark="${it.num ? `${it.num}.` : "•"}">${inline(it.text)}</li>`)
        .join("")}</ul>`);
      continue;
    }
    if (/^\s*&gt;\s?/.test(line)) {
      flush();
      const quote = [];
      while (i < lines.length && /^\s*&gt;\s?/.test(lines[i])) quote.push(inline(lines[i++].replace(/^\s*&gt;\s?/, "")));
      i--;
      out.push(`<blockquote>${quote.join("<br>")}</blockquote>`);
      continue;
    }
    if (!line.trim()) flush();
    else para.push(line);
  }
  flush();
  return out.join("");
}

function normalizePathKey(p) {
  return String(p || "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
}

function projectDisplayName(ws) {
  const key = normalizePathKey(ws.path);
  return state.projectLabels[key] || ws.name || ws.path.split(/[\\/]/).filter(Boolean).pop() || "Project";
}

function getAllProviders() {
  const list = state.bootstrap?.models_state?.providers || [];
  return [...list].sort((a, b) => {
    const ai = LOCAL_FIRST_IDS.indexOf(a.id);
    const bi = LOCAL_FIRST_IDS.indexOf(b.id);
    if (ai !== -1 || bi !== -1) {
      if (ai === -1) return 1;
      if (bi === -1) return -1;
      return ai - bi;
    }
    if (a.has_key !== b.has_key) return a.has_key ? -1 : 1;
    return a.name.localeCompare(b.name);
  });
}

function findModelMeta(providerId, modelId) {
  const key = `${providerId}:${modelId}`;
  if (state.capabilityCache.has(key)) return state.capabilityCache.get(key);
  const prov = getAllProviders().find((p) => p.id === providerId);
  const found = (prov?.models || []).find((m) => m.id === modelId);
  if (found) return found;
  return {
    id: modelId,
    name: modelId,
    thinking: false,
    vision: false,
    levels: [],
    default_level: "off",
    param_style: "none",
    source: "unknown",
  };
}

async function ensureModelMeta(providerId, modelId) {
  const found = findModelMeta(providerId, modelId);
  if (found && found.source !== "unknown") return found;
  try {
    const resp = await fetch(`/api/capabilities?provider=${encodeURIComponent(providerId)}&model=${encodeURIComponent(modelId)}`);
    if (resp.ok) {
      const cap = await resp.json();
      state.capabilityCache.set(`${providerId}:${modelId}`, cap);
      return cap;
    }
  } catch {
    // non-fatal
  }
  return found;
}

function syncReasoningUI(meta) {
  const m = meta || findModelMeta(state.activeProvider, state.activeModel);
  const thinkBtn = document.getElementById("btn-composer-thinking");
  const thinkLbl = document.getElementById("composer-thinking-label");
  const setReasonSel = document.getElementById("set-reasoning-level");

  const hasThinking = Boolean(m?.thinking && Array.isArray(m.levels) && m.levels.length > 0);
  if (hasThinking) {
    const levels = m.levels;
    if (!levels.includes(state.reasoningLevel)) {
      state.reasoningLevel = levels.includes(m.default_level) ? m.default_level : levels[levels.length - 1];
    }
    if (thinkBtn && thinkLbl) {
      thinkLbl.textContent = formatCapLabel(state.reasoningLevel);
      thinkBtn.classList.remove("hidden");
    }
    if (setReasonSel) {
      setReasonSel.innerHTML = levels.map((lvl) => `<option value="${lvl}">${lvl}</option>`).join("");
      setReasonSel.value = state.reasoningLevel;
    }
  } else {
    if (thinkBtn) thinkBtn.classList.add("hidden");
  }
  syncSideComposer();
}

const MODE_ICONS_SVG = {
  auto: `<path d="M13 3l0 7l6 0l-8 11l0 -7l-6 0l8 -11"/>`,
  code: `<path d="M7 8l-4 4l4 4"/><path d="M17 8l4 4l-4 4"/><path d="M14 4l-4 16"/>`,
  plan: `<path d="M3.5 5.5l1.5 1.5l2.5 -2.5"/><path d="M3.5 11.5l1.5 1.5l2.5 -2.5"/><path d="M3.5 17.5l1.5 1.5l2.5 -2.5"/><path d="M11 6l9 0"/><path d="M11 12l9 0"/><path d="M11 18l9 0"/>`,
};

function updateModeUI() {
  state.mode = normalizeMode(state.mode);
  const lbl = document.getElementById("composer-mode-label");
  const modePill = document.getElementById("btn-cycle-mode");
  const modeIcon = document.getElementById("composer-mode-icon");
  const selMode = document.getElementById("set-agent-mode");
  if (lbl) lbl.textContent = state.mode;
  if (modePill) modePill.dataset.mode = state.mode;
  if (modeIcon) modeIcon.innerHTML = MODE_ICONS_SVG[state.mode] || MODE_ICONS_SVG.auto;
  if (selMode && ["auto", "code", "plan"].includes(state.mode)) {
    setSegValue("set-agent-mode", state.mode);
  }
  document.querySelectorAll(".perm-option").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.permMode === state.mode);
  });
}

let modelSave = Promise.resolve();

// One at a time, so quick clicks are saved in the order they were made.
function saveActiveModelSettings(providerId, modelId) {
  modelSave = modelSave.then(() => postActiveModel(providerId, modelId));
  return modelSave;
}

async function postActiveModel(providerId, modelId) {
  try {
    const resp = await fetch("/api/settings/model", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider: providerId,
        model: modelId,
        mode: state.mode,
        reasoning_level: state.reasoningLevel,
      }),
    });
    if (resp.ok) {
      const data = await resp.json();
      if (state.bootstrap && data.models_state) {
        state.bootstrap.models_state = data.models_state;
      }
    }
  } catch {
    // non-fatal
  }
}

const editor = new FileViewer({
  onToast: toast,
  onShowChanges: (path) => {
    state.reviewSelectedPath = path;
    openSecondaryPanel("review");
  },
  renderMarkdown: formatMd,
  fileIcon: getFileIconHtml,
  sessionFiles: () => sessionFileList().map((f) => f.path),
});

const mindMap = new CustomMindMap({
  onOpenFileAtLine: async (path, line) => {
    await openSecondaryPanel("files");
    await editor.openFile(path, line || 1);
  },
  onPinContext: (path) => togglePinnedFile(path, true),
});

function closeAllComposerPopovers() {
  ctxPinned = false;
  ["popover-add", "popover-context", "popover-workdir", "popover-branch", "popover-tasks", "popover-model", "popover-thinking", "popover-permissions", "popover-side-model", "popover-side-thinking"].forEach((id) => {
    document.getElementById(id)?.classList.add("hidden");
  });
  document.querySelectorAll(".hover-flyout-submenu").forEach((el) => el.classList.add("hidden"));
  document.getElementById("composer-dock")?.classList.remove("ctx-pop-open");
}

function toggleComposerPopover(popoverId, _keepContextStrip = false, forceOpen = null) {
  const el = document.getElementById(popoverId);
  if (!el) return;
  const willOpen = forceOpen !== null ? forceOpen : el.classList.contains("hidden");
  closeAllComposerPopovers();
  if (willOpen) {
    el.classList.remove("hidden");
    if (popoverId === "popover-workdir" || popoverId === "popover-branch" || popoverId === "popover-tasks") {
      document.getElementById("composer-dock")?.classList.add("ctx-pop-open");
    }
  }
}

/* ================= TOPBAR OPEN CHAT TABS ================= */

function getActiveTabObj() {
  return state.openTabs.find((t) => t.tabId === state.activeTabId) || state.openTabs[0];
}

/* One reply runs at a time and it keeps its own chat: `state.running` is
   { tabId, sessionId, card, todos, changes, away }. While another chat is
   shown, `away` holds the messages of the running one. */
function isRunningTab(tab) {
  return Boolean(state.isGenerating && state.running && tab && tab.tabId === state.running.tabId);
}

function putRunningAway() {
  const run = state.running;
  if (!state.isGenerating || !run?.card || run.away) return;
  const take = (id) => {
    const part = document.createDocumentFragment();
    part.append(...document.getElementById(id).childNodes);
    return part;
  };
  run.away = { messages: take("chat-messages"), dots: take("timeline-dots"), files: new Map(state.sessionChanges) };
}

function showRunning() {
  const run = state.running;
  loadSeq += 1; // whatever was still loading is no longer wanted
  state.activeSessionId = run.sessionId;
  if (run.away) {
    const { messages, dots, files } = run.away;
    run.away = null;
    document.getElementById("chat-messages").replaceChildren(messages);
    document.getElementById("timeline-dots").replaceChildren(dots);
    document.getElementById("timeline-rail").classList.toggle("has-items", document.querySelectorAll("#timeline-dots .tl-dot").length > 1);
    hideTimelineTooltip();
    document.getElementById("hero-welcome").classList.add("hidden-hero");
    state.sessionChanges = files;
    renderComposerTodoBar(run.todos);
    renderComposerChangesBar(run.changes);
    if (!run.changes.length) state.turnChanges = [];
    renderSessionCards();
    stickToBottom(true);
  }
  scheduleContextRefresh();
  renderTopbarTabs();
  renderWorkspacesSidebar();
}

function renderTopbarTabs() {
  renderPromptQueue();
  const host = document.getElementById("topbar-chat-tabs");
  if (!host) return;
  host.innerHTML = "";
  state.openTabs.forEach((tab) => {
    const isAct = tab.tabId === state.activeTabId;
    const isStreaming = isRunningTab(tab);
    const btn = document.createElement("div");
    btn.className = `chat-tab${isAct ? " active" : ""}${isStreaming ? " is-streaming" : ""}`;
    btn.setAttribute("role", "tab");
    btn.setAttribute("aria-selected", isAct ? "true" : "false");
    btn.title = tab.title || "New Chat";
    btn.innerHTML = `
      ${isStreaming ? workingMark() : ""}
      <span class="chat-tab-title">${escapeHtml(tab.title || "New Chat")}</span>
      <button class="chat-tab-close" title="Close tab">&times;</button>
    `;

    btn.addEventListener("click", (e) => {
      if (e.target.closest(".chat-tab-close")) return;
      activateChatTab(tab.tabId);
    });

    btn.querySelector(".chat-tab-close").addEventListener("click", (e) => {
      e.stopPropagation();
      closeChatTab(tab.tabId);
    });

    host.appendChild(btn);
  });
}

let opening = Promise.resolve(); // the conversation being opened, with its project

async function activateChatTab(tabId) {
  closeModelsView();
  const tab = state.openTabs.find((t) => t.tabId === tabId);
  if (!tab) return;
  state.activeTabId = tab.tabId;
  if (isRunningTab(tab)) return showRunning();
  if (tab.sessionId) {
    renderTopbarTabs();
    const saved = state.sessions.find((s) => s.id === tab.sessionId);
    // A tab may belong to another project; its messages must go there.
    if (saved && !state.isGenerating) return openOrActivateSessionTab(saved);
    await (opening = loadSession(tab.sessionId));
  } else {
    startNewConversation(false);
  }
}

async function openOrActivateSessionTab(sessionObj) {
  closeModelsView();
  // The conversation doesn't wait for its project: both load at the same time.
  const project = sessionObj.directory && normalizePathKey(sessionObj.directory) !== normalizePathKey(switchingTo || state.workdir)
    ? switchWorkspacePath(sessionObj.directory, false)
    : null;
  const existing = state.openTabs.find((t) => t.sessionId === sessionObj.id);
  if (existing) {
    state.activeTabId = existing.tabId;
    renderTopbarTabs();
    await (opening = Promise.all([loadSession(sessionObj.id), project]));
    return;
  }

  const cur = getActiveTabObj();
  const isBlankUnused = cur && !cur.sessionId && document.querySelectorAll("#chat-messages > *").length === 0;
  if (isBlankUnused) {
    cur.sessionId = sessionObj.id;
    cur.title = sessionObj.title || "Conversation";
    state.activeTabId = cur.tabId;
  } else {
    const newId = `tab-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    state.openTabs.push({ tabId: newId, sessionId: sessionObj.id, title: sessionObj.title || "Conversation" });
    state.activeTabId = newId;
  }
  renderTopbarTabs();
  await (opening = Promise.all([loadSession(sessionObj.id), project]));
}

function closeChatTab(tabId) {
  const idx = state.openTabs.findIndex((t) => t.tabId === tabId);
  if (idx === -1) return;
  state.openTabs.splice(idx, 1);
  if (state.openTabs.length === 0) {
    const fresh = { tabId: `tab-${Date.now()}`, sessionId: null, title: "New Chat" };
    state.openTabs.push(fresh);
    state.activeTabId = fresh.tabId;
    activateChatTab(fresh.tabId);
    return;
  }
  if (state.activeTabId === tabId) {
    const next = state.openTabs[Math.min(idx, state.openTabs.length - 1)];
    state.activeTabId = next.tabId;
    activateChatTab(next.tabId);
  } else {
    renderTopbarTabs();
  }
}

function startNewConversation(forceNewTab = true) {
  closeModelsView();
  const cur = getActiveTabObj();
  const isBlankCurrent = cur && !cur.sessionId && document.querySelectorAll("#chat-messages > *").length === 0;
  if (forceNewTab && !isBlankCurrent) {
    const fresh = { tabId: `tab-${Date.now()}-${Math.random().toString(36).slice(2, 5)}`, sessionId: null, title: "New Chat" };
    state.openTabs.push(fresh);
    state.activeTabId = fresh.tabId;
  }
  putRunningAway();
  state.activeSessionId = null;
  loadSeq += 1; // a conversation still loading must not land in the new chat
  const msgs = document.getElementById("chat-messages");
  if (msgs) msgs.innerHTML = "";
  const tlDots = document.getElementById("timeline-dots");
  if (tlDots) tlDots.innerHTML = "";
  document.getElementById("timeline-rail")?.classList.remove("has-items");
  if (typeof hideTimelineTooltip === "function") hideTimelineTooltip();
state.dockChoice = null;
  if (typeof renderComposerTodoBar === "function") renderComposerTodoBar([]);
  state.turnChanges = [];
  if (typeof hideComposerChangesBar === "function") hideComposerChangesBar();
  scheduleContextRefresh();
  if (typeof clearSessionChanges === "function") clearSessionChanges();
  document.getElementById("hero-welcome")?.classList.remove("hidden-hero");
  updateHeroTitle();
  renderTopbarTabs();
  renderWorkspacesSidebar();
  if (!mobileUI.isMobile) document.getElementById("composer-input")?.focus();
}

/* ================= BOOTSTRAP & CONTEXT ================= */

let bootstrapSeq = 0;

async function refreshBootstrap() {
  const seq = ++bootstrapSeq;
  const resp = await fetch("/api/bootstrap");
  const data = await resp.json();
  if (seq !== bootstrapSeq) return; // a newer one, maybe for another project, is on its way
  state.bootstrap = data;
  try {
    if (localStorage.getItem("cmdai_scratch_no_project") === "1") {
      state.scratchNoProject = true;
      const lbl = document.getElementById("ctx-workdir-label");
      if (lbl) lbl.textContent = "Without Project";
      document.getElementById("ctx-branch-wrap")?.classList.add("hidden");
    }
  } catch {}
  state.workdir = data.workdir || "";
  // A new chat is saved only later; while it works it stays on the list.
  const working = state.isGenerating && (state.sessions || []).find((x) => x.id === state.running?.sessionId);
  state.sessions = data.sessions || [];
  if (working && !state.sessions.some((x) => x.id === working.id)) state.sessions.unshift(working);
  state.workspaces = data.workspaces || [];
  state.activeProvider = data.models_state?.active_provider || state.activeProvider;
  state.activeModel = data.models_state?.active_model || state.activeModel;
  state.selectedProvider = state.activeProvider;
  if (!state.modalProvider) state.modalProvider = state.activeProvider;
  state.mode = normalizeMode(data.general_settings?.mode || data.models_state?.mode || "code");
  state.reasoningLevel = data.general_settings?.reasoning_level || data.models_state?.reasoning_level || "medium";

  if (Array.isArray(data.general_settings?.visible_models)) {
    state.visibleModels = new Set(data.general_settings.visible_models);
    localStorage.setItem("cmdai_visible_models", JSON.stringify(Array.from(state.visibleModels)));
  }
  if (data.general_settings?.theme) {
    applyTheme(data.general_settings.theme);
  }
  if (state.activeProvider && state.activeModel) {
    state.visibleModels.add(modelKey(state.activeProvider, state.activeModel));
  }

  const activeWsKey = normalizePathKey(state.workdir);
  if (activeWsKey && state.expandedWorkspaces.size === 0) {
    state.expandedWorkspaces.add(activeWsKey);
  }

  const curTab = getActiveTabObj();
  if (curTab && state.activeSessionId) {
    const matched = state.sessions.find((s) => s.id === state.activeSessionId);
    if (matched) {
      curTab.sessionId = matched.id;
      curTab.title = matched.title;
    }
  }

  updateHeaderContext();
  updateModeUI();
  updateModelLabels();
  renderTopbarTabs();
  const meta = await ensureModelMeta(state.activeProvider, state.activeModel);
  syncReasoningUI(meta);
  renderWorkspacesSidebar();
  renderOrbitPanels();
  applyGeneralSettingsToModal(data.general_settings || {});
}

function recordRecentWorkspace(wsPath) {
  const key = normalizePathKey(wsPath);
  if (!key) return;
  const filtered = (state.recentWorkspaces || []).filter((p) => normalizePathKey(p) !== key);
  filtered.unshift(wsPath);
  state.recentWorkspaces = filtered.slice(0, 12);
  localStorage.setItem("cmdai_recent_workspaces", JSON.stringify(state.recentWorkspaces));
}

function updateHeaderContext() {
  const wsName = state.workdir.split("/").filter(Boolean).pop() || state.workdir || "Workspace";
  if (state.workdir) recordRecentWorkspace(state.workdir);
  const gitInfo = state.bootstrap?.git;
  const hasGit = Boolean(gitInfo && gitInfo.is_repo);
  const lbl = document.getElementById("ctx-workdir-label");
  if (lbl) lbl.textContent = wsName;
  updateHeroTitle();
  const branchWrap = document.getElementById("ctx-branch-wrap");
  if (branchWrap) branchWrap.classList.toggle("hidden", !hasGit);
  const br = document.getElementById("ctx-branch-label");
  if (br && hasGit) br.textContent = gitInfo.branch || "main";
}

function updateModelLabels() {
  const meta = findModelMeta(state.activeProvider, state.activeModel);
  const el = document.getElementById("composer-model-name");
  if (el) el.textContent = meta?.name || state.activeModel || "Select model";
  scheduleContextRefresh();
  syncSideComposer();
}

function renderWorkspacesSidebar() {
  const pinSection = document.getElementById("pinned-sessions-section");
  const pinList = document.getElementById("pinned-sessions-list");
  const treeHost = document.getElementById("workspaces-tree");
  if (!treeHost) return;

  const pinnedItems = state.sessions.filter((s) => state.pinnedSessionIds.has(s.id));
  if (pinSection && pinList) {
    pinSection.classList.toggle("hidden", pinnedItems.length === 0);
    pinList.innerHTML = "";
    pinnedItems.forEach((s) => pinList.appendChild(createSessionRowEl(s, true)));
  }

  const activeKey = normalizePathKey(state.workdir);
  const grouped = new Map();
  (state.workspaces || []).forEach((w) => {
    grouped.set(normalizePathKey(w.path), { info: w, sessions: [] });
  });
  if (activeKey && !grouped.has(activeKey)) {
    const fallbackName = state.workdir.split("/").filter(Boolean).pop() || "Workspace";
    grouped.set(activeKey, { info: { name: fallbackName, path: state.workdir, active: true }, sessions: [] });
  }

  const hidden = new Set((state.bootstrap?.hidden_workspaces || []).map(normalizePathKey));
  const scratchSessions = [];
  (state.sessions || []).forEach((s) => {
    const rawD = String(s.directory || "").replace(/\\/g, "/").toLowerCase();
    if (s.scratch_no_project || s.dir_name === "Without Project" || s.directory === "__scratch__" || rawD.endsWith("/withoutprojectweb")) {
      scratchSessions.push(s);
      return;
    }
    const rawDir = String(s.directory || "").trim();
    const k = normalizePathKey(rawDir);
    if (!k) {
      scratchSessions.push(s);
      return;
    }
    if (!grouped.has(k)) {
      if (hidden.has(k)) return; // taken off the list
      const folderName = String(s.dir_name || rawDir.replace(/\\/g, "/").split("/").filter(Boolean).pop() || "Workspace");
      grouped.set(k, { info: { name: folderName, path: rawDir.replace(/\\/g, "/"), active: k === activeKey }, sessions: [] });
    }
    grouped.get(k).sessions.push(s);
  });

  treeHost.innerHTML = "";

  // Always show "Without Project" cleanly at the top of the left sidebar
  {
    const isScratchActive = Boolean(state.scratchNoProject);
    const isScratchExpanded = state.expandedWorkspaces.has("__scratch__");
    const sGroupEl = document.createElement("div");
    sGroupEl.className = `ws-group${isScratchExpanded ? " expanded" : ""}`;
    const sHeaderRow = document.createElement("div");
    sHeaderRow.className = `ws-folder-row${isScratchActive ? " active-ws" : ""}`;
    sHeaderRow.innerHTML = `
      <div class="ws-folder-left">
        <svg class="ws-chev" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6l-6 6"/></svg>
        <svg class="ws-folder-ico" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2 -2h14a2 2 0 0 1 2 2v10a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-10z"/><path d="M9 12h6"/></svg>
        <span class="ws-folder-name">Without Project</span>
      </div>
      <button class="ws-add-chat-btn" title="New conversation without project">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5l0 14"/><path d="M5 12l14 0"/></svg>
      </button>
    `;
    sHeaderRow.querySelector(".ws-folder-left").addEventListener("click", () => {
      const nowExpanded = !state.expandedWorkspaces.has("__scratch__");
      if (nowExpanded) state.expandedWorkspaces.add("__scratch__");
      else state.expandedWorkspaces.delete("__scratch__");
      sGroupEl.classList.toggle("expanded", nowExpanded);
    });
    sHeaderRow.querySelector(".ws-add-chat-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      state.expandedWorkspaces.add("__scratch__");
      startScratchWithoutProject();
      renderWorkspacesSidebar();
    });
    sGroupEl.appendChild(sHeaderRow);
    if (scratchSessions.length) {
      const sChildren = document.createElement("div");
      sChildren.className = "ws-sessions-wrap";
      scratchSessions.slice(0, 8).forEach((s) => sChildren.appendChild(createSessionRowEl(s, false)));
      sGroupEl.appendChild(sChildren);
    }
    treeHost.appendChild(sGroupEl);
  }

  for (const [key, group] of grouped.entries()) {
    const ws = group.info;
    const isActiveWs = !state.scratchNoProject && key === activeKey;
    const list = group.sessions;
    const isExpanded = state.expandedWorkspaces.has(key);
    const showAll = state.expandedShowAllWorkspaces.has(key);
    const visible = showAll ? list : list.slice(0, 5);
    const dispName = projectDisplayName(ws);

    const groupEl = document.createElement("div");
    groupEl.className = `ws-group${isExpanded ? " expanded" : ""}`;

    const headerRow = document.createElement("div");
    headerRow.className = `ws-folder-row${isActiveWs ? " active-ws" : ""}`;
    headerRow.innerHTML = `
      <div class="ws-folder-left">
        <svg class="ws-chev" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6l-6 6"/></svg>
        <svg class="ws-folder-ico" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 4h4l3 3h7a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-11a2 2 0 0 1 2 -2"/></svg>
        <span class="ws-folder-name">${escapeHtml(dispName)}</span>
      </div>
      <button class="ws-add-chat-btn" title="New conversation in ${escapeHtml(dispName)}">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5l0 14"/><path d="M5 12l14 0"/></svg>
      </button>
    `;

    headerRow.querySelector(".ws-folder-left").addEventListener("click", () => {
      const nowExpanded = !state.expandedWorkspaces.has(key);
      if (nowExpanded) state.expandedWorkspaces.add(key);
      else state.expandedWorkspaces.delete(key);
      groupEl.classList.toggle("expanded", nowExpanded);
      if (!isActiveWs) switchWorkspacePath(ws.path);
    });

    headerRow.querySelector(".ws-add-chat-btn").addEventListener("click", async (e) => {
      e.stopPropagation();
      if (!isActiveWs) await switchWorkspacePath(ws.path);
      startNewConversation(true);
    });

    const sessionsWrap = document.createElement("div");
    sessionsWrap.className = "ws-sessions-wrap";
    if (!visible.length) {
      sessionsWrap.innerHTML = `<div class="ws-empty-msg">No conversations yet</div>`;
    } else {
      visible.forEach((s) => sessionsWrap.appendChild(createSessionRowEl(s, false)));
      if (list.length > 5) {
        const moreBtn = document.createElement("button");
        moreBtn.className = "ag-see-all-btn";
        moreBtn.textContent = showAll ? "Show less" : `See all (${list.length})`;
        moreBtn.addEventListener("click", () => {
          if (showAll) state.expandedShowAllWorkspaces.delete(key);
          else state.expandedShowAllWorkspaces.add(key);
          renderWorkspacesSidebar();
        });
        sessionsWrap.appendChild(moreBtn);
      }
    }

    groupEl.appendChild(headerRow);
    groupEl.appendChild(sessionsWrap);
    treeHost.appendChild(groupEl);
  }
}

function createSessionRowEl(s, showWsSub = false) {
  const isPinned = state.pinnedSessionIds.has(s.id);
  const isStreaming = Boolean(state.isGenerating && state.running?.sessionId === s.id);
  const row = document.createElement("div");
  row.dataset.sessionId = s.id;
  row.className = `session-item${state.activeSessionId === s.id ? " active" : ""}${isStreaming ? " is-streaming" : ""}`;
  row.innerHTML = `
    <div class="session-main">
      <div class="session-title" style="display:flex;align-items:center;gap:6px;">${isStreaming ? workingMark() : ""}<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(s.title)}</span></div>
      ${showWsSub && s.dir_name ? `<div class="session-sub">${escapeHtml(s.dir_name)}</div>` : ""}
    </div>
    <div class="session-right">
      <span class="session-time">${escapeHtml(s.updated_at || "")}</span>
      <button class="session-action-btn pin${isPinned ? " pinned" : ""}" title="${isPinned ? "Unpin" : "Pin"}">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="${isPinned ? "currentColor" : "none"}" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 17.75l-6.172 3.245l1.179 -6.873l-5 -4.867l6.9 -1l3.086 -6.253l3.086 6.253l6.9 1l-5 4.867l1.179 6.873z"/></svg>
      </button>
      <button class="session-action-btn del" title="Delete conversation">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7l16 0"/><path d="M10 11l0 6"/><path d="M14 11l0 6"/><path d="M5 7l1 12a2 2 0 0 0 2 2h8a2 2 0 0 0 2 -2l1 -12"/><path d="M9 7v-3a1 1 0 0 1 1 -1h4a1 1 0 0 1 1 1v3"/></svg>
      </button>
    </div>
  `;

  row.addEventListener("click", (e) => {
    if (e.target.closest(".session-action-btn")) return;
    openOrActivateSessionTab(s);
  });

  row.querySelector(".pin").addEventListener("click", (e) => {
    e.stopPropagation();
    if (state.pinnedSessionIds.has(s.id)) state.pinnedSessionIds.delete(s.id);
    else state.pinnedSessionIds.add(s.id);
    localStorage.setItem("cmdai_pinned_sessions", JSON.stringify(Array.from(state.pinnedSessionIds)));
    renderWorkspacesSidebar();
  });

  row.querySelector(".del").addEventListener("click", async (e) => {
    e.stopPropagation();
    const resp = await fetch(`/api/sessions/${encodeURIComponent(s.id)}`, { method: "DELETE" });
    if (resp.ok) {
      state.sessions = state.sessions.filter((item) => item.id !== s.id);
      state.pinnedSessionIds.delete(s.id);
      const linkedTab = state.openTabs.find((t) => t.sessionId === s.id);
      if (linkedTab) closeChatTab(linkedTab.tabId);
      else renderWorkspacesSidebar();
      toast("Conversation deleted");
    }
  });

  return row;
}

function formatShortTimestamp(raw) {
  if (raw === null || raw === undefined || raw === "") return "";
  const num = Number(raw);
  if (Number.isFinite(num) && num > 1e9) {
    const ms = num < 1e12 ? num * 1000 : num;
    const d = new Date(ms);
    if (!Number.isNaN(d.getTime())) {
      return `${d.toLocaleDateString([], { month: "short", day: "numeric" })} ${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    }
  }
  const s = String(raw).trim();
  if (/^\d{4}-\d{2}-\d{2}/.test(s)) {
    const d = new Date(s);
    if (!Number.isNaN(d.getTime())) {
      return `${d.toLocaleDateString([], { month: "short", day: "numeric" })} ${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    }
  }
  return s;
}

let loadSeq = 0;
let restoring = false; // drawing a saved conversation: scroll once, at the end

async function loadSession(sessionId) {
  closeModelsView();
  if (state.isGenerating && state.running?.sessionId === sessionId) {
    state.activeTabId = state.running.tabId;
    return showRunning();
  }
  putRunningAway();
  const seq = ++loadSeq;
  state.activeSessionId = sessionId;
  const rows = document.querySelectorAll(".session-item");
  rows.forEach((r) => r.classList.toggle("active", r.dataset.sessionId === sessionId));
  const resp = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}`);
  if (seq !== loadSeq) return; // another conversation was picked meanwhile
  if (!resp.ok) return toast("Could not load conversation");
  const data = await resp.json();
  if (seq !== loadSeq) return;
  restoring = true;
  try {
    drawSession(data);
  } finally {
    restoring = false;
  }
  stickToBottom(true);
  scheduleContextRefresh();
  renderTopbarTabs();
  renderWorkspacesSidebar();
}

function drawSession(data) {
  const msgsHost = document.getElementById("chat-messages");
  msgsHost.innerHTML = "";
  const tlDots = document.getElementById("timeline-dots");
  if (tlDots) tlDots.innerHTML = "";
  document.getElementById("timeline-rail")?.classList.remove("has-items");
  hideTimelineTooltip();
  renderComposerTodoBar(Array.isArray(data.todo_list) ? data.todo_list : []);
  state.turnChanges = [];
  hideComposerChangesBar();
  clearSessionChanges();
  document.getElementById("hero-welcome")?.classList.add("hidden-hero");

  const transcript = Array.isArray(data.transcript) ? data.transcript : [];
  if (transcript.length > 0) {
    let curCard = null;
    const ensureCard = () => {
      if (!curCard) {
        curCard = createAssistantTurnCard(data.model_id || state.activeModel, data.agent_mode || state.mode, false);
      }
      return curCard;
    };
    for (const ev of transcript) {
      if (!ev || typeof ev !== "object") continue;
      if (ev.kind === "user") {
        curCard = null;
        const txt = cleanMessageContent(String(ev.prompt || ev.content || ev.text || ""));
        const imgs = Array.isArray(ev.images) ? ev.images : [];
        const tStr = formatShortTimestamp(ev.time || ev.timestamp || data.updated_at || "");
        if (txt || imgs.length) appendUserBubble(txt, tStr, imgs);
      } else if (ev.kind === "thinking") {
        const th = String(ev.text || ev.content || "");
        if (th.trim()) ensureCard().appendThinking(th);
      } else if (ev.kind === "tool" || ev.kind === "tool_result") {
        const c = ensureCard();
        const tId = `cli_${Math.random().toString(36).slice(2, 7)}`;
        const tName = ev.tool || ev.name || "tool";
        const tArgs = ev.target || ev.args || "";
        const resObj = ev.result || {};
        const ok = ev.ok !== false && ev.success !== false && resObj.success !== false;
        const rawOut = String(resObj.content || resObj.output || resObj.error || ev.preview || ev.content || "").trim();
        const firstLine = rawOut ? rawOut.split("\n")[0].slice(0, 140) : "";
        c.startTool({ id: tId, name: tName, args: tArgs, historical: true });
        c.finishTool({
          id: tId,
          name: tName,
          args: tArgs,
          historical: true,
          ok,
          summary: ev.summary || firstLine || (ok ? "Completed" : "Failed"),
          preview: rawOut,
          result: resObj,
        });
        if (ok && /^(screenshot|shots)$/.test(tName)) {
          (Array.isArray(resObj.captures) ? resObj.captures : [{ path: resObj.path, label: tArgs }]).forEach((shot) => c.addShotCapture({ path: shot.path, label: shot.label || shot.target }));
        }
      } else if (ev.kind === "assistant") {
        const txt = cleanMessageContent(String(ev.text || ev.content || ""));
        if (txt) ensureCard().setDone(txt);
      }
    }
  } else {
    for (const m of data.messages || []) {
      const rawContent = String(m.content || "");
      if (m.role === "user") {
        if (/^\s*<tool_result\b/i.test(rawContent)) continue;
        const cleanedUser = cleanMessageContent(rawContent);
        const imgs = Array.isArray(m.images) ? m.images : [];
        if (cleanedUser || imgs.length) appendUserBubble(cleanedUser, "", imgs);
      } else if (m.role === "assistant") {
        const cleanedAssistant = cleanMessageContent(rawContent);
        if (!cleanedAssistant) continue;
        const card = createAssistantTurnCard(data.model_id || state.activeModel, data.agent_mode || state.mode, false);
        card.setDone(cleanedAssistant);
      }
    }
  }
}

// Resolves when the newest project switch is complete, models and settings included.
let projectReady = Promise.resolve();

let switchSeq = 0;
let switchingTo = ""; // the project a running switch goes to
let lastSwitch = Promise.resolve(); // one at a time, so the server ends on the newest pick

async function switchWorkspacePath(targetPath, createIfMissing = false) {
  const seq = ++switchSeq;
  switchingTo = targetPath;
  const before = lastSwitch;
  let release;
  lastSwitch = new Promise((done) => (release = done));
  await before;
  if (seq !== switchSeq) {
    release();
    return true; // another project was picked meanwhile
  }
  const resp = await fetch("/api/workspace/switch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ workdir: targetPath, create_if_missing: createIfMissing }),
  }).catch((err) => {
    if (seq === switchSeq) switchingTo = "";
    throw err;
  }).finally(release);
  if (!resp.ok) {
    if (seq === switchSeq) switchingTo = "";
    const err = await resp.json().catch(() => ({}));
    toast(err.detail || "Failed to switch project");
    return false;
  }
  state.scratchNoProject = false;
  localStorage.removeItem("cmdai_scratch_no_project");
  const key = normalizePathKey(targetPath);
  if (key) state.expandedWorkspaces.add(key);
  const next = await resp.json();
  if (seq !== switchSeq) return true; // another project was picked meanwhile
  state.workdir = next.workdir;
  switchingTo = "";
  state.workspaces = next.workspaces;
  if (state.bootstrap) state.bootstrap.git = next.git;
  updateHeaderContext();
  renderWorkspacesSidebar();
  editor.showList();
  // The rest (models, settings, checkpoints) can follow; sending waits for it.
  projectReady = refreshBootstrap().catch(() => {});
  refreshTree();
  loadCustomCommands();
  return true;
}

async function refreshTree() {
  try {
    const resp = await fetch("/api/editor/tree?limit=1200");
    if (!resp.ok) return;
    const data = await resp.json();
    state.treeEntries = data.entries || [];
    state.treeWorkdir = state.workdir;
    state.filePaths = state.treeEntries.filter((e) => e.kind === "file").map((e) => e.path);
    editor.renderTree(state.treeEntries);
  } catch {
    // non-fatal
  }
}

function openImageLightbox(src, caption = "") {
  const ov = document.getElementById("img-lightbox-overlay");
  const img = document.getElementById("img-lightbox-preview");
  const cap = document.getElementById("img-lightbox-caption");
  if (!ov || !img || !src) return;
  img.src = src;
  if (cap) cap.textContent = String(caption || "");
  ov.classList.remove("hidden");
}

function closeImageLightbox() {
  const ov = document.getElementById("img-lightbox-overlay");
  const img = document.getElementById("img-lightbox-preview");
  if (ov) ov.classList.add("hidden");
  if (img) img.src = "";
}

function isImageAttachmentFile(file) {
  if (!file) return false;
  if (file.type && /^image\/(png|jpeg|jpg|webp|gif|bmp)/i.test(file.type)) return true;
  const name = String(file.name || "").toLowerCase();
  return /\.(png|jpe?g|webp|gif|bmp)$/i.test(name);
}

function addImageAttachmentFromFile(file, target = null) {
  const list = target || state.attachedImages;
  if (!isImageAttachmentFile(file)) return Promise.resolve(false);
  if ((file.size || 0) > 12 * 1024 * 1024) {
    toast("Image exceeds 12 MB limit");
    return Promise.resolve(false);
  }
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => {
      const rawDataUrl = typeof reader.result === "string" ? reader.result : "";
      if (!rawDataUrl) {
        resolve(false);
        return;
      }
      const cleanName = String(file.name || "").trim() || `pasted-${list.length + 1}.png`;
      const finishAttach = (finalUrl, width = 0, height = 0) => {
        list.push({
          id: `img_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
          name: cleanName,
          dataUrl: finalUrl,
          width,
          height,
          size: file.size || 0,
        });
        if (target) renderSideChips();
        else {
          renderPinnedChips();
          syncChatBottomPadding();
        }
        resolve(true);
      };

      const isGif = /image\/gif/i.test(file.type || "") || /\.gif$/i.test(cleanName);
      const img = new Image();
      img.onload = () => {
        const w = img.naturalWidth || img.width || 0;
        const h = img.naturalHeight || img.height || 0;
        const maxDim = 1568;
        if (!isGif && Math.max(w, h) > maxDim && w > 0 && h > 0) {
          try {
            const scale = maxDim / Math.max(w, h);
            const nw = Math.max(1, Math.round(w * scale));
            const nh = Math.max(1, Math.round(h * scale));
            const canvas = document.createElement("canvas");
            canvas.width = nw;
            canvas.height = nh;
            const ctx = canvas.getContext("2d");
            if (ctx) {
              ctx.drawImage(img, 0, 0, nw, nh);
              const outMime = /image\/png/i.test(file.type || "") ? "image/png" : "image/jpeg";
              const scaledUrl = canvas.toDataURL(outMime, 0.88);
              finishAttach(scaledUrl || rawDataUrl, nw, nh);
              return;
            }
          } catch (_) {
            // fallback to original data URL
          }
        }
        finishAttach(rawDataUrl, w, h);
      };
      img.onerror = () => finishAttach(rawDataUrl, 0, 0);
      img.src = rawDataUrl;
    };
    reader.onerror = () => resolve(false);
    reader.readAsDataURL(file);
  });
}

function renderPinnedChips() {
  const host = document.getElementById("pinned-chips");
  if (!host) return;
  host.innerHTML = "";
  (state.pinnedFiles || []).forEach((p) => {
    const baseName = p.split("/").pop();
    const chip = document.createElement("span");
    chip.className = "pinned-chip";
    chip.title = p;
    chip.innerHTML = `${getFileIconHtml(baseName)}<span>${escapeHtml(baseName)}</span><button type="button" title="Remove">&times;</button>`;
    chip.querySelector("button").addEventListener("click", () => togglePinnedFile(p, false));
    host.appendChild(chip);
  });
  (state.attachedImages || []).forEach((imgObj) => {
    host.appendChild(
      buildImageChip(imgObj, () => {
        state.attachedImages = (state.attachedImages || []).filter((x) => x.id !== imgObj.id);
        renderPinnedChips();
        syncChatBottomPadding();
      })
    );
  });
}

function buildImageChip(imgObj, onRemove) {
  const chip = document.createElement("span");
  chip.className = "pinned-chip image-chip";
  chip.title = imgObj.name || "Attached image";
  const dims = imgObj.width && imgObj.height ? `${imgObj.width}×${imgObj.height}` : "";
  chip.innerHTML = `
    <img class="pinned-chip-thumb" src="${escapeHtml(imgObj.dataUrl)}" alt="${escapeHtml(imgObj.name || "image")}" />
    <span class="pinned-chip-name">${escapeHtml(imgObj.name || "image.png")}</span>
    ${dims ? `<span class="pinned-chip-meta">${escapeHtml(dims)}</span>` : ""}
    <button type="button" title="Remove">&times;</button>
  `;
  chip.querySelector(".pinned-chip-thumb").addEventListener("click", () => openImageLightbox(imgObj.dataUrl, imgObj.name || "Attached image"));
  chip.querySelector("button").addEventListener("click", (e) => {
    e.stopPropagation();
    onRemove();
  });
  return chip;
}

function togglePinnedFile(path, forcePin = null) {
  if (path) {
    const idx = state.pinnedFiles.indexOf(path);
    const add = forcePin !== null ? forcePin : idx === -1;
    if (add && idx === -1) state.pinnedFiles.push(path);
    else if (!add && idx !== -1) state.pinnedFiles.splice(idx, 1);
  }
  renderPinnedChips();
  syncChatBottomPadding();
}

async function loadCheckpointsOverlay() {
  const countEl = document.getElementById("orbit-cp-count");
  const listEl = document.getElementById("orbit-checkpoints-list");
  if (!listEl) return;
  listEl.innerHTML = `<div class="mx-empty">Loading checkpoints...</div>`;
  try {
    const resp = await fetch("/api/checkpoints/list");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const cps = data.checkpoints || [];
    if (countEl) countEl.textContent = String(cps.length);
    if (!cps.length) {
      listEl.innerHTML = `<div class="mx-empty">No checkpoints yet. Create one before a risky change.</div>`;
      return;
    }
    listEl.innerHTML = "";
    cps.forEach((c) => {
      const fc = Array.isArray(c.files_changed) ? c.files_changed.length : Number(c.files_changed || 0);
      const statsStr = c.stats && typeof c.stats === "object"
        ? `+${c.stats.added || 0}/-${c.stats.removed || 0}`
        : (c.stats ? String(c.stats) : "");
      const row = document.createElement("div");
      row.className = "cp-row";
      row.innerHTML = `
        <div class="cp-meta">
          <div class="cp-title">${escapeHtml(c.prompt || c.id)}</div>
          <div class="cp-sub">${escapeHtml([c.timestamp, `${fc} file${fc === 1 ? "" : "s"}`, statsStr].filter(Boolean).join(" · "))}</div>
        </div>
        ${c.is_active ? `<span class="mx-inuse">Current</span>` : ""}
        <button class="ed-action-btn compact btn-cp-restore" type="button">Restore</button>
      `;
      row.querySelector(".btn-cp-restore")?.addEventListener("click", async () => {
        if (!window.confirm(`Restore files to "${c.prompt || c.id}"? Changes made since then are overwritten.`)) return;
        const res = await fetch("/api/checkpoints/restore", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ checkpoint_id: c.id }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          return toast(err.detail || "Restore failed");
        }
        toast(`Restored checkpoint ${c.id}`);
        await loadCheckpointsOverlay();
        await refreshTree();
      });
      listEl.appendChild(row);
    });
  } catch (err) {
    listEl.innerHTML = `<div class="orbit-card" style="color:var(--accent-red);">${escapeHtml(err.message)}</div>`;
  }
}

async function loadCliSyncOverlay() {
  const pathInp = document.getElementById("sync-cli-path-input");
  const sumEl = document.getElementById("sync-summary-row");
  const listEl = document.getElementById("sync-diff-list");
  if (!listEl) return;
  if (pathInp && !pathInp.value.trim() && state.bootstrap?.general_settings?.cli_repo_path) {
    pathInp.value = state.bootstrap.general_settings.cli_repo_path;
  }
  const cliRoot = (pathInp?.value || "").trim();
  if (sumEl) sumEl.textContent = "Scanning shared core modules...";
  listEl.innerHTML = `<div class="orbit-card" style="color:var(--text-muted);">Scanning CLI repository...</div>`;
  try {
    const qs = cliRoot ? `?cli_root=${encodeURIComponent(cliRoot)}` : "";
    const resp = await fetch(`/api/sync/cli_diff${qs}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    if (!data.cli_found) {
      if (sumEl) sumEl.textContent = `CLI repository not found at: ${data.cli_root}`;
      listEl.innerHTML = `<div class="orbit-card" style="color:var(--accent-red);">Directory not found. Set your CMDAI CODE path above and click Scan Diff.</div>`;
      return;
    }
    const diffs = data.modified_files || [];
    if (sumEl) {
      sumEl.textContent = `${data.synced_count || 0}/${data.total_shared_files || 0} shared core files identical · ${diffs.length} pending changes from CLI (${data.cli_root})`;
    }
    if (!diffs.length) {
      listEl.innerHTML = `<div class="orbit-card" style="color:var(--text-secondary);">Desktop core modules match CMDAI CODE CLI (${data.total_shared_files || 0} files synced). Desktop UI stays isolated.</div>`;
      return;
    }
    listEl.innerHTML = "";
    diffs.forEach((item) => {
      const row = document.createElement("div");
      row.className = "sync-row";
      row.innerHTML = `
        <div class="sync-meta">
          <div class="sync-title">${escapeHtml(item.path)}</div>
          <div class="sync-sub">${item.status === "new_from_cli" ? "New module in CLI" : "Modified in CLI"} · ${Number(item.size || 0)} bytes</div>
        </div>
        <div style="display:flex;align-items:center;gap:8px;flex-shrink:0;">
          <span class="sync-badge differs">${escapeHtml(item.status === "new_from_cli" ? "NEW" : "MODIFIED")}</span>
          <button class="ed-action-btn compact" data-sync-path="${escapeHtml(item.path)}">Port to Desktop</button>
        </div>
      `;
      row.querySelector("button").addEventListener("click", async () => {
        const res = await fetch("/api/sync/cli_transfer", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ cli_root: cliRoot, paths: [item.path] }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          return toast(err.detail || "Transfer failed");
        }
        toast(`Ported ${item.path} to Desktop`);
        await loadCliSyncOverlay();
        await refreshBootstrap();
      });
      listEl.appendChild(row);
    });
  } catch (err) {
    if (sumEl) sumEl.textContent = `Sync scan failed: ${err.message}`;
    listEl.innerHTML = `<div class="orbit-card" style="color:var(--accent-red);">${escapeHtml(err.message)}</div>`;
  }
}

/* Unified diff of one file, with the line number each row has in the new (or, for removals, old) file. */
function formatDiffHtml(diffText) {
  let oldNo = 0;
  let newNo = 0;
  let started = false;
  const rows = [];
  const row = (cls, no, text) => rows.push(`<div class="dl ${cls}"><span>${no}</span><span>${escapeHtml(text)}</span></div>`);
  String(diffText || "").replace(/\n$/, "").split("\n").forEach((line) => {
    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/);
    if (hunk) {
      oldNo = Number(hunk[1]);
      newNo = Number(hunk[2]);
      if (started || hunk[3].trim()) row("gap", "⋯", hunk[3].trim());
      started = true;
    } else if (line.startsWith("diff --git")) started = false;
    else if (!started) return;
    else if (line.startsWith("+")) row("add", newNo++, line.slice(1));
    else if (line.startsWith("-")) row("del", oldNo++, line.slice(1));
    else if (line.startsWith(" ") || line === "") {
      row("", newNo++, line.slice(1));
      oldNo++;
    }
  });
  return rows.length ? rows.join("") : `<div class="mx-empty">No text changes to show. The file may be new and not staged yet, or binary.</div>`;
}

function clearSessionChanges() {
  if (state.sessionChanges instanceof Map) state.sessionChanges.clear();
  else state.sessionChanges = new Map();
  renderSessionCards();
}

function renderReviewFile(host, file, open) {
  const slash = file.path.lastIndexOf("/");
  const el = document.createElement("div");
  el.className = "review-file";
  const stat = file.added !== undefined
    ? `<b>+${file.added || 0}</b><s>-${file.removed || 0}</s>`
    : escapeHtml({ mod: "Modified", add: "Added", new: "New", del: "Deleted", ren: "Renamed" }[file.status] || file.status || "");
  el.innerHTML = `
    <div class="review-file-head">
      <button type="button" class="review-file-toggle" aria-expanded="false" title="${escapeHtml(file.path)}">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6l-6 6"/></svg>
        <span class="review-file-name">${escapeHtml(file.path.slice(slash + 1))} <i>${escapeHtml(slash > 0 ? file.path.slice(0, slash) : "")}</i></span>
        <span class="review-file-stat">${stat}</span>
      </button>
      <span class="review-file-actions">
        <button type="button" class="ed-action-btn compact" data-act="edit">Open</button>
        ${file.git ? `<button type="button" class="ed-action-btn compact" data-act="stage">Stage</button><button type="button" class="ed-action-btn compact danger-soft" data-act="discard">Discard</button>` : ""}
      </span>
    </div>`;
  const toggle = async (show) => {
    el.classList.toggle("open", show);
    el.querySelector(".review-file-toggle").setAttribute("aria-expanded", String(show));
    el.querySelector(".review-file-diff")?.remove();
    if (!show) return;
    state.reviewSelectedPath = file.path;
    const body = document.createElement("div");
    body.className = "review-file-diff";
    body.innerHTML = `<div class="mx-empty">Loading...</div>`;
    el.appendChild(body);
    let diff = file.unified || "";
    if (!diff && file.git) {
      try {
        const r = await fetch(`/api/git/diff?file_path=${encodeURIComponent(file.path)}`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        diff = (await r.json()).diff || "";
      } catch (err) {
        body.innerHTML = `<div class="mx-empty">Couldn't load the diff: ${escapeHtml(err.message)}</div>`;
        return;
      }
    }
    body.innerHTML = formatDiffHtml(diff);
  };
  el.querySelector(".review-file-toggle").addEventListener("click", () => toggle(!el.classList.contains("open")));
  el.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", () => reviewFileAction(b.dataset.act, file.path)));
  host.appendChild(el);
  if (open) toggle(true);
}

async function reviewFileAction(act, path) {
  if (act === "edit") {
    await openSecondaryPanel("files");
    await editor.openFile(path);
    return;
  }
  if (act === "discard" && !window.confirm(`Discard all uncommitted changes in "${path}"?`)) return;
  try {
    const resp = await fetch(`/api/git/${act}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file_path: path }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) return toast(data.detail || `Couldn't ${act} the file`);
    toast(act === "stage" ? (path ? `Staged ${path}` : "Staged all changes") : `Discarded changes in ${path}`);
    await loadReviewSubApp(act === "stage" ? path : "");
    if (act === "discard") await refreshTree();
  } catch (err) {
    toast(`Couldn't ${act}: ${err.message}`);
  }
}

async function loadReviewSubApp(selectedPath = "") {
  const metaEl = document.getElementById("review-git-meta");
  const host = document.getElementById("review-files-list");
  if (!host) return;
  const session = state.sessionChanges instanceof Map ? Array.from(state.sessionChanges.values()) : [];
  let files = [];
  let meta = "";
  let empty = "No changes.";
  try {
    const resp = await fetch(`/api/git/diff${selectedPath ? `?file_path=${encodeURIComponent(selectedPath)}` : ""}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    if (data.is_repo) {
      files = (data.changed || []).map((c) => ({ ...c, git: true }));
      meta = `${data.branch || "main"} · ${files.length} file${files.length === 1 ? "" : "s"}`;
    } else {
      meta = "Not a git repository";
      empty = "This project has no git repository. Create one from the branch menu above the message box.";
    }
  } catch (err) {
    empty = `Couldn't load changes: ${err.message}`;
  }
  if (!files.length && session.length) {
    files = session;
    meta = `This session · ${files.length} file${files.length === 1 ? "" : "s"}`;
  }
  if (metaEl) metaEl.textContent = meta;
  host.innerHTML = files.length ? "" : `<div class="mx-empty">${escapeHtml(empty)}</div>`;
  const openPath = files.some((f) => f.path === selectedPath) ? selectedPath : files[0]?.path;
  files.forEach((f) => renderReviewFile(host, f, f.path === openPath));
}

const ptyTerm = {
  term: null,
  fitAddon: null,
  es: null,
  connected: false,
  fallbackMode: false,
  resizeObserver: null,
  themeObserver: null,
  inputBuf: "",
  inputTimer: null,
  resizeTimer: null,

  getTheme() {
    const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg-stage").trim();
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    if (isDark) {
      return {
        background: bg,
        foreground: "#e4e4e7",
        cursor: "#e4e4e7",
        cursorAccent: bg,
        selectionBackground: "rgba(96, 165, 250, 0.28)",
        black: "#18181b",
        red: "#f87171",
        green: "#4ade80",
        yellow: "#facc15",
        blue: "#60a5fa",
        magenta: "#c084fc",
        cyan: "#22d3ee",
        white: "#e4e4e7",
        brightBlack: "#71717a",
        brightRed: "#fca5a5",
        brightGreen: "#86efac",
        brightYellow: "#fde047",
        brightBlue: "#93c5fd",
        brightMagenta: "#d8b4fe",
        brightCyan: "#67e8f9",
        brightWhite: "#fafafa",
      };
    }
    return {
      background: bg,
      foreground: "#1e1e1e",
      cursor: "#18181b",
      cursorAccent: bg,
      selectionBackground: "rgba(37, 99, 235, 0.20)",
      black: "#18181b",
      red: "#c50f1f",
      green: "#13a10e",
      yellow: "#c19c00",
      blue: "#0037da",
      magenta: "#881798",
      cyan: "#3a96dd",
      white: "#52525b",
      brightBlack: "#767676",
      brightRed: "#e74856",
      brightGreen: "#16c60c",
      brightYellow: "#b58900",
      brightBlue: "#3b78ff",
      brightMagenta: "#b4009e",
      brightCyan: "#0891b2",
      brightWhite: "#1e1e1e",
    };
  },

  setStatus(st) {
    const pill = document.getElementById("pty-status-pill");
    const txt = document.getElementById("pty-status-text");
    if (!pill || !txt) return;
    pill.classList.remove("connected", "exited");
    if (st && st.running) {
      pill.classList.add("connected");
      const sh = String(st.shell || "shell").split(/[\\/]/).pop().replace(/\.exe$/i, "");
      txt.textContent = { powershell: "PowerShell", pwsh: "PowerShell", cmd: "Command Prompt" }[sh.toLowerCase()] || sh;
    } else if (st && st.running === false) {
      pill.classList.add("exited");
      txt.textContent = "Exited";
    } else {
      txt.textContent = "Connecting...";
    }
  },

  stripAnsi(s) {
    return String(s || "").replace(/\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "");
  },

  writeToView(chunk) {
    if (!chunk) return;
    if (this.term && !this.fallbackMode) {
      this.term.write(chunk);
    } else {
      const out = document.getElementById("subapp-terminal-output");
      if (out) {
        out.textContent += this.stripAnsi(chunk);
        if (out.textContent.length > 80000) {
          out.textContent = out.textContent.slice(-60000);
        }
        out.scrollTop = out.scrollHeight;
      }
    }
  },

  queueInput(data) {
    if (!data) return;
    this.inputBuf += data;
    if (this.inputTimer) return;
    this.inputTimer = setTimeout(() => {
      const payload = this.inputBuf;
      this.inputBuf = "";
      this.inputTimer = null;
      this.sendInputNow(payload);
    }, 12);
  },

  async sendInputNow(data) {
    if (!data) return;
    const cols = this.term?.cols || 100;
    const rows = this.term?.rows || 28;
    try {
      await fetch("/api/terminal/input", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ data, cols, rows }),
      });
    } catch (_) {}
  },

  fitAndResize() {
    if (!this.term || !this.fitAddon || this.fallbackMode) return;
    const host = document.getElementById("pty-terminal-host");
    if (!host || host.offsetWidth < 40 || host.offsetHeight < 40) return;
    try {
      this.fitAddon.fit();
    } catch (_) {
      return;
    }
    const cols = this.term.cols || 100;
    const rows = this.term.rows || 28;
    clearTimeout(this.resizeTimer);
    this.resizeTimer = setTimeout(() => {
      fetch("/api/terminal/resize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cols, rows }),
      }).catch(() => {});
    }, 90);
  },

  ensureTerminalUI() {
    const host = document.getElementById("pty-terminal-host");
    const fb = document.getElementById("pty-fallback-wrap");
    if (!host) return;

    if (this.term) {
      this.term.options.theme = this.getTheme();
      setTimeout(() => {
        this.fitAndResize();
        this.term?.focus();
      }, 30);
      return;
    }

    const XTermCtor = window.Terminal;
    const FitCtor = window.FitAddon?.FitAddon || window.FitAddon;
    if (typeof XTermCtor === "function") {
      this.fallbackMode = false;
      host.classList.remove("hidden");
      fb?.classList.add("hidden");
      const isMob = document.documentElement.classList.contains("is-mobile");
      this.term = new XTermCtor({
        cursorBlink: true,
        fontFamily: 'ui-monospace, "Cascadia Code", "JetBrains Mono", Consolas, Menlo, monospace',
        fontSize: isMob ? 11.5 : 13,
        lineHeight: 1.32,
        scrollback: 5000,
        convertEol: false,
        theme: this.getTheme(),
      });
      if (typeof FitCtor === "function") {
        this.fitAddon = new FitCtor();
        this.term.loadAddon(this.fitAddon);
      }
      this.term.open(host);
      this.term.onData((data) => this.queueInput(data));

      if (typeof ResizeObserver !== "undefined") {
        this.resizeObserver = new ResizeObserver(() => this.fitAndResize());
        this.resizeObserver.observe(host);
      }
      if (!this.themeObserver) {
        this.themeObserver = new MutationObserver(() => {
          if (this.term) this.term.options.theme = this.getTheme();
        });
        this.themeObserver.observe(document.documentElement, {
          attributes: true,
          attributeFilter: ["data-theme"],
        });
      }
      setTimeout(() => {
        this.fitAndResize();
        this.term?.focus();
      }, 40);
    } else {
      // Offline / CDN-blocked fallback: still talks to the real persistent PTY
      this.fallbackMode = true;
      host.classList.add("hidden");
      fb?.classList.remove("hidden");
      setTimeout(() => document.getElementById("subapp-terminal-input")?.focus(), 40);
    }
  },

  connect() {
    this.ensureTerminalUI();
    if (this.es && this.es.readyState !== EventSource.CLOSED) {
      return;
    }
    const cols = this.term?.cols || 100;
    const rows = this.term?.rows || 28;
    const es = new EventSource(`/api/terminal/stream?cols=${cols}&rows=${rows}`);
    this.es = es;

    es.addEventListener("init", (ev) => {
      try {
        const msg = JSON.parse(ev.data || "{}");
        this.connected = true;
        this.setStatus(msg.state);
        if (this.term && !this.fallbackMode) {
          this.term.reset();
        } else {
          const out = document.getElementById("subapp-terminal-output");
          if (out) out.textContent = "";
        }
        if (msg.buffer) {
          this.writeToView(msg.buffer);
        }
        setTimeout(() => {
          this.fitAndResize();
          this.term?.focus();
        }, 40);
      } catch (_) {}
    });

    es.addEventListener("data", (ev) => {
      try {
        const msg = JSON.parse(ev.data || "{}");
        if (msg.chunk) this.writeToView(msg.chunk);
      } catch (_) {}
    });

    es.addEventListener("state", (ev) => {
      try {
        const st = JSON.parse(ev.data || "{}");
        this.setStatus(st);
      } catch (_) {}
    });

    es.onerror = () => {
      this.connected = false;
      this.setStatus(null);
    };
  },

  async restart() {
    const cols = this.term?.cols || 100;
    const rows = this.term?.rows || 28;
    if (this.term && !this.fallbackMode) this.term.reset();
    else {
      const out = document.getElementById("subapp-terminal-output");
      if (out) out.textContent = "";
    }
    try {
      const resp = await fetch("/api/terminal/restart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cols, rows }),
      });
      const st = await resp.json().catch(() => ({}));
      this.setStatus(st);
      if (!this.es || this.es.readyState === EventSource.CLOSED) {
        this.connect();
      }
      this.term?.focus();
    } catch (err) {
      toast(`Restart failed: ${err.message}`);
    }
  },

  clear() {
    if (this.term && !this.fallbackMode) {
      this.term.clear();
      this.sendInputNow("\x0c");
      this.term.focus();
    } else {
      const out = document.getElementById("subapp-terminal-output");
      if (out) out.textContent = "";
    }
  },

  ctrlC() {
    this.sendInputNow("\x03");
    this.term?.focus();
  },
};

const mobileUI = {
  isMobile: false,
  drawerOpen: false,

  detect() {
    const narrow = window.matchMedia("(max-width: 820px)").matches;
    const coarseTouch =
      window.matchMedia("(pointer: coarse)").matches && window.innerWidth <= 920;
    const uaMobile =
      /Android|iPhone|iPad|iPod|Mobile|webOS|BlackBerry|IEMobile|Opera Mini/i.test(
        navigator.userAgent || ""
      ) && window.innerWidth <= 920;
    const next = Boolean(narrow || coarseTouch || uaMobile);
    const changed = next !== this.isMobile;
    this.isMobile = next;

    const root = document.documentElement;
    root.classList.toggle("is-mobile", next);
    root.setAttribute("data-device", next ? "mobile" : "desktop");

    if (!next && this.drawerOpen) {
      this.closeDrawer();
    }
    if (changed && ptyTerm.term) {
      ptyTerm.term.options.fontSize = next ? 11.5 : 13;
      setTimeout(() => ptyTerm.fitAndResize(), 60);
    }
    return next;
  },

  syncViewport() {
    const vv = window.visualViewport;
    if (!vv) return;
    const h = Math.round(vv.height);
    document.documentElement.style.setProperty("--vv-height", `${h}px`);
    const kbdOpen = this.isMobile && window.innerHeight - vv.height > 140;
    document.documentElement.classList.toggle("keyboard-open", kbdOpen);
    if (state.secondaryView === "terminal") {
      setTimeout(() => ptyTerm.fitAndResize(), 80);
    }
  },

  openDrawer() {
    if (!this.isMobile) return;
    this.drawerOpen = true;
    document.getElementById("left-sidebar")?.classList.add("mobile-open");
    document.getElementById("mobile-sidebar-backdrop")?.classList.add("visible");
  },

  closeDrawer() {
    this.drawerOpen = false;
    document.getElementById("left-sidebar")?.classList.remove("mobile-open");
    document.getElementById("mobile-sidebar-backdrop")?.classList.remove("visible");
  },

  toggleDrawer() {
    if (this.drawerOpen) this.closeDrawer();
    else this.openDrawer();
  },

  syncNav() {
    const nav = document.getElementById("mobile-bottom-nav");
    if (!nav) return;
    const modelsOpen = document.getElementById("view-models")?.classList.contains("active");
    let activeKey = "chat";
    if (modelsOpen) activeKey = "models";
    else if (state.secondaryView) activeKey = state.secondaryView;
    nav.querySelectorAll(".mob-nav-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mobNav === activeKey);
    });
  },

  init() {
    this.detect();
    this.syncViewport();
    this.syncNav();

    window.addEventListener("resize", () => {
      this.detect();
      this.syncViewport();
    });
    window.addEventListener("orientationchange", () => {
      setTimeout(() => {
        this.detect();
        this.syncViewport();
      }, 120);
    });
    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", () => this.syncViewport());
    }

    document.getElementById("btn-mobile-menu")?.addEventListener("click", (e) => {
      e.stopPropagation();
      this.toggleDrawer();
    });
    document.getElementById("mobile-sidebar-backdrop")?.addEventListener("click", () => {
      this.closeDrawer();
    });

    // Settings mobile slide-over category drawer
    const closeSettingsDrawer = () => {
      document.getElementById("settings-modal-sidebar")?.classList.remove("mobile-open");
      document.getElementById("settings-mobile-backdrop")?.classList.remove("visible");
    };
    document.getElementById("btn-settings-mobile-menu")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const sb = document.getElementById("settings-modal-sidebar");
      const bd = document.getElementById("settings-mobile-backdrop");
      const open = sb?.classList.toggle("mobile-open");
      bd?.classList.toggle("visible", Boolean(open));
    });
    document.getElementById("settings-mobile-backdrop")?.addEventListener("click", closeSettingsDrawer);
    document.getElementById("settings-modal-sidebar")?.addEventListener("click", (e) => {
      if (!this.isMobile) return;
      if (e.target.closest(".ag-sb-item, .ag-sb-add-proj-btn")) {
        closeSettingsDrawer();
      }
    });
    document.getElementById("btn-close-settings")?.addEventListener("click", closeSettingsDrawer);
    document.getElementById("btn-settings-cancel")?.addEventListener("click", closeSettingsDrawer);
    // Auto-close drawer on mobile when picking a session, new chat, models, or settings
    document.getElementById("left-sidebar")?.addEventListener("click", (e) => {
      if (!this.isMobile || !this.drawerOpen) return;
      if (
        e.target.closest(
          ".sb-session-item, .sb-new-conv-btn, #btn-nav-models, #btn-nav-projects, #btn-nav-automations, #btn-sidebar-settings, #btn-toggle-sidebar"
        )
      ) {
        this.closeDrawer();
      }
    });

    // Bottom navigation bar
    document.querySelectorAll("#mobile-bottom-nav .mob-nav-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const target = btn.dataset.mobNav || "chat";
        this.closeDrawer();
        if (target === "chat") {
          closeModelsView();
          closeSecondaryPanel();
        } else if (target === "models") {
          openModelsView();
        } else {
          await openSecondaryPanel(target);
        }
        this.syncNav();
      });
    });

    // Prevent mobile keyboard from popping up when tapping composer toolbar buttons/popovers
    document.addEventListener(
      "pointerdown",
      (e) => {
        if (!this.isMobile) return;
        const btn = e.target.closest(
          ".composer-context-strip button, .composer-footer button, .upward-popover button"
        );
        if (btn && btn.id !== "btn-pin-file") {
          const inp = document.getElementById("composer-input");
          if (inp && document.activeElement === inp) {
            inp.blur();
          }
        }
      },
      true
    );

    // Edge swipe gesture to open/close drawer
    let sx = 0;
    let sy = 0;
    let tracking = false;
    const panel = document.getElementById("overview-popover");
    const panelOpen = () => !panel.classList.contains("hidden");
    document.addEventListener(
      "touchstart",
      (e) => {
        if (!this.isMobile || e.touches.length !== 1) return;
        const t = e.touches[0];
        sx = t.clientX;
        sy = t.clientY;
        tracking = sx < 26 || sx > window.innerWidth - 40 || this.drawerOpen || panelOpen();
      },
      { passive: true }
    );
    document.addEventListener(
      "touchend",
      (e) => {
        if (!tracking || !this.isMobile || !e.changedTouches.length) return;
        tracking = false;
        const t = e.changedTouches[0];
        const dx = t.clientX - sx;
        const dy = Math.abs(t.clientY - sy);
        if (dy > 70) return;
        if (panelOpen()) {
          if (dx > 55) closeOverview();
        } else if (!this.drawerOpen && sx > window.innerWidth - 40 && dx < -55) panel.classList.remove("hidden");
        else if (!this.drawerOpen && sx < 26 && dx > 55) this.openDrawer();
        else if (this.drawerOpen && dx < -55) this.closeDrawer();
      },
      { passive: true }
    );
  },
};

async function runSubappTerminalCommand(cmdRaw) {
  const cmd = String(cmdRaw || "").trim();
  if (!cmd) return;
  ptyTerm.connect();
  await ptyTerm.sendInputNow(cmd + "\r");
}

const SUBAPP_VIEW_MAP = {
  files: { id: "view-editor", label: "Files" },
  review: { id: "view-review", label: "Changes" },
  map: { id: "view-map", label: "Mind Map" },
  terminal: { id: "view-terminal", label: "Terminal" },
  checkpoints: { id: "view-checkpoints", label: "Checkpoints" },
  tasks: { id: "view-tasks", label: "Tasks" },
  subagent: { id: "view-subagent", label: "Subagent" },
  browser: { id: "view-browser", label: "Browser" },
  run: { id: "view-run", label: "Chat" },
  side: { id: "view-side", label: "Side chat" },
};

function renderOpenSubappTabs() {
  const host = document.getElementById("open-subapp-tabs");
  if (!host) return;
  host.innerHTML = "";
  document.querySelectorAll(".ov-item[data-ov-action]").forEach((b) => b.classList.toggle("open", Boolean(b.dataset.ovAction) && b.dataset.ovAction === state.secondaryView));
  document.getElementById("btn-ctx-quick-files").classList.toggle("open", state.secondaryView === "files");
  document.getElementById("btn-ctx-quick-cp").classList.toggle("open", state.secondaryView === "checkpoints");
  (state.openSubapps || []).forEach((kind) => {
    const info = SUBAPP_VIEW_MAP[kind];
    if (!info) return;
    const isAct = state.secondaryView === kind;
    const pill = document.createElement("div");
    pill.className = `active-panel-pill${isAct ? " active" : ""}`;
    pill.dataset.subappTab = kind;
    pill.innerHTML = `
      <span class="subapp-tab-lbl">${escapeHtml(info.label)}</span>
      <button class="panel-close-x" title="Close ${escapeHtml(info.label)}" type="button">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6l-12 12"/><path d="M6 6l12 12"/></svg>
      </button>
    `;
    pill.addEventListener("click", (e) => {
      if (e.target.closest(".panel-close-x")) return;
      openSecondaryPanel(kind);
    });
    pill.querySelector(".panel-close-x").addEventListener("click", (e) => {
      e.stopPropagation();
      closeSecondaryPanel(kind);
    });
    host.appendChild(pill);
  });
}

async function openSecondaryPanel(kind) {
  if (kind !== "run") closeModelsView(); // this one opens beside the Automations page
  const stage = document.getElementById("main-stage");
  document.getElementById("overview-popover")?.classList.add("hidden");
  document.getElementById("btn-overview-menu")?.classList.remove("open");

  const normKind = SUBAPP_VIEW_MAP[kind] ? kind : "files";
  const entry = SUBAPP_VIEW_MAP[normKind];
  if (!state.openSubapps.includes(normKind)) {
    state.openSubapps.push(normKind);
  }
  state.secondaryView = normKind;
  stage?.classList.add("mode-split");
  document.querySelectorAll(".subapp-pane").forEach((p) => p.classList.remove("active"));
  document.getElementById(entry.id)?.classList.add("active");
  renderOpenSubappTabs();
  mobileUI.syncNav();

  if (normKind === "map") {
    await mindMap.ensureLoaded();
    mindMap.resizeCanvas();
  } else if (normKind === "review") {
    await loadReviewSubApp(state.reviewSelectedPath || "");
  } else if (normKind === "browser") {
    await refreshBrowserState();
  } else if (normKind === "terminal") {
    ptyTerm.connect();
    setTimeout(() => {
      ptyTerm.fitAndResize();
      ptyTerm.term?.focus();
    }, 50);
  } else if (normKind === "checkpoints") {
    await loadCheckpointsOverlay();
  } else if (normKind === "tasks") {
    renderOrbitPanels();
  } else if (normKind === "side") {
    if (!sideChat.abort) renderSideMessages();
    document.getElementById("side-input")?.focus();
  } else if (normKind !== "run") {
    editor.renderList();
    refreshTree();
  }
}

function toggleSecondaryPanel(kind) {
  if (state.secondaryView === kind) closeSecondaryPanel(kind);
  else openSecondaryPanel(kind);
}

function closeSecondaryPanel(kind = null) {
  const target = kind || state.secondaryView;
  if (target) {
    state.openSubapps = (state.openSubapps || []).filter((k) => k !== target);
  } else {
    state.openSubapps = [];
  }

  if (state.openSubapps.length > 0 && target === state.secondaryView) {
    const nextKind = state.openSubapps[state.openSubapps.length - 1];
    openSecondaryPanel(nextKind);
    return;
  }
  if (!state.openSubapps.length) {
    state.secondaryView = null;
    document.getElementById("main-stage")?.classList.remove("mode-split", "editor-maximized", "subapp-maximized");
    document.querySelectorAll(".subapp-pane").forEach((p) => p.classList.remove("active"));
    renderOpenSubappTabs();
    mobileUI.syncNav();
    return;
  }

  if (state.openSubapps.length === 0) {
    state.secondaryView = null;
    const stage = document.getElementById("main-stage");
    stage?.classList.remove("mode-split", "editor-maximized", "subapp-maximized");
    document.querySelectorAll(".btn-subapp-maximize span").forEach((sp) => {
      sp.textContent = "Full Window";
    });
    document.querySelectorAll(".subapp-pane").forEach((p) => p.classList.remove("active"));
  }
  renderOpenSubappTabs();
}

function getOrCreateTimelineTooltip() {
  let tip = document.getElementById("tl-floating-tooltip");
  if (!tip) {
    tip = document.createElement("div");
    tip.id = "tl-floating-tooltip";
    tip.className = "tl-tooltip";
    document.body.appendChild(tip);
  }
  return tip;
}

function hideTimelineTooltip() {
  document.getElementById("tl-floating-tooltip")?.classList.remove("visible");
}

function showTimelineTooltip(dotEl, idx, total, preview, timeStr = "") {
  if (!dotEl) return;
  const tip = getOrCreateTimelineTooltip();
  const rect = dotEl.getBoundingClientRect();
  const cleanPreview = String(preview || "(message)").trim();
  const shortLine = cleanPreview.length > 44 ? `${cleanPreview.slice(0, 44)}…` : cleanPreview;
  const tDisp = timeStr || dotEl.dataset.timeStr || "";
  tip.innerHTML = `
    <div class="tl-tooltip-text" style="font-weight:600;color:var(--text-primary);margin-bottom:4px;">${escapeHtml(shortLine)}</div>
    <div class="tl-tooltip-meta" style="display:flex;justify-content:space-between;align-items:center;gap:14px;margin:0;color:var(--text-muted);font-weight:500;">
      <span>${idx + 1} of ${total}</span>
      ${tDisp ? `<span>${escapeHtml(tDisp)}</span>` : ""}
    </div>
  `;
  tip.style.left = `${Math.round(rect.right + 10)}px`;
  tip.style.top = `${Math.max(12, Math.round(rect.top - 8))}px`;
  tip.classList.add("visible");
}

function activateTimelineDot(idx) {
  const dotsHost = document.getElementById("timeline-dots");
  if (!dotsHost) return;
  const dots = Array.from(dotsHost.querySelectorAll(".tl-dot"));
  dots.forEach((d, i) => d.classList.toggle("active", i === idx));
  state.activeTimelineIdx = idx;
}

function scrollToUserTurn(idx) {
  const sc = document.getElementById("chat-scroll");
  const rows = Array.from(document.querySelectorAll("#chat-messages .msg-user-row"));
  const targetRow = rows[idx];
  if (!targetRow) return;
  if (sc) {
    const scRect = sc.getBoundingClientRect();
    const rowRect = targetRow.getBoundingClientRect();
    const targetTop = Math.max(0, sc.scrollTop + (rowRect.top - scRect.top) - 18);
    sc.scrollTo({ top: targetTop, behavior: "smooth" });
  } else {
    targetRow.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function jumpTimelineStep(delta) {
  const dotsHost = document.getElementById("timeline-dots");
  const rows = Array.from(document.querySelectorAll("#chat-messages .msg-user-row"));
  if (!dotsHost || !rows.length) return;
  const dots = Array.from(dotsHost.querySelectorAll(".tl-dot"));
  if (!dots.length) return;
  let cur = typeof state.activeTimelineIdx === "number" ? state.activeTimelineIdx : dots.length - 1;
  if (cur < 0 || cur >= dots.length) cur = dots.length - 1;
  const next = Math.max(0, Math.min(dots.length - 1, cur + delta));
  activateTimelineDot(next);
  scrollToUserTurn(next);
  showTimelineTooltip(dots[next], next, dots.length, dots[next].dataset.preview || "", dots[next].dataset.timeStr || "");
  clearTimeout(state._tlTipTimer);
  state._tlTipTimer = setTimeout(hideTimelineTooltip, 1600);
}

async function revertOrDeleteUserTurn(rowEl, restoreToInput = false) {
  if (state.isGenerating) {
    toast("Stop generation before editing or reverting a turn");
    return;
  }
  const host = document.getElementById("chat-messages");
  if (!host || !rowEl) return;
  const userRows = Array.from(host.querySelectorAll(".msg-user-row"));
  const turnIdx = userRows.indexOf(rowEl);
  if (turnIdx < 0) return;

  const promptText = rowEl.dataset.rawPrompt || "";
  if (state.activeSessionId) {
    try {
      await fetch(`/api/sessions/${encodeURIComponent(state.activeSessionId)}/truncate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ turn_index: turnIdx }),
      });
    } catch {
      // keep UI responsive
    }
  }

  // Remove this user row and everything after it
  const allChildren = Array.from(host.children);
  const startDomIdx = allChildren.indexOf(rowEl);
  if (startDomIdx >= 0) {
    for (let i = allChildren.length - 1; i >= startDomIdx; i--) {
      allChildren[i].remove();
    }
  }

  // Truncate timeline dots
  const dotsHost = document.getElementById("timeline-dots");
  const rail = document.getElementById("timeline-rail");
  if (dotsHost) {
    const dots = Array.from(dotsHost.querySelectorAll(".tl-dot"));
    for (let i = dots.length - 1; i >= turnIdx; i--) {
      dots[i].remove();
    }
    const remDots = dotsHost.querySelectorAll(".tl-dot").length;
    rail?.classList.toggle("has-items", remDots > 1);
    if (remDots > 0) activateTimelineDot(remDots - 1);
  }
  hideTimelineTooltip();

  if (host.children.length === 0) {
    document.getElementById("hero-welcome")?.classList.remove("hidden-hero");
  }

  if (restoreToInput && promptText) {
    const inp = document.getElementById("composer-input");
    if (inp) {
      inp.value = promptText;
      inp.dispatchEvent(new Event("input"));
      inp.focus();
    }
    toast("Turn reverted — prompt restored");
  } else {
    toast("Turn deleted");
  }
}

function appendUserBubble(text, timeStr = "", images = []) {
  const host = document.getElementById("chat-messages");
  const normImgs = (Array.isArray(images) ? images : [])
    .map((im, idx) => {
      if (typeof im === "string" && im.trim()) return { src: im.trim(), name: `image-${idx + 1}` };
      if (im && typeof im === "object") {
        const src = String(im.dataUrl || im.data_url || im.url || "").trim();
        if (src) return { src, name: String(im.name || `image-${idx + 1}`) };
      }
      return null;
    })
    .filter(Boolean);

  const imgsHtml = normImgs.length
    ? `<div class="msg-user-images${text ? "" : " no-text"}">${normImgs
        .map(
          (im, i) =>
            `<img class="msg-user-img-thumb" data-img-idx="${i}" src="${escapeHtml(im.src)}" alt="${escapeHtml(im.name)}" title="${escapeHtml(im.name)}" />`
        )
        .join("")}</div>`
    : "";
  const textHtml = text ? `<div class="msg-user-text">${escapeHtml(text).replace(/\n/g, "<br>")}</div>` : "";

  const row = document.createElement("div");
  row.className = "msg-user-row";
  row.dataset.rawPrompt = text;
  row.innerHTML = `
    <div class="msg-user-wrap">
      <div class="msg-user-bubble">${imgsHtml}${textHtml}</div>
      <div class="msg-user-actions">
        <button type="button" class="msg-u-act" data-uact="copy" title="Copy prompt">Copy</button>
        <button type="button" class="msg-u-act" data-uact="revert" title="Undo turn & edit prompt">Undo & Edit</button>
        <button type="button" class="msg-u-act danger" data-uact="delete" title="Delete turn">Delete</button>
      </div>
    </div>
  `;
  row.querySelectorAll(".msg-user-img-thumb").forEach((imgEl) => {
    const idx = Number(imgEl.dataset.imgIdx || 0);
    const meta = normImgs[idx];
    if (meta) {
      imgEl.addEventListener("click", () => openImageLightbox(meta.src, meta.name));
    }
  });
  row.querySelector('[data-uact="copy"]')?.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast("Prompt copied");
    } catch {
      toast("Copy failed");
    }
  });
  row.querySelector('[data-uact="revert"]')?.addEventListener("click", () => revertOrDeleteUserTurn(row, true));
  row.querySelector('[data-uact="delete"]')?.addEventListener("click", () => revertOrDeleteUserTurn(row, false));
  host.appendChild(row);

  const now = new Date();
  const defaultStamp = `${now.toLocaleDateString([], { month: "short", day: "numeric" })} ${now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  const finalTime = String(timeStr || "").trim() || defaultStamp;

  const previewLabel = text || (normImgs.length ? `[${normImgs.length} image(s)]` : "");
  const rail = document.getElementById("timeline-rail");
  const dotsHost = document.getElementById("timeline-dots") || rail;
  if (dotsHost) {
    const dot = document.createElement("span");
    dot.className = "tl-dot";
    dot.dataset.preview = previewLabel.slice(0, 120);
    dot.dataset.timeStr = finalTime;
    dot.addEventListener("mouseenter", () => {
      const allDots = Array.from(dotsHost.querySelectorAll(".tl-dot"));
      const idx = allDots.indexOf(dot);
      showTimelineTooltip(dot, Math.max(0, idx), allDots.length, dot.dataset.preview || "", dot.dataset.timeStr || "");
    });
    dot.addEventListener("mouseleave", hideTimelineTooltip);
    dot.addEventListener("click", () => {
      const allDots = Array.from(dotsHost.querySelectorAll(".tl-dot"));
      const idx = allDots.indexOf(dot);
      const safeIdx = Math.max(0, idx);
      activateTimelineDot(safeIdx);
      scrollToUserTurn(safeIdx);
    });
    dotsHost.appendChild(dot);
    const totalDots = dotsHost.querySelectorAll(".tl-dot").length;
    rail?.classList.toggle("has-items", totalDots > 1);
    activateTimelineDot(totalDots - 1);
  }
  stickToBottom(true);
}

function formatCliToolTitle(name = "") {
  const n = String(name || "").toLowerCase();
  if (n === "multi_edit") return "Multi Edit";
  if (n === "code_search") return "Code Search";
  if (n === "ls") return "List";
  if (n === "git_status") return "Git Status";
  if (n === "git_diff") return "Git Diff";
  if (n === "bugs") return "Bugs Search";
  if (n === "screenshot") return "Screenshot";
  if (n === "shots") return "Shots";
  if (n === "vision") return "Vision";
  if (n === "memory") return "Memory";
  if (n === "glob") return "Glob";
  if (n === "subagent") return "Subagent";
  if (n === "browser") return "Browser";
  if (n.includes("read")) return "Read";
  if (n.includes("write") || n.includes("create")) return "Write";
  if (n.includes("edit") || n.includes("patch") || n.includes("replace")) return "Edit";
  if (n.includes("run") || n.includes("shell") || n.includes("exec") || n.includes("term") || n.includes("cmd")) return "Run";
  if (n.includes("search") || n.includes("grep") || n.includes("find")) return "Search";
  if (n.includes("list") || n.includes("dir") || n.includes("tree")) return "List";
  return String(name || "Tool")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function formatToolArgsText(args) {
  if (!args) return "";
  if (typeof args === "string") {
    const s = args.trim();
    if (s === "{}" || s === "None" || s === "null") return "";
    if (/(?:old|new|content|code)=/i.test(s)) {
      const pm = s.match(/(?:path|file_path|target_file|file)=([^,\r\n]+)/i);
      if (pm && pm[1]) return pm[1].trim().replace(/^['"]|['"]$/g, "");
    }
    return s;
  }
  if (typeof args === "object") {
    const pVal = args.path || args.file_path || args.target_file || args.file;
    if (pVal && ("content" in args || "old" in args || "new" in args || "code" in args)) {
      return String(pVal);
    }
    return Object.entries(args)
      .filter(([k, v]) => v !== undefined && v !== null && String(v) !== "" && !["content", "code", "old", "new", "old_str", "new_str"].includes(String(k).toLowerCase()))
      .map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`)
      .join(", ");
  }
  return String(args);
}

function getToolIconSvg(name = "") {
  const n = String(name || "").toLowerCase();
  let d = `<path d="M7 10h3v-3l-3.5 -3.5a6 6 0 0 1 8 8l6 6a2 2 0 0 1 -3 3l-6 -6a6 6 0 0 1 -8 -8l3.5 3.5"/>`;
  if (n.includes("read")) d = `<path d="M14 3v4a1 1 0 0 0 1 1h4"/><path d="M17 21h-10a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2h7l5 5v11a2 2 0 0 1 -2 2z"/><path d="M9 9l1 0"/><path d="M9 13l6 0"/><path d="M9 17l6 0"/>`;
  else if (n.includes("write") || n.includes("edit") || n.includes("patch") || n === "multi_edit") d = `<path d="M4 20h4l10.5 -10.5a2.828 2.828 0 1 0 -4 -4l-10.5 10.5v4"/><path d="M13.5 6.5l4 4"/>`;
  else if (n.includes("run") || n.includes("command") || n.includes("shell") || n.includes("cmd")) d = `<path d="M8 9l3 3l-3 3"/><path d="M13 15l3 0"/><path d="M3 4m0 2a2 2 0 0 1 2 -2h14a2 2 0 0 1 2 2v12a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2z"/>`;
  else if (n === "bugs") d = `<path d="M9 9v-1a3 3 0 0 1 6 0v1"/><path d="M8 9h8a6 6 0 0 1 1 3v3a5 5 0 0 1 -10 0v-3a6 6 0 0 1 1 -3"/><path d="M3 13l4 0"/><path d="M17 13l4 0"/><path d="M12 20l0 -6"/>`;
  else if (n === "screenshot" || n === "shots" || n === "vision") d = `<path d="M5 7h1a2 2 0 0 0 2 -2a1 1 0 0 1 1 -1h6a1 1 0 0 1 1 1a2 2 0 0 0 2 2h1a2 2 0 0 1 2 2v9a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-9a2 2 0 0 1 2 -2"/><path d="M9 13a3 3 0 1 0 6 0a3 3 0 0 0 -6 0"/>`;
  else if (n === "git_status" || n === "git_diff") d = `<path d="M6 3v12"/><path d="M18 9a3 3 0 1 0 0 -6a3 3 0 0 0 0 6z"/><path d="M6 21a3 3 0 1 0 0 -6a3 3 0 0 0 0 6z"/><path d="M18 9a9 9 0 0 1 -9 9"/>`;
  else if (n === "memory") d = `<path d="M15.5 13a3.5 3.5 0 0 0 -3.5 3.5v1a3.5 3.5 0 0 0 7 0v-1.8"/><path d="M8.5 13a3.5 3.5 0 0 1 3.5 3.5v1a3.5 3.5 0 0 1 -7 0v-1.8"/><path d="M12 16v-11a3 3 0 0 1 6 0v2"/><path d="M12 5a3 3 0 0 0 -6 0v2"/>`;
  else if (n.includes("search") || n.includes("grep") || n.includes("glob") || n.includes("find") || n === "code_search") d = `<path d="M10 10m-7 0a7 7 0 1 0 14 0a7 7 0 1 0 -14 0"/><path d="M21 21l-6 -6"/>`;
  else if (n.includes("ls") || n.includes("list") || n.includes("dir")) d = `<path d="M5 4h4l3 3h7a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-11a2 2 0 0 1 2 -2"/>`;
  else if (n.includes("web") || n === "browser") d = `<path d="M3 12a9 9 0 1 0 18 0a9 9 0 0 0 -18 0"/><path d="M3.6 9h16.8"/><path d="M3.6 15h16.8"/>`;
  else if (n.includes("todo") || n.includes("scratch")) d = `<path d="M9 11l3 3l8 -8"/><path d="M20 12v6a2 2 0 0 1 -2 2h-12a2 2 0 0 1 -2 -2v-12a2 2 0 0 1 2 -2h9"/>`;
  return `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
}

const CLI_NON_EXPANDABLE_TOOLS = new Set([
  "read", "file_read", "ls", "list", "dir", "scratch", "todo", "tasks",
  "glob", "search", "grep", "search_code", "find_files",
  "web", "webfetch", "fetch", "search_web", "web_search", "websearch", "searchweb",
  "google_search", "brave_search", "duckduckgo_search",
  "memory", "agent_note", "note", "ask",
]);

const CLI_TIMED_TOOLS = new Set([
  "write", "file_write", "edit", "file_edit", "patch",
  "terminal", "command", "shell", "bash", "sh", "cmd", "run_command", "exec",
  "powershell", "pwsh", "execute_command", "run_shell_command", "shell_command",
  "subagent", "task", "summarizing", "summarize", "compact", "context_compact",
]);

function normalizeToolKey(name = "") {
  let tl = String(name || "").toLowerCase().trim();
  if (tl.startsWith("tool:")) tl = tl.slice(5).trim();
  return tl;
}

function isTimedTool(name = "") {
  const tl = normalizeToolKey(name);
  return CLI_TIMED_TOOLS.has(tl);
}

function isToolExpandable(name = "", preview = "") {
  const tl = normalizeToolKey(name);
  const tlClean = tl.replace(/[-_\s]/g, "");
  if (CLI_NON_EXPANDABLE_TOOLS.has(tl) || CLI_NON_EXPANDABLE_TOOLS.has(tlClean)) {
    return false;
  }
  return Boolean(preview && String(preview).trim().length > 0 && String(preview).trim() !== "(No output)");
}

function renderFilesChangedCard(hostEl, filesMap) {
  if (!hostEl || !filesMap || filesMap.size === 0) return;
  const items = Array.from(filesMap.values());
  const totalAdd = items.reduce((s, f) => s + (f.added || 0), 0);
  const totalDel = items.reduce((s, f) => s + (f.removed || 0), 0);
  const card = document.createElement("div");
  card.className = "files-changed-card";
  card.innerHTML = `
    <div class="files-changed-head">
      <button type="button" class="files-changed-toggle">
        <span>${items.length} file${items.length === 1 ? "" : "s"} changed</span>
        ${totalAdd || totalDel ? `<span class="fc-stats"><span class="fc-add">+${totalAdd}</span><span class="fc-del">-${totalDel}</span></span>` : ""}
        <span class="fc-chev">&#9662;</span>
      </button>
      <button type="button" class="ed-action-btn compact btn-fc-review">Review</button>
    </div>
    <div class="files-changed-list">
      ${items
        .map((f) => {
          const parts = String(f.path || "").split("/");
          const fname = parts.pop() || f.path;
          const dir = parts.join("/");
          return `
            <div class="fc-row">
              <div class="fc-left">
                ${getFileIconHtml(fname)}
                <span class="fc-name">${escapeHtml(fname)}</span>
                ${dir ? `<span class="fc-dir">${escapeHtml(dir)}</span>` : ""}
              </div>
              ${f.added || f.removed ? `<span class="fc-stats"><span class="fc-add">+${f.added}</span><span class="fc-del">-${f.removed}</span></span>` : ""}
            </div>`;
        })
        .join("")}
    </div>
  `;
  card.querySelector(".files-changed-toggle")?.addEventListener("click", () => {
    const col = card.classList.toggle("collapsed");
    const ch = card.querySelector(".fc-chev");
    if (ch) ch.innerHTML = col ? "&#9656;" : "&#9662;";
  });
  card.querySelector(".btn-fc-review")?.addEventListener("click", () => openSecondaryPanel("review"));
  hostEl.innerHTML = "";
  hostEl.appendChild(card);
}

/* ================= USAGE ================= */

async function loadUsage() {
  const d = await fetch("/api/usage").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  const $ = (id) => document.getElementById(id);
  if (!d?.ok) {
    $("us-totals").innerHTML = `<div class="us-empty">Usage could not be loaded. Restart CMDAI and try again.</div>`;
    return;
  }
  const days = d.days || {};
  const pad = (n) => String(n).padStart(2, "0");
  const dayKey = (ago) => {
    const t = new Date();
    t.setDate(t.getDate() - ago);
    return `${t.getFullYear()}-${pad(t.getMonth() + 1)}-${pad(t.getDate())}`;
  };
  const last = (n) => Array.from({ length: n }, (_, i) => Number(days[dayKey(i)] || 0)).reduce((a, b) => a + b, 0);
  const tile = (value, label) => `<div><b>${escapeHtml(String(value))}</b><span>${label}</span></div>`;
  $("us-totals").innerHTML = tile(formatTokens(last(1)), "Today") + tile(formatTokens(last(7)), "Last 7 days") + tile(formatTokens(last(30)), "Last 30 days") + tile(formatTokens(d.total_tokens), "All time");
  $("us-facts").innerHTML =
    tile(formatTokens(d.input_tokens), "Tokens in") + tile(formatTokens(d.output_tokens), "Tokens out") + tile(Number(d.messages || 0).toLocaleString("en"), "Messages") +
    tile(Number(d.tool_calls || 0).toLocaleString("en"), "Tool calls") + tile(Number(d.sessions || 0).toLocaleString("en"), "Sessions") + tile(d.avg_speed ? `${d.avg_speed}/s` : "–", "Average speed");
  $("us-streak").textContent = `${d.active_days || 0} active days, best streak ${d.best_streak || 0}`;

  // 26 weeks, each column Monday to Sunday.
  const weeks = 26;
  const offset = (weeks - 1) * 7 + ((new Date().getDay() + 6) % 7);
  const shown = Array.from({ length: offset + 1 }, (_, i) => dayKey(offset - i));
  const max = Math.max(1, ...shown.map((k) => Number(days[k] || 0)));
  $("us-heat").innerHTML = shown
    .map((k) => {
      const v = Number(days[k] || 0);
      return `<i title="${k}: ${v.toLocaleString("en")} tokens"${v ? ` style="--v:${25 + Math.round(75 * Math.sqrt(v / max))}%"` : ""}></i>`;
    })
    .join("");
  $("us-months").innerHTML = shown
    .map((k, i) => (k.endsWith("-01") && i < shown.length - 14 ? `<span style="left:${(100 * Math.floor(i / 7)) / weeks}%">${new Date(`${k}T12:00`).toLocaleString("en", { month: "short" })}</span>` : ""))
    .join("");

  const models = (d.models || []).filter((m) => m.tokens).slice(0, 6);
  $("us-models").innerHTML = models.length
    ? models.map((m) => `<div class="us-model"><span title="${escapeHtml(m.name)}">${escapeHtml(m.name)}</span><span class="us-track"><i style="width:${Math.max(1, (100 * m.tokens) / models[0].tokens)}%"></i></span><span>${formatTokens(m.tokens)}</span></div>`).join("")
    : `<div class="us-empty">No usage yet. Send a message to start.</div>`;
}

/* ================= AGENT STEPS =================
   Consecutive tool calls and thinking share one block. "Open" shows plain rows,
   "Folded" one line from the first step on. Subagents stay outside, always visible. */

const STEP_KINDS = [
  ["todo", /todo/, "Updated", "Updating", "task list", "task lists"],
  ["web", /web|fetch|browser|http/, "Opened", "Opening", "page", "pages"],
  ["search", /search|grep|glob|find/, "Searched", "Searching", "time", "times"],
  ["ls", /^ls$|^list|^dir$|^tree$/, "Listed", "Listing", "folder", "folders"],
  ["read", /read/, "Read", "Reading", "file", "files"],
  ["edit", /edit|patch|replace/, "Edited", "Editing", "file", "files"],
  ["write", /write|create/, "Wrote", "Writing", "file", "files"],
  ["run", /run|command|shell|bash|exec|term|cmd|powershell|pwsh|^sh$/, "Ran", "Running", "command", "commands"],
];
const OTHER_STEP = ["other", null, "Used", "Using", "tool", "tools"];

function stepKind(name) {
  const key = normalizeToolKey(name);
  return STEP_KINDS.find((k) => k[1].test(key)) || OTHER_STEP;
}

const stripArgName = (text) => String(text || "").replace(/^(path|file_path|command|cmd|query|pattern)=/i, "");

function shortTarget(text) {
  const t = stripArgName(text).split("\n")[0].trim();
  const isPath = /[\\/]/.test(t) && !/\s/.test(t);
  return isPath ? t.split(/[\\/]/).pop() : t;
}

const THINK_ICON = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a6 6 0 0 0 -6 6c0 2.15 1.15 4.02 2.85 5.05c.45 .28 .65 .78 .65 1.3v.65h5v-.65c0 -.52 .2 -1.02 .65 -1.3c1.7 -1.03 2.85 -2.9 2.85 -5.05a6 6 0 0 0 -6 -6z"/><path d="M9.5 19h5"/></svg>`;

function createStepRun() {
  const el = document.createElement("div");
  el.className = "steps";
  el.innerHTML = `
    <button class="steps-head" type="button" aria-expanded="true" title="Ctrl+O folds or opens all steps">
      <span class="steps-icons"></span>
      <span class="steps-text"></span>
      <span class="steps-diff fc-stats"></span>
      <span class="steps-failed"></span>
      <svg class="steps-chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6l6 -6"/></svg>
    </button>
    <div class="steps-body"><div class="steps-inner"></div></div>
  `;
  const run = { el, inner: el.querySelector(".steps-inner"), items: [], thought: "", done: false, open: true, user: null };
  el._run = run;
  el.querySelector(".steps-head").addEventListener("click", () => {
    run.user = !el.classList.contains("folded");
    applyStepFold(run);
  });
  return run;
}

const stepsView = () => (localStorage.getItem("cmdai_steps_view") === "folded" ? "folded" : "open");

function applyStepFold(run) {
  const folded = run.user ?? state.stepsFolded ?? stepsView() === "folded";
  run.el.classList.toggle("folded", folded);
  // Plain rows without the line above them, unless this block was opened by hand.
  run.el.classList.toggle("flat", !folded && stepsView() === "open" && run.user === null);
  run.el.querySelector(".steps-head").setAttribute("aria-expanded", String(!folded));
}

function updateStepRun(run) {
  const counts = new Map();
  let added = 0;
  let removed = 0;
  let failed = 0;
  run.items.filter((it) => it.done).forEach((it) => {
    const kind = stepKind(it.name);
    counts.set(kind, (counts.get(kind) || 0) + 1);
    added += it.added || 0;
    removed += it.removed || 0;
    failed += it.failed ? 1 : 0;
  });
  const now = run.done ? null : run.items.find((it) => !it.done);
  const words = Array.from(counts, ([k, n]) => `${k[2]} ${n} ${n === 1 ? k[4] : k[5]}`).join(", ");
  const doing = now ? `${stepKind(now.name)[3]} ${shortTarget(now.target)}`.trim() : run.thought === "Thinking" ? run.thought : "";
  // What is done comes first and only grows, so the line doesn't jump with every step.
  const text = [words && words.charAt(0) + words.slice(1).toLowerCase(), doing].filter(Boolean).join("  \u00B7  ") || run.thought;
  const kinds = Array.from(new Set(run.items.map((it) => stepKind(it.name))));
  run.el.classList.toggle("working", !run.done && run.open);
  run.el.classList.toggle("think-only", !kinds.length);
  run.el.querySelector(".steps-icons").innerHTML = kinds.length ? kinds.slice(0, 4).map((k) => `<span>${getToolIconSvg(k[0])}</span>`).join("") : `<span>${THINK_ICON}</span>`;
  run.el.querySelector(".steps-text").textContent = text.trim() || "Working";
  run.el.querySelector(".steps-diff").innerHTML = added || removed ? `<span class="fc-add">+${added}</span><span class="fc-del">-${removed}</span>` : "";
  run.el.querySelector(".steps-failed").textContent = failed ? `${failed} failed` : "";
  applyStepFold(run);
}

function toggleAllSteps() {
  const runs = Array.from(document.querySelectorAll("#chat-messages .steps, .run-chat .steps"), (el) => el._run);
  if (!runs.length) return;
  state.stepsFolded = runs.some((r) => !r.el.classList.contains("folded"));
  runs.forEach((r) => {
    r.user = null;
    applyStepFold(r);
  });
}

function countDiff(ev) {
  if (ev.diff) return { added: Number(ev.diff.added || 0), removed: Number(ev.diff.removed || 0) };
  const rows = Array.isArray(ev.result?.diff_entries) ? ev.result.diff_entries : [];
  return { added: rows.filter((r) => r?.[1] === "add").length, removed: rows.filter((r) => r?.[1] === "del").length };
}

/* ================= SESSION CARDS =================
   Files the agent wrote: beside a wide chat, in the menu on a phone. */

// Paths inside the project are kept relative to it.
function projectPath(raw) {
  const p = String(raw).replace(/\\/g, "/");
  const root = `${String(state.workdir || "").replace(/\\/g, "/")}/`;
  return p.toLowerCase().startsWith(root.toLowerCase()) ? p.slice(root.length) : p;
}

// Files the agent wrote or edited in this chat, newest first.
function sessionFileList() {
  const files = new Map();
  [...(state.sessionChanges instanceof Map ? state.sessionChanges.values() : []), ...(state.turnChanges || [])].forEach((f) => {
    const path = projectPath(f.path || "");
    if (path) files.set(path, { path, added: Number(f.added || 0), removed: Number(f.removed || 0) });
  });
  return Array.from(files.values()).reverse();
}

let cardsFrame = 0;

// Replaying a long session reports every edit, so draw once per frame.
function renderSessionCards() {
  if (!cardsFrame) cardsFrame = requestAnimationFrame(drawSessionCards);
}

function drawSessionCards() {
  cardsFrame = 0;
  const files = sessionFileList();
  const sum = (key) => files.reduce((n, f) => n + f[key], 0);
  const stats = (f) => (f.added || f.removed ? `<span class="fc-stats"><span class="fc-add">+${f.added}</span><span class="fc-del">-${f.removed}</span></span>` : "");
  const CARD_ROWS = 5;
  const rest = files.length - CARD_ROWS;
  const rows = (state.cardsOpen ? files : files.slice(0, CARD_ROWS)).map((f) => {
    const parts = f.path.split("/");
    const name = parts.pop();
    return `<button type="button" class="sc-row" data-files="${escapeHtml(f.path)}" title="${escapeHtml(f.path)}"><span class="sc-name">${escapeHtml(name)}</span><span class="sc-dir">${escapeHtml(parts.slice(-2).join("/"))}</span>${stats(f)}</button>`;
  });
  const html = files.length
    ? `<section class="sc-card">
      <div class="sc-top">
        <button type="button" class="sc-head" data-review title="Show all changes"><span>Files</span>${stats({ added: sum("added"), removed: sum("removed") })}</button>
        <button type="button" class="sb-icon-tiny sc-close" title="Hide. Overview brings it back" aria-label="Hide files"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6l-12 12"/><path d="M6 6l12 12"/></svg></button>
      </div>
      ${rows.join("")}
      ${rest > 0 ? `<button type="button" class="sc-more">${state.cardsOpen ? "Show less" : `Show ${rest} more`}</button>` : ""}
    </section>`
    : "";
  document.querySelectorAll(".session-cards").forEach((host) => {
    host.innerHTML = html;
    host.querySelector("[data-review]")?.addEventListener("click", () => openSecondaryPanel("review"));
    host.querySelector(".sc-close")?.addEventListener("click", () => document.getElementById("ov-toggle-rail").click());
    host.querySelector(".sc-more")?.addEventListener("click", () => {
      state.cardsOpen = !state.cardsOpen;
      drawSessionCards();
    });
    host.querySelectorAll("[data-files]").forEach((b) =>
      b.addEventListener("click", async () => {
        await openSecondaryPanel("files");
        await editor.openFile(b.dataset.files);
      })
    );
  });
  syncSessionRail();
}

function syncSessionRail() {
  const view = document.getElementById("view-chat");
  const rail = document.getElementById("session-rail");
  const chatOpen = document.getElementById("hero-welcome").classList.contains("hidden-hero");
  const show = chatOpen && !mobileUI.isMobile && view.clientWidth >= 1080 && Boolean(rail.innerHTML) && localStorage.getItem("cmdai_session_rail") !== "0";
  view.classList.toggle("with-rail", show);
  view.classList.toggle("narrow-chat", view.clientWidth < 620);
}

// Where you are and what waits for you, above the list of panels.
function renderOverviewHead() {
  const git = state.bootstrap?.git || {};
  const pct = Number(contextNow()?.pct || 0);
  const place = state.scratchNoProject ? "Without Project" : document.getElementById("ctx-workdir-label").textContent;
  document.getElementById("ov-head").innerHTML = `
    <div class="ov-place"><b>${escapeHtml(place)}</b>${git.is_repo && !state.scratchNoProject ? `<span>${escapeHtml(git.branch || "")}</span>` : ""}</div>
    ${state.contextInfo ? `<div class="ov-ctx"><span class="up-bar${pct >= 95 ? " full" : pct >= 80 ? " warn" : ""}"><i style="width:${Math.max(1, pct)}%"></i></span><span>${formatPct(pct)} context</span></div>` : ""}
  `;
  const set = (key, html) => (document.querySelector(`[data-ov-count="${key}"]`).innerHTML = html);
  const files = sessionFileList();
  const sum = (key) => files.reduce((n, f) => n + f[key], 0);
  set("review", files.length ? `<span class="fc-stats"><span class="fc-add">+${sum("added")}</span><span class="fc-del">-${sum("removed")}</span></span>` : "");
  set("files", files.length ? String(files.length) : "");
  set("side", sideChat.messages.length ? String(sideChat.messages.length) : "");
}

function closeOverview() {
  document.getElementById("overview-popover").classList.add("hidden");
  document.getElementById("btn-overview-menu").classList.remove("open");
}

function bindSessionPanel() {
  const view = document.getElementById("view-chat");
  new ResizeObserver(syncSessionRail).observe(view);
  new MutationObserver(syncSessionRail).observe(document.getElementById("hero-welcome"), { attributes: true, attributeFilter: ["class"] });
  document.getElementById("btn-close-overview").addEventListener("click", closeOverview);
  document.getElementById("mobile-sidebar-backdrop").addEventListener("click", closeOverview);
  document.getElementById("ov-open-projects").addEventListener("click", () => {
    closeOverview();
    openProjectsView();
  });
  document.getElementById("ov-open-models").addEventListener("click", () => {
    closeOverview();
    openModelsView();
  });
  document.getElementById("ov-open-settings").addEventListener("click", () => {
    closeOverview();
    document.getElementById("btn-sidebar-settings").click();
  });
  const railBtn = document.getElementById("ov-toggle-rail");
  const syncBtn = () => railBtn.classList.toggle("open", localStorage.getItem("cmdai_session_rail") !== "0");
  syncBtn();
  railBtn.addEventListener("click", () => {
    localStorage.setItem("cmdai_session_rail", localStorage.getItem("cmdai_session_rail") === "0" ? "1" : "0");
    syncBtn();
    syncSessionRail();
    document.getElementById("set-rail").checked = localStorage.getItem("cmdai_session_rail") !== "0";
  });
  document.getElementById("set-rail").addEventListener("change", () => railBtn.click());
  const stepModes = document.querySelectorAll("[data-steps-mode]");
  const showStepMode = () => {
    const mode = stepsView();
    stepModes.forEach((b) => b.setAttribute("aria-checked", String(b.dataset.stepsMode === mode)));
  };
  showStepMode();
  stepModes.forEach((b) =>
    b.addEventListener("click", () => {
      localStorage.setItem("cmdai_steps_view", b.dataset.stepsMode);
      state.stepsFolded = null;
      showStepMode();
      document.querySelectorAll("#chat-messages .steps, .run-chat .steps").forEach((el) => {
        el._run.user = null;
        applyStepFold(el._run);
      });
    })
  );
  document.getElementById("btn-composer-add").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleComposerPopover("popover-add");
  });
  document.addEventListener("keydown", (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== "o") return;
    e.preventDefault();
    toggleAllSteps();
  });
}

// Follow the reply until the reader scrolls up; coming back down follows again.
let following = true;

function stickToBottom(force = false) {
  if (restoring || (!force && state.running?.away)) return;
  if (force) following = true;
  const cs = document.getElementById("chat-scroll");
  if (following) cs.scrollTop = cs.scrollHeight;
}

// `elsewhere`: another place for a finished turn that is not part of the open conversation.
function createAssistantTurnCard(modelId, mode, supportsThinking = false, live = false, elsewhere = null) {
  const host = elsewhere || document.getElementById("chat-messages");
  const card = document.createElement("div");
  card.className = "msg-assistant-turn";
  card.innerHTML = `
    <div class="turn-head">
      <div class="turn-head-left">
        <span>${escapeHtml(modelId)}</span>
        <span class="turn-badge">${escapeHtml(mode)}</span>
      </div>
    </div>
    <div class="turn-flow"></div>
    <div class="cli-loading-block" role="status">
      ${workingMark()}
      <span class="cli-loading-text">Starting</span>
      <span class="cli-loading-time" aria-hidden="true"></span>
    </div>
    <div class="diff-slot"></div>
    <div class="files-changed-slot"></div>
    <div class="turn-end hidden"></div>
  `;
  const loadingEl = card.querySelector(".cli-loading-block");
  const startedAt = Date.now();
  const tick = live
    ? setInterval(() => {
        loadingEl.querySelector(".cli-loading-time").textContent = formatElapsed(Math.floor((Date.now() - startedAt) / 1000));
      }, 1000)
    : 0;
  // A running turn keeps the line until it ends; a replayed one only until it has content.
  const endActivity = () => {
    clearInterval(tick);
    loadingEl.classList.add("hidden");
  };
  const showEnd = (word) => {
    const end = card.querySelector(".turn-end");
    if (!end.classList.contains("hidden")) return;
    end.innerHTML = `${LOGO_MARK}<span>${live ? `${word} in ${formatElapsed(Math.max(1, Math.round((Date.now() - startedAt) / 1000)))}` : word}</span>`;
    end.classList.remove("hidden");
  };
  const setActivity = (text) => {
    loadingEl.querySelector(".cli-loading-text").textContent = text;
  };
  const activity = (text) => (live ? setActivity(text) : endActivity());
  const toolActivity = (name, target) => activity(`${stepKind(name)[3]} ${shortTarget(target) || stepKind(name)[4]}`);
  const turnFlow = card.querySelector(".turn-flow");
  const diffSlot = card.querySelector(".diff-slot");
  const fcSlot = card.querySelector(".files-changed-slot");
  const pendingTools = [];
  const changedFilesMap = new Map();
  const capturedShots = new Set();

  let curSegType = null; // "thinking" | "tools" | "md"
  let curThinkBody = null;
  let curRawThink = "";
  let curToolsStack = null;
  let curMdEl = null;
  let curRawMd = "";
  let curRun = null; // steps block that takes the next tool call
  const runs = [];

  const foldThinking = () => {
    if (curSegType !== "thinking" || !curThinkBody) return;
    const tb = curThinkBody.parentElement;
    if (tb._ended) return;
    tb._ended = true;
    const sec = live ? Math.round((performance.now() - tb._at) / 1000) : 0;
    const label = sec ? `Thought for ${formatElapsed(sec)}` : "Thought";
    tb.querySelector(".thinking-label").textContent = label;
    tb.querySelector(".thinking-peek").textContent = "";
    if (curRun) {
      curRun.thought = label;
      updateStepRun(curRun);
    }
  };
  const endRun = () => {
    if (!curRun) return;
    curRun.open = false;
    updateStepRun(curRun);
    curRun = null;
  };
  const openRun = () => {
    if (!curRun) {
      curRun = createStepRun();
      runs.push(curRun);
      turnFlow.appendChild(curRun.el);
    }
    return curRun;
  };
  const newStack = (host) => {
    foldThinking();
    const st = document.createElement("div");
    st.className = "tools-stack";
    host.appendChild(st);
    curToolsStack = st;
    curThinkBody = null;
    curRawThink = "";
    curMdEl = null;
    curRawMd = "";
    return st;
  };

  const ensureThinkingSeg = () => {
    if (curSegType === "thinking" && curThinkBody) return curThinkBody;
    const tb = document.createElement("div");
    tb.className = "thinking-block collapsed";
    tb._at = performance.now();
    tb.innerHTML = `
      <button class="thinking-toggle thinking-head" type="button" aria-expanded="false">
        ${THINK_ICON}
        <span class="thinking-label">Thinking</span>
        <span class="thinking-peek"></span>
        <svg class="thinking-chev" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 6l6 6l-6 6"/></svg>
      </button>
      <div class="thinking-body"></div>
    `;
    const toggle = tb.querySelector(".thinking-toggle");
    toggle.addEventListener("click", () => {
      toggle.setAttribute("aria-expanded", String(!tb.classList.toggle("collapsed")));
    });
    openRun().inner.appendChild(tb);
    curRun.thought = "Thinking";
    updateStepRun(curRun);
    curSegType = "thinking";
    curThinkBody = tb.querySelector(".thinking-body");
    curRawThink = "";
    curToolsStack = null;
    curMdEl = null;
    curRawMd = "";
    return curThinkBody;
  };

  const ensureToolsSeg = () => {
    if (curSegType === "tools" && curToolsStack) return curToolsStack;
    const st = newStack(openRun().inner);
    curSegType = "tools";
    return st;
  };

  const ensureMdSeg = () => {
    if (curSegType === "md" && curMdEl) return curMdEl;
    foldThinking();
    endRun();
    const md = document.createElement("div");
    md.className = "assistant-md";
    turnFlow.appendChild(md);
    curSegType = "md";
    curMdEl = md;
    curRawMd = "";
    curThinkBody = null;
    curRawThink = "";
    curToolsStack = null;
    return md;
  };

  // One row per call, from the first streamed character to the result.
  const addRow = (name, argsText, started, historical = false) => {
    const el = document.createElement("div");
    el.className = `cli-tool-block${historical ? "" : " running"}`;
    el.innerHTML = `
      <button class="cli-tool-head" type="button">
        <span class="cli-tool-ico">${getToolIconSvg(name)}</span>
        <span class="cli-tool-name">${escapeHtml(formatCliToolTitle(name))}</span>
        <span class="cli-tool-arg">${escapeHtml(stripArgName(argsText))}</span>
        <span class="cli-tool-time"></span>
        <span class="cli-tool-chev">&#9656;</span>
      </button>
      <div class="cli-tool-body"></div>
    `;
    el.querySelector(".cli-tool-head").addEventListener("click", () => {
      if (el.classList.contains("expandable")) el.classList.toggle("expanded");
    });
    ensureToolsSeg().appendChild(el);
    const step = { name, target: argsText, done: false };
    curRun.items.push(step);
    const rec = { id: "", name, argsText, el, startedAt: performance.now(), started, done: false, historical, step, run: curRun };
    pendingTools.push(rec);
    updateStepRun(curRun);
    return rec;
  };
  const setRowTarget = (rec, argsText) => {
    if (!argsText) return;
    rec.argsText = rec.step.target = argsText;
    rec.el.querySelector(".cli-tool-arg").textContent = stripArgName(argsText);
  };
  // The row that was announced while the model was still writing this call.
  const announcedRow = (name, argsText, anyTarget) => {
    const key = normalizeToolKey(name);
    const target = projectPath(stripArgName(argsText));
    const waiting = pendingTools.filter((r) => !r.started && !r.done && normalizeToolKey(r.name) === key);
    const near = (r) => {
      const t = projectPath(stripArgName(r.argsText));
      return !t || !target || t.startsWith(target) || target.startsWith(t);
    };
    return waiting.find((r) => projectPath(stripArgName(r.argsText)) === target) || waiting.find(near) || (anyTarget ? waiting[0] : undefined);
  };
  const dropRow = (rec) => {
    rec.done = true;
    rec.el.remove();
    rec.run.items = rec.run.items.filter((it) => it !== rec.step);
    updateStepRun(rec.run);
  };

  const finishRuns = () => {
    pendingTools.filter((r) => !r.done).forEach((r) => {
      if (!r.started) return dropRow(r);
      r.done = true;
      r.step.done = true;
      r.el.classList.remove("running");
      r.el.querySelector(".cli-tool-time").textContent = r.historical ? "" : "stopped";
    });
    foldThinking();
    endRun();
    runs.forEach((run) => {
      run.done = true;
      updateStepRun(run);
    });
  };

  host.appendChild(card);

  return {
    el: card,
    setActivity,
    endActivity,
    appendThinking(chunk) {
      if (!chunk) return;
      if (!curRawThink && !String(chunk).trim()) return;
      activity("Thinking");
      const body = ensureThinkingSeg();
      curRawThink += chunk;
      body.textContent = curRawThink;
      // One line that follows the thought, so nothing below moves while it grows.
      if (live) body.parentElement.querySelector(".thinking-peek").textContent = curRawThink.trim().split(/\n+/).pop().slice(-160);
    },
    streamTool(ev) {
      if (/subagent|^task$/.test(normalizeToolKey(ev.name))) return; // drawn from its own events
      const argsText = String(ev.args || "").trim();
      toolActivity(ev.name, argsText);
      const rec = announcedRow(ev.name, argsText, false) || addRow(ev.name, argsText, false);
      setRowTarget(rec, argsText);
      if (ev.lines > 0) rec.el.querySelector(".cli-tool-time").textContent = `${ev.lines} lines`;
      if (ev.preview) {
        rec.el.classList.add("expandable");
        const body = rec.el.querySelector(".cli-tool-body");
        body.textContent = ev.preview;
        body.scrollTop = body.scrollHeight;
      }
      updateStepRun(rec.run);
      stickToBottom();
    },
    upsertSubagent(ev) {
      activity("Working with subagents");
      const sid = String(ev.id || ev.name || "subagent");
      let el = turnFlow.querySelector(`.cli-tool-block[data-subagent-id="${CSS.escape(sid)}"]`);
      const status = String(ev.status || "running").toLowerCase();
      const running = ["running", "pending", "starting", "working"].includes(status);
      const failed = ["failed", "error", "cancelled"].includes(status);
      if (!el) {
        el = document.createElement("div");
        el.dataset.subagentId = sid;
        el.innerHTML = `
          <button class="cli-tool-head" type="button" title="Open subagent">
            <span class="cli-tool-ico"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="5" r="2.5"/><circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="18" r="2.5"/><path d="M12 7.5v4.5m0 0l-4.5 3.8m4.5 -3.8l4.5 3.8"/></svg></span>
            <span class="cli-tool-name">Subagent ${escapeHtml(ev.role || ev.name || "")}</span>
            <span class="cli-tool-arg"></span>
            <span class="cli-tool-chev">&#9656;</span>
          </button>
        `;
        el.querySelector(".cli-tool-head").addEventListener("click", () => openSubagentInspector(sid));
        if (curSegType !== "subagents") {
          endRun();
          newStack(turnFlow);
          curSegType = "subagents";
        }
        curToolsStack.appendChild(el);
      }
      if (ev.goal) el.dataset.goal = ev.goal;
      el.className = `cli-tool-block subagent-card expandable${running ? " running" : ""}`;
      el.querySelector(".cli-tool-ico").classList.toggle("error", failed);
      // What it is doing now, and afterwards what it was asked to do.
      el.querySelector(".cli-tool-arg").textContent = running && ev.tool && ev.tool !== "thinking" ? `${formatCliToolTitle(ev.tool)} ${ev.arg || ""}`.trim() : el.dataset.goal || String(ev.summary || "");
      stickToBottom();
    },
    startTool(ev) {
      toolActivity(ev.name, formatToolArgsText(ev.args));
      const argsText = formatToolArgsText(ev.args);
      const rec = announcedRow(ev.name || "", argsText, true) || addRow(ev.name || "", argsText, true, Boolean(ev.historical));
      Object.assign(rec, { id: ev.id || "", started: true });
      setRowTarget(rec, argsText);
      rec.el.querySelector(".cli-tool-time").textContent = rec.historical ? "" : "running...";
      updateStepRun(rec.run);
    },
    finishTool(ev) {
      let rec = null;
      if (ev.id) {
        rec = pendingTools.find((r) => r.id === ev.id && !r.done);
      }
      if (!rec) {
        const open = pendingTools.filter((r) => r.started && !r.done);
        const same = open.filter((r) => r.name === (ev.name || ""));
        rec = same.find((r) => r.argsText === formatToolArgsText(ev.args)) || same[0] || open[0];
      }
      if (!rec) return;
      rec.done = true;
      rec.el.classList.remove("running");
      const { el, startedAt, argsText, historical } = rec;
      const ok = ev.ok !== false && ev.result?.success !== false;
      const ico = el.querySelector(".cli-tool-ico");
      if (ico && !ok) ico.classList.add("error");
      const timeEl = el.querySelector(".cli-tool-time");
      if (timeEl) {
        if (!isTimedTool(ev.name)) {
          timeEl.textContent = "";
        } else if (ev.duration_ms) {
          const sec = Number(ev.duration_ms) / 1000;
          timeEl.textContent = sec >= 0.05 ? `${sec.toFixed(1)}s` : "";
        } else if (!historical && !ev.historical) {
          const sec = (performance.now() - startedAt) / 1000;
          timeEl.textContent = sec >= 0.05 ? `${sec.toFixed(1)}s` : "";
        } else {
          timeEl.textContent = "";
        }
      }
      const preview = String(ev.diff?.unified || ev.preview || ev.result?.content || ev.result?.output || ev.result?.error || "").trim();
      const bodyEl = el.querySelector(".cli-tool-body");
      const canExpand = isToolExpandable(ev.name, preview);
      el.classList.toggle("expandable", canExpand);
      if (bodyEl && canExpand) {
        const lines = [];
        if (argsText) lines.push(`> ${formatCliToolTitle(ev.name)} ${stripArgName(argsText)}`);
        if (preview) lines.push(preview);
        bodyEl.textContent = lines.join("\n");
      }
      const lines = countDiff(ev);
      Object.assign(rec.step, { done: true, failed: !ok, ...(ok ? lines : {}) });
      if (historical || ev.historical) rec.run.done = true;
      updateStepRun(rec.run);
      const tLow = String(ev.name || "").toLowerCase();
      if (ok && (tLow === "write" || tLow === "edit" || tLow === "patch" || tLow === "multi_edit" || ev.diff)) {
        const rawPath = String(ev.diff?.path || "").trim() || (() => {
          const pMatch = argsText.match(/path=([^,]+)/i);
          return (pMatch ? pMatch[1] : argsText).trim().replace(/^['"]|['"]$/g, "");
        })();
        const fPath = projectPath(rawPath).replace(/ \(\d+ lines?\)$/, ""); // old transcripts add a line count
        if (fPath && !elsewhere) {
          const entry = {
            path: fPath,
            ...lines,
            unified: String(ev.diff?.unified || preview || ""),
          };
          changedFilesMap.set(fPath, entry);
          if (!(state.sessionChanges instanceof Map)) state.sessionChanges = new Map();
          // The running chat may be off screen; its files stay with it.
          (live && state.running?.away ? state.running.away.files : state.sessionChanges).set(fPath, entry);
          renderSessionCards();
        }
      }
    },
    addShotCapture(cap) {
      const src = String(cap?.data_url || "") || (cap?.path ? imageUrl(cap.path) : "");
      const key = cap?.path || src;
      const taken = pendingTools.filter((r) => /shot|browser|vision/.test(normalizeToolKey(r.name)));
      const rec = taken.findLast((r) => !r.done) || taken.at(-1);
      if (!src || !rec || capturedShots.has(key)) return;
      capturedShots.add(key);
      const label = String(cap.label || "Screenshot");
      // In the open list under its row, in the folded one next to the line.
      [rec.el, rec.run.el].forEach((host) => {
        let strip = host.querySelector(":scope > .step-shots");
        if (!strip) {
          strip = document.createElement("span");
          strip.className = "step-shots";
          host.querySelector(":scope > .cli-tool-head, :scope > .steps-head").after(strip);
        }
        const item = document.createElement("button");
        item.type = "button";
        item.title = label;
        item.innerHTML = `<img src="${escapeHtml(src)}" alt="${escapeHtml(label)}" />`;
        // The live event carries a small copy; the file itself is sharper.
        item.addEventListener("click", () => openImageLightbox(cap.path ? imageUrl(cap.path) : src, label));
        item.querySelector("img").addEventListener("error", () => item.remove());
        strip.appendChild(item);
      });
      stickToBottom();
    },
    showDiff(diff) {
      activity("Preparing changes");
      if (!diff || !diff.path) return;
      changedFilesMap.set(diff.path, {
        path: diff.path,
        added: Number(diff.added || 0),
        removed: Number(diff.removed || 0),
      });
      diffSlot.innerHTML = `
        <div class="diff-preview-card">
          <div class="diff-preview-head">
            <span style="font-family:var(--font-mono);font-size:11.5px;">Diff: ${escapeHtml(diff.path)} (+${diff.added || 0} / -${diff.removed || 0})</span>
            <button class="ed-action-btn compact">Open in Files</button>
          </div>
          <pre class="diff-code">${escapeHtml((diff.unified || "").split("\n").slice(0, 12).join("\n"))}</pre>
        </div>
      `;
      diffSlot.querySelector("button").addEventListener("click", async () => {
        await openSecondaryPanel("files");
        await editor.openFile(diff.path);
      });
    },
    appendToken(tok) {
      activity("Writing");
      const nextRaw = (curSegType === "md" ? curRawMd : "") + tok;
      const cleaned = cleanMessageContent(nextRaw);
      if (curSegType !== "md" && !cleaned) return;
      const md = ensureMdSeg();
      curRawMd = nextRaw;
      setMd(md, cleaned.replace(/(^|\n)\s*!\[[^\n]*$/, (last) => (/\)\s*$/.test(last) ? last : ""))); // no half-written picture
      stickToBottom();
    },
    setDone(finalText = null, word = "Done") {
      endActivity();
      showEnd(word);
      finishRuns();
      if (finalText !== null) {
        const cleanedFinal = cleanMessageContent(finalText);
        if (cleanedFinal) {
          if (curSegType === "md" && curMdEl && curRawMd.trim()) {
            const cleanedCur = cleanMessageContent(curRawMd);
            setMd(curMdEl, cleanedCur || cleanedFinal);
          } else {
            const md = ensureMdSeg();
            curRawMd = finalText;
            setMd(md, cleanedFinal);
          }
        }
      } else if (curSegType === "md" && curMdEl && curRawMd) {
        const cleanedCur = cleanMessageContent(curRawMd);
        setMd(curMdEl, cleanedCur);
      }
      renderFilesChangedCard(fcSlot, changedFilesMap);
    },
    setError(msg) {
      endActivity();
      finishRuns();
      const md = ensureMdSeg();
      md.innerHTML = `<p style="color:var(--accent-red);">${escapeHtml(msg)}</p>`;
    },
  };
}

function syncChatBottomPadding() {
  const msgs = document.getElementById("chat-messages");
  const wrap = document.getElementById("composer-wrap");
  if (!msgs || !wrap) return;
  const h = wrap.offsetHeight || 140;
  msgs.style.paddingBottom = `${Math.max(190, h + 32)}px`;
}

function showComposerChangesBar() {
  state.dockChoice = "changes";
  syncDockPanel();
}

function hideComposerChangesBar() {
  const bar = document.getElementById("composer-changes-bar");
  const wrap = document.getElementById("ctx-changes-wrap");
  if (wrap) wrap.classList.add("hidden");
  if (bar) bar.innerHTML = "";
  syncDockPanel();
}

// Tasks and file changes share one slot above the composer: never both at once.
// Until the user picks one, a running turn shows its tasks and a finished one
// shows the files waiting for review.
function syncDockPanel() {
  const bar = document.getElementById("composer-changes-bar");
  const drawer = document.getElementById("composer-tasks-drawer");
  if (!bar || !drawer) return;
  const hasTasks = !document.getElementById("ctx-tasks-wrap")?.classList.contains("hidden");
  const hasChanges = !document.getElementById("ctx-changes-wrap")?.classList.contains("hidden");
  let open = state.dockChoice;
  if (!open) open = state.isGenerating && hasTasks ? "tasks" : (hasChanges ? "changes" : "none");
  const showTasks = open === "tasks" && hasTasks;
  const showChanges = open === "changes" && hasChanges;
  drawer.classList.toggle("hidden", !showTasks);
  bar.classList.toggle("hidden", !showChanges);
  document.getElementById("btn-ctx-tasks")?.classList.toggle("open", showTasks);
  document.getElementById("btn-ctx-changes")?.classList.toggle("open", showChanges);
  syncChatBottomPadding();
}

function toggleDockPanel(name) {
  const id = name === "tasks" ? "composer-tasks-drawer" : "composer-changes-bar";
  const isOpen = !document.getElementById(id)?.classList.contains("hidden");
  state.dockChoice = isOpen ? "none" : name;
  syncDockPanel();
}

function renderComposerChangesBar(changes) {
  const bar = document.getElementById("composer-changes-bar");
  const wrap = document.getElementById("ctx-changes-wrap");
  const lbl = document.getElementById("ctx-changes-label");
  const btn = document.getElementById("btn-ctx-changes");
  if (!bar) return;
  const list = Array.isArray(changes) && changes.length
    ? changes
    : (Array.isArray(state.turnChanges) ? state.turnChanges : []);
  state.turnChanges = list;
  renderSessionCards();
  if (!list.length) {
    hideComposerChangesBar();
    return;
  }
  if (wrap) wrap.classList.remove("hidden");
  if (lbl) {
    const n = (key) => list.reduce((sum, c) => sum + Number(c[key] || 0), 0);
    lbl.innerHTML = `${list.length} file${list.length === 1 ? "" : "s"} <span class="fc-add">+${n("added")}</span> <span class="fc-del">-${n("removed")}</span>`;
  }
  if (btn && !btn.dataset.chgWired) {
    btn.dataset.chgWired = "1";
    btn.addEventListener("click", () => toggleDockPanel("changes"));
  }
  const totalAdd = list.reduce((s, c) => s + Number(c.added || 0), 0);
  const totalDel = list.reduce((s, c) => s + Number(c.removed || 0), 0);
  const stats = (add, del) =>
    `${add ? `<span class="fc-add">+${add}</span>` : ""}${del ? `<span class="fc-del">-${del}</span>` : ""}`;
  const scrollTop = bar.querySelector(".dock-list")?.scrollTop || 0;
  bar.innerHTML = `
    <div class="dock-head">
      <span class="dock-title">${list.length} file${list.length === 1 ? "" : "s"} changed</span>
      <span class="change-stats">${stats(totalAdd, totalDel)}</span>
      <span class="dock-head-actions">
        <button type="button" class="dock-btn" data-chg-all="revert">Revert all</button>
        <button type="button" class="dock-btn solid" data-chg-all="approve">Accept all</button>
      </span>
    </div>
    <div class="dock-list">
      ${list.map((c) => {
        const p = String(c.path || "");
        const cutAt = Math.max(p.lastIndexOf("/"), p.lastIndexOf("\\")) + 1;
        const created = String(c.action || "modified") === "created";
        return `
          <div class="change-row" data-chg-path="${escapeHtml(p)}">
            <span class="change-kind ${created ? "new" : "modified"}" title="${created ? "New file" : "Modified"}">${created ? "A" : "M"}</span>
            <span class="change-path" title="${escapeHtml(p)}"><span class="change-name">${escapeHtml(p.slice(cutAt))}</span><span class="change-dir">${escapeHtml(p.slice(0, cutAt).replace(/[\\/]$/, ""))}</span></span>
            <span class="change-actions">
              <button type="button" class="dock-btn" data-chg-one="revert" data-chg-target="${escapeHtml(p)}">Revert</button>
              <button type="button" class="dock-btn" data-chg-one="approve" data-chg-target="${escapeHtml(p)}">Accept</button>
            </span>
            <span class="change-stats">${stats(Number(c.added || 0), Number(c.removed || 0))}</span>
          </div>`;
      }).join("")}
    </div>
  `;
  bar.querySelector(".dock-list").scrollTop = scrollTop;
  bar.querySelectorAll("[data-chg-all]").forEach((btn) => {
    btn.addEventListener("click", () => resolveTurnChanges(btn.dataset.chgAll, []));
  });
  bar.querySelectorAll("[data-chg-one]").forEach((btn) => {
    btn.addEventListener("click", () => resolveTurnChanges(btn.dataset.chgOne, [btn.dataset.chgTarget]));
  });
  syncDockPanel();
  stickToBottom();
}

async function resolveTurnChanges(mode, paths) {
  const allPaths = (state.turnChanges || []).map((c) => String(c.path || "")).filter(Boolean);
  const targets = Array.isArray(paths) && paths.length ? paths.filter(Boolean) : allPaths;
  const isAll = !Array.isArray(paths) || !paths.length;
  const url = mode === "revert" ? "/api/agent/changes/revert" : "/api/agent/changes/apply";
  const body = isAll ? { paths: targets, all: true } : { paths: targets };
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (mode === "revert") {
      const done = Array.isArray(data.reverted) && data.reverted.length ? data.reverted : targets;
      if (isAll && !(Array.isArray(data.failed) && data.failed.length)) {
        state.turnChanges = [];
      } else if (done.length) {
        state.turnChanges = (state.turnChanges || []).filter((c) => !done.includes(String(c.path || "")));
      }
      if (Array.isArray(data.failed) && data.failed.length) {
        toast(`Reverted ${done.length}, failed: ${data.failed.join(", ")}`);
      } else {
        toast(`Reverted ${done.length || targets.length} file${(done.length || targets.length) === 1 ? "" : "s"}`);
      }
    } else {
      const approved = Array.isArray(data.approved) && data.approved.length ? data.approved : targets;
      if (isAll) {
        state.turnChanges = [];
      } else if (approved.length) {
        state.turnChanges = (state.turnChanges || []).filter((c) => !approved.includes(String(c.path || "")));
      }
      toast(`Approved ${approved.length || targets.length} file${(approved.length || targets.length) === 1 ? "" : "s"}`);
    }
  } catch (_) {
    toast(`Failed to ${mode} changes`);
  }
  renderComposerChangesBar(state.turnChanges);
  await refreshBootstrap().catch(() => {});
}

const TASK_ICONS = {
  done: `<svg viewBox="0 0 16 16" aria-hidden="true"><circle class="task-fill" cx="8" cy="8" r="7"/><path class="task-check" d="M4.9 8.2l2.1 2.1l4.1-4.4"/></svg>`,
  active: `<svg class="task-spin" viewBox="0 0 16 16" aria-hidden="true"><circle class="task-track" cx="8" cy="8" r="6.25"/><path d="M8 1.75a6.25 6.25 0 0 1 6.25 6.25"/></svg>`,
  pending: `<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.25" stroke-dasharray="2.6 2.3"/></svg>`,
};

function renderComposerTodoBar(todos) {
  const wrap = document.getElementById("ctx-tasks-wrap");
  const lbl = document.getElementById("ctx-tasks-label");
  const cnt = document.getElementById("tasks-pop-count");
  const listEl = document.getElementById("tasks-pop-list");
  if (!wrap || !listEl) return;
  const list = Array.isArray(todos) ? todos : [];
  state.dockTodos = list;
  if (!list.length) {
    wrap.classList.add("hidden");
    listEl.innerHTML = "";
    syncDockPanel();
    return;
  }
  const isDone = (t) => typeof t === "object" && Boolean(t.done || t.completed);
  const doneCount = list.filter(isDone).length;
  // The agent only reports done / not done, so the first open task of a running turn is the current one.
  const current = state.isGenerating ? list.findIndex((t) => !isDone(t)) : -1;
  wrap.classList.remove("hidden");
  if (lbl) lbl.textContent = `Tasks (${doneCount}/${list.length})`;
  if (cnt) cnt.textContent = `${doneCount} of ${list.length}`;
  listEl.innerHTML = list
    .map((t, i) => {
      const text = typeof t === "string" ? t : (t.text || t.title || JSON.stringify(t));
      const status = isDone(t) ? "done" : (i === current ? "active" : "pending");
      return `<div class="todo-bar-row ${status}">${TASK_ICONS[status]}<span>${escapeHtml(text)}</span></div>`;
    })
    .join("");
  listEl.querySelector(".active")?.scrollIntoView({ block: "nearest" });
  syncDockPanel();
}

function showApprovalBar(ev) {
  const bar = document.getElementById("composer-approval-bar");
  const shellFrame = document.querySelector(".composer-shell-frame");
  if (!bar || !ev?.id) return;
  const det = ev.details || {};
  const action = String(det.action || "ask");
  const isAsk = action === "ask";
  const target = String(det.target || det.path || det.file_path || "").trim();
  const title = isAsk
    ? (det.question || "Agent Question")
    : (target && target.toLowerCase() !== action.toLowerCase()
        ? `Approve ${action}: ${target}`
        : `Approve ${action}`);
  let detailTxt = isAsk ? "" : String(det.diff_info || det.cmd || det.path || "").trim();
  if (detailTxt === "+0 lines" || detailTxt === "+0 / -0 lines") detailTxt = "";
  const options = isAsk && Array.isArray(det.options) && det.options.length
    ? det.options
    : ["Allow", "Deny"];

  const cleanup = () => {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    if (shellFrame) shellFrame.classList.remove("hidden");
    document.removeEventListener("keydown", onAprKey);
    syncChatBottomPadding();
  };

  const sendDecision = async (val) => {
    cleanup();
    const decision = isAsk ? val : (val === "Allow" ? "allow" : "deny");
    await fetch("/api/agent/respond", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: ev.id, decision }),
    }).catch(() => {});
  };

  const onAprKey = (ke) => {
    if (bar.classList.contains("hidden")) return;
    if (document.activeElement?.id === "approval-custom-input") return;
    if (ke.key === "Enter" || ke.key === "1") { ke.preventDefault(); sendDecision(options[0]); }
    else if (ke.key === "Escape" || ke.key === "2") { ke.preventDefault(); sendDecision(options[1] || "Deny"); }
  };
  document.addEventListener("keydown", onAprKey);

  // Replace entire composer shell cleanly while awaiting approval (no empty strip underneath!)
  if (shellFrame) shellFrame.classList.add("hidden");
  bar.classList.remove("hidden");
  bar.innerHTML = `
    <div class="approval-title">${escapeHtml(title)}</div>
    ${detailTxt ? `<div class="approval-detail">${escapeHtml(detailTxt)}</div>` : ""}
    <div class="approval-actions">
      ${options
        .map((opt, idx) => `<button type="button" class="ed-action-btn small${idx === 0 ? " primary" : ""}" data-apr-val="${escapeHtml(opt)}">${escapeHtml(opt)}</button>`)
        .join("")}
      ${!isAsk ? `<span style="font-size:11px;color:var(--text-muted);margin-left:auto;">Enter: Allow · Esc: Deny</span>` : ""}
    </div>
    ${isAsk ? `
    <div style="display:flex;gap:6px;margin-top:8px;">
      <input type="text" id="approval-custom-input" class="glass-input" style="flex:1;padding:5px 9px;font-size:12px;" placeholder="Or type a custom answer..." />
      <button type="button" id="approval-custom-send" class="ed-action-btn small primary">Reply</button>
    </div>` : ""}
  `;
  syncChatBottomPadding();
  const cs = document.getElementById("chat-scroll");
  if (cs) cs.scrollTop = cs.scrollHeight;
  bar.querySelectorAll("[data-apr-val]").forEach((btn) => {
    btn.addEventListener("click", () => sendDecision(btn.dataset.aprVal));
  });
  const custIn = document.getElementById("approval-custom-input");
  const custBtn = document.getElementById("approval-custom-send");
  if (custIn && custBtn) {
    const sendCustom = () => {
      const v = custIn.value.trim();
      if (v) sendDecision(v);
    };
    custBtn.addEventListener("click", sendCustom);
    custIn.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        sendCustom();
      }
    });
  }
  syncChatBottomPadding();
}

function setGeneratingUI(isGen) {
  state.isGenerating = Boolean(isGen);
  const btn = document.getElementById("btn-send-prompt");
  if (btn) {
    btn.classList.toggle("is-stopping", state.isGenerating);
    if (state.isGenerating) {
      btn.title = "Stop generating (Esc)";
      btn.innerHTML = `<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><rect x="5" y="5" width="14" height="14" rx="2"/></svg>`;
    } else {
      btn.title = "Send (Enter)";
      btn.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5l0 14"/><path d="M18 11l-6 -6"/><path d="M6 11l6 -6"/></svg>`;
    }
  }
  renderWorkspacesSidebar();
  renderTopbarTabs();
  // Restarts or stops the current task's spinner and picks the panel for this phase.
  renderComposerTodoBar(state.dockTodos);
}

function stopActiveGeneration() {
  if (state.activeStreamReader) {
    try { state.activeStreamReader.cancel(); } catch (_) {}
    state.activeStreamReader = null;
  }
  if (state.activeAbortController) {
    try {
      state.activeAbortController.abort();
    } catch {
      // ignore
    }
    state.activeAbortController = null;
  }
  if (state.activeTurnCard) {
    try { state.activeTurnCard.setDone(null, "Stopped"); } catch (_) {}
    state.activeTurnCard = null;
  }
  state.running = null;
  setGeneratingUI(false);
  renderWorkspacesSidebar();
  toast("Generation stopped");
}

async function dispatchAgentPrompt(promptText, attachedImages = null) {
  const imgsToSend = Array.isArray(attachedImages)
    ? attachedImages
    : (state.attachedImages || []).slice();
  if (!promptText && !imgsToSend.length) return;
  // Sent while a conversation or project still opens: it belongs to that one.
  await opening.catch(() => {});
  await projectReady;
  if (state.isGenerating) return;
  const finalPrompt = promptText || "Describe and analyze the attached image(s).";

  state.attachedImages = [];
  renderPinnedChips();
  closeModelsView();
  document.getElementById("hero-welcome")?.classList.add("hidden-hero");
  appendUserBubble(finalPrompt, "", imgsToSend);

  const curTab = getActiveTabObj();
  if (curTab && !curTab.sessionId) {
    curTab.title = finalPrompt.slice(0, 32) + (finalPrompt.length > 32 ? "..." : "");
    renderTopbarTabs();
  }

setGeneratingUI(true);
  state.dockChoice = null;
  state.turnChanges = [];
  if (typeof hideComposerChangesBar === "function") hideComposerChangesBar();
  const ctrl = new AbortController();
  state.activeAbortController = ctrl;
  renderWorkspacesSidebar();
  const activeMeta = findModelMeta(state.activeProvider, state.activeModel);
  const supportsThinking = Boolean(activeMeta?.thinking && Array.isArray(activeMeta.levels) && activeMeta.levels.length > 0);
  const card = createAssistantTurnCard(activeMeta?.name || state.activeModel, state.mode, supportsThinking, true);
  state.activeTurnCard = card;
  const run = { tabId: curTab?.tabId, sessionId: state.activeSessionId, card, todos: [], changes: [], away: null, context: null };
  state.running = run;
  renderTopbarTabs();
  renderWorkspacesSidebar();

  let receivedAnyEvent = false;
  try {
    const reqBody = JSON.stringify({
      prompt: finalPrompt,
      session_id: state.activeSessionId,
      workdir: state.workdir,
      provider: state.activeProvider,
      model: state.activeModel,
      mode: state.mode,
      thinking_level: state.reasoningLevel,
      pinned_files: state.pinnedFiles,
      images: imgsToSend.map((im) => ({ name: im.name || "image.png", data_url: im.dataUrl })),
      use_live: true,
    });
    let resp = null;
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        resp = await fetch("/api/agent/stream", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: ctrl.signal,
          body: reqBody,
        });
        break;
      } catch (fetchErr) {
        if (fetchErr?.name === "AbortError" || attempt >= 1) throw fetchErr;
        await new Promise((r) => setTimeout(r, 450));
      }
    }
    if (!resp || !resp.ok || !resp.body) {
      throw new Error(`HTTP ${resp ? resp.status : "network"} error`);
    }
    const reader = resp.body.getReader();
    state.activeStreamReader = reader;
    const dec = new TextDecoder();
    let buf = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop() || "";
      for (const rawEv of parts) {
        if (!rawEv.startsWith("data: ")) continue;
        receivedAnyEvent = true;
        const ev = JSON.parse(rawEv.slice(6));
        if (ev.type === "meta" && ev.session_id) {
          run.sessionId = ev.session_id;
          if (!run.away) state.activeSessionId = ev.session_id;
          if (curTab) curTab.sessionId = ev.session_id;
          renderWorkspacesSidebar();
        }
        else if (ev.type === "thinking") card.appendThinking(ev.text || "");
        else if (ev.type === "context") {
          run.context = { messages: ev.messages, chars: 0 };
          paintContextSoon();
        }
        else if (ev.type === "tool_streaming") card.streamTool(ev);
        else if (ev.type === "browser_event") {
          if (ev.running && state.secondaryView !== "browser") {
            openSecondaryPanel("browser");
          }
          applyBrowserState(ev);
        }
        else if (ev.type === "subagent_event") {
          card.upsertSubagent(ev);
          if (state.bootstrap) {
            const list = Array.isArray(state.bootstrap.subagents) ? state.bootstrap.subagents : (state.bootstrap.subagents = []);
            const idxS = list.findIndex((x) => String(x.id || "") === String(ev.id || ""));
            if (idxS >= 0) {
              const prev = list[idxS];
              list[idxS] = {
                ...prev,
                ...ev,
                goal: ev.goal || prev.goal || "",
                output: ev.output || prev.output || "",
                events: (Array.isArray(ev.events) && ev.events.length) ? ev.events : (prev.events || []),
              };
            } else {
              list.unshift(ev);
            }
            renderOrbitPanels();
            if (state.secondaryView === "subagent" && String(state.activeSubagentId || "") === String(ev.id || "")) {
              renderSubagentInspector();
            }
          }
        }
        else if (ev.type === "tool_start") card.startTool(ev);
        else if (ev.type === "tool_finish") {
          card.finishTool(ev);
          stickToBottom();
        }
else if (ev.type === "todo_update") {
          run.todos = ev.todos || [];
          if (!run.away) renderComposerTodoBar(run.todos);
        }
        else if (ev.type === "file_changes") {
          const incoming = Array.isArray(ev.changes) ? ev.changes : [];
          if (ev.turn_id) state.turnChangesTurnId = String(ev.turn_id);
          const merged = [...run.changes];
          for (const ch of incoming) {
            const p = String(ch.path || "");
            if (p && !merged.some((c) => String(c.path || "") === p)) merged.push(ch);
          }
          run.changes = merged;
          if (!run.away) renderComposerChangesBar(merged);
        }
        else if (ev.type === "approval_request") {
          card.setActivity("Waiting for your approval");
          showApprovalBar(ev);
        }
        else if (ev.type === "diff_proposal") card.showDiff(ev.diff);
        else if (ev.type === "shot_captured") card.addShotCapture(ev);
        else if (ev.type === "token") {
          card.appendToken(ev.text || "");
          if (run.context) {
            run.context.chars += (ev.text || "").length;
            paintContextSoon();
          }
        }
else if (ev.type === "done") {
          card.setDone(ev.text || null);
          if (Array.isArray(ev.turn_changes)) {
            run.changes = ev.turn_changes;
            if (ev.turn_id) state.turnChangesTurnId = String(ev.turn_id);
            if (!run.away) {
              state.turnChanges = ev.turn_changes;
              renderComposerChangesBar(ev.turn_changes);
            }
          }
          document.getElementById("composer-approval-bar")?.classList.add("hidden");
          document.querySelector(".composer-shell-frame")?.classList.remove("hidden");
          stickToBottom();
          if (ev.session_id) {
            run.sessionId = ev.session_id;
            if (!run.away) state.activeSessionId = ev.session_id;
            if (curTab) curTab.sessionId = ev.session_id;
          }
        } else if (ev.type === "error") {
          card.setError(ev.message || "Stream error");
          document.getElementById("composer-approval-bar")?.classList.add("hidden");
          document.querySelector(".composer-shell-frame")?.classList.remove("hidden");
        }
      }
    }
    scheduleContextRefresh();
    await refreshBootstrap().catch(() => {});
  } catch (err) {
    if (err?.name === "AbortError") {
      card.setDone(null, "Stopped");
      toast("Generation stopped");
    } else if (/failed to fetch|networkerror|load failed/i.test(String(err?.message || ""))) {
      if (receivedAnyEvent) {
        card.setDone(null, "Interrupted");
        toast("Stream interrupted by bridge");
      } else {
        card.setError("Connection to Desktop bridge failed (Failed to fetch). Ensure CMDAI Desktop is running and retry.");
      }
    } else {
      card.setError(err.message);
    }
  } finally {
    card.endActivity();
    state.activeAbortController = null;
    state.activeStreamReader = null;
    state.activeTurnCard = null;
    if (state.running === run) state.running = null;
    setGeneratingUI(false);
    renderWorkspacesSidebar();
    if (!ctrl.signal.aborted || state.queueSendNow) setTimeout(drainPromptQueue, 0);
    state.queueSendNow = false;
    if (document.hidden) {
      document.title = "\u25CF Done \u00B7 CMDAI CODE";
      document.addEventListener("visibilitychange", () => (document.title = "CMDAI CODE"), { once: true });
    }
  }
}

/* ================= QUEUE, SHELL, SUMMARY =================
   What the CLI input can do besides sending a message. */

const queueHere = () => (state.promptQueue || []).filter((q) => q.tabId === state.activeTabId);

function renderPromptQueue() {
  const host = document.getElementById("composer-queue");
  const items = queueHere();
  host.classList.toggle("hidden", !items.length);
  host.innerHTML = items
    .map((q, i) => `<div class="cq-row"><span class="cq-text" title="${escapeHtml(q.text)}">${escapeHtml(q.text || "Image")}</span><button type="button" data-cq="now" data-i="${i}">Send now</button><button type="button" data-cq="edit" data-i="${i}">Edit</button><button type="button" data-cq="drop" data-i="${i}">Remove</button></div>`)
    .join("");
  host.querySelectorAll("[data-cq]").forEach((b) =>
    b.addEventListener("click", () => {
      const item = items[Number(b.dataset.i)];
      state.promptQueue = state.promptQueue.filter((q) => q !== item);
      if (b.dataset.cq === "now") {
        state.promptQueue.unshift(item);
        if (state.isGenerating) {
          state.queueSendNow = true;
          stopActiveGeneration();
        } else drainPromptQueue();
      } else if (b.dataset.cq === "edit") {
        const inp = document.getElementById("composer-input");
        inp.value = item.text;
        state.attachedImages = item.images;
        renderPinnedChips();
        autoResizeComposer();
        inp.focus();
      }
      renderPromptQueue();
    })
  );
  syncChatBottomPadding();
}

function drainPromptQueue() {
  if (state.isGenerating) return;
  const next = queueHere()[0];
  if (!next) return;
  state.promptQueue = state.promptQueue.filter((q) => q !== next);
  renderPromptQueue();
  dispatchAgentPrompt(next.text, next.images);
}

const promptHistory = { items: JSON.parse(localStorage.getItem("cmdai_prompt_history") || "[]"), at: -1, draft: "" };

function rememberPrompt(text) {
  promptHistory.at = -1;
  if (!text) return;
  promptHistory.items = [...promptHistory.items.filter((t) => t !== text), text].slice(-100);
  localStorage.setItem("cmdai_prompt_history", JSON.stringify(promptHistory.items));
}

// Up and Down walk through sent prompts, but only when the caret can't move further.
function walkPromptHistory(inp, dir) {
  const h = promptHistory;
  const edge = dir < 0 ? !inp.value.slice(0, inp.selectionStart).includes("\n") : !inp.value.slice(inp.selectionEnd).includes("\n");
  if (!edge || (h.at < 0 && (dir > 0 || !h.items.length))) return false;
  if (h.at < 0) {
    h.draft = inp.value;
    h.at = h.items.length;
  }
  h.at = Math.max(0, h.at + dir);
  if (h.at >= h.items.length) h.at = -1;
  inp.value = h.at < 0 ? h.draft : h.items[h.at];
  autoResizeComposer();
  inp.setSelectionRange(inp.value.length, inp.value.length);
  return true;
}

async function runShellLine(command) {
  document.getElementById("hero-welcome").classList.add("hidden-hero");
  appendUserBubble(`!${command}`, "", []);
  const card = createAssistantTurnCard("Terminal", "shell", false, true);
  setGeneratingUI(true);
  card.startTool({ id: "sh", name: "command", args: { command } });
  try {
    const r = await fetch("/api/terminal/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ command }) });
    const d = await r.json();
    const out = [d.stdout, d.stderr].filter(Boolean).join("\n").trim() || d.detail || "(No output)";
    card.finishTool({ id: "sh", name: "command", ok: Boolean(d.ok), preview: out === "(No output)" ? "No output" : out, duration_ms: d.duration_ms });
    card.setDone(null);
    const run = card.el.querySelector(".steps")?._run;
    if (run) {
      if (run.el.classList.contains("folded")) run.user = false;
      applyStepFold(run);
      run.el.querySelector(".cli-tool-block").classList.add("expanded");
    }
  } catch (err) {
    card.setError(`Couldn't run the command: ${err.message}`);
  } finally {
    setGeneratingUI(false);
    drainPromptQueue();
  }
}

async function summarizeChat(focus = "") {
  if (!state.activeSessionId || !document.querySelector("#chat-messages > *")) {
    toast("There's no conversation to summarize yet");
    return false;
  }
  const card = createAssistantTurnCard(findModelMeta(state.activeProvider, state.activeModel)?.name || state.activeModel, "summary", false, true);
  card.setActivity("Summarizing the conversation");
  setGeneratingUI(true);
  try {
    const r = await fetch(`/api/sessions/${encodeURIComponent(state.activeSessionId)}/summarize`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ focus, provider: state.activeProvider, model: state.activeModel }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || "The conversation couldn't be summarized");
    card.setDone(d.summary);
    toast("Context freed. The conversation continues from this summary.", "ok");
    scheduleContextRefresh();
    return true;
  } catch (err) {
    card.setError(err.message);
    return false;
  } finally {
    setGeneratingUI(false);
  }
}

async function loadCustomCommands() {
  const d = await fetch("/api/extensions/custom").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  state.customCommands = (d?.commands || []).map((c) => ({ cmd: c.name, icon: "sparkles", desc: c.description || "Custom command" }));
}

async function sendPrompt() {
  const inp = document.getElementById("composer-input");
  const raw = (inp?.value || "").trim();
  const hasImgs = (state.attachedImages || []).length > 0;
  if (!raw && !hasImgs) return;
  rememberPrompt(raw);

  if (raw.startsWith("/")) {
    const handled = await runSlashCommand(raw);
    if (handled) {
      inp.value = "";
      autoResizeComposer();
      return;
    }
  }

  inp.value = "";
  autoResizeComposer();

  if (state.isGenerating) {
    state.promptQueue = [...(state.promptQueue || []), { text: raw, images: state.attachedImages || [], tabId: state.activeTabId }];
    state.attachedImages = [];
    renderPinnedChips();
    renderPromptQueue();
    return;
  }
  if (/^(!|\$ )/.test(raw) && raw.replace(/^(!|\$ )/, "").trim()) return runShellLine(raw.replace(/^(!|\$ )/, "").trim());
  // Same limit as the CLI: summarize before the context runs out.
  const ctx = state.contextInfo;
  if (ctx?.compact_at && ctx.pct >= ctx.compact_at && state.activeSessionId) await summarizeChat();

  // Immediately show the new session tile in the sidebar under the active project / Without Project
  if (raw && (!state.activeSessionId || !(state.sessions || []).some((s) => s.id === state.activeSessionId))) {
    const tempId = state.activeSessionId || `pending_${Date.now()}`;
    state.activeSessionId = tempId;
    const isScratch = Boolean(state.scratchNoProject);
    state.sessions = [
      {
        id: tempId,
        title: raw.slice(0, 42),
        directory: isScratch ? "__scratch__" : (state.workdir || ""),
        dir_name: isScratch ? "Without Project" : "",
        scratch_no_project: isScratch,
        updated_at: "just now",
      },
      ...(state.sessions || []).filter((s) => s.id !== tempId),
    ];
    state.expandedWorkspaces.add(isScratch ? "__scratch__" : normalizePathKey(state.workdir));
    renderWorkspacesSidebar();
  }

  await dispatchAgentPrompt(raw);
}

/* ================= SETTINGS & PROJECT PANES ================= */

function openSettingsAtTab(tabId) {
  document.getElementById("settings-overlay")?.classList.remove("hidden");
  document.querySelectorAll(".settings-tab").forEach((t) => t.classList.remove("active"));
  document.querySelectorAll(".settings-pane").forEach((p) => p.classList.remove("active"));
  document.querySelector(`.settings-tab[data-stab="${tabId}"]`)?.classList.add("active");
  document.getElementById(`stab-${tabId}`)?.classList.add("active");
  if (tabId === "permissions") loadToolsCatalog();
  if (tabId === "usage") loadUsage();
  if (tabId === "oauth") loadOauthPane();
  if (tabId === "automations") loadAutomationsSettings();
}

function openRulesModal() {
  document.getElementById("settings-overlay")?.classList.add("hidden");
  document.getElementById("rules-overlay")?.classList.remove("hidden");
  return loadRulesStudio();
}

function closeRulesModal() {
  document.getElementById("rules-overlay")?.classList.add("hidden");
}

const rulesStudioState = {
  data: null,
  dirty: false,
};

const _RULES_SNIPPETS = {
  build: "\n## Build & Test Commands\n- Run tests: `pytest`\n- Build: ``\n",
  style: "\n## Code Style & Conventions\n- Keep functions concise and single-purpose.\n- Reuse existing helpers instead of duplicating logic.\n",
  safety: "\n## Safety & Constraints\n- Never commit secrets, `.env` files, or API keys.\n- Ask before destructive changes or deleting user data.\n",
  language: "\n## Language & Communication\n- Respond in Polish; write code, symbols, and commit messages in English.\n",
};

function _estimateRuleTokens(text) {
  const cleaned = String(text || "").trim();
  if (!cleaned) return 0;
  return Math.max(1, Math.floor(cleaned.length / 4));
}

function updateRulesTokenBadge() {
  const badge = document.getElementById("rules-token-badge");
  if (!badge) return;
  const ta = document.getElementById("rules-editor-textarea");
  const val = ta ? ta.value : "";
  const tok = _estimateRuleTokens(val);
  badge.textContent = `~${tok} tok · ${val.length} chars`;
  badge.classList.toggle("warn", tok > 2000);
}

async function loadRulesStudio() {
  const statusEl = document.getElementById("rules-save-status");
  const pathEl = document.getElementById("rules-file-path");
  const ta = document.getElementById("rules-editor-textarea");
  try {
    const resp = await fetch("/api/rules");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    rulesStudioState.data = data;
    rulesStudioState.dirty = false;
    if (pathEl) {
      const rawP = data.path || "AGENTS.md";
      pathEl.textContent = data.exists ? rawP : `${rawP} (not created yet)`;
      pathEl.title = rawP;
    }
    if (ta) {
      ta.value = data.content || "";
      ta.focus();
    }
    if (statusEl) statusEl.textContent = "";
    updateRulesTokenBadge();
  } catch (err) {
    if (statusEl) statusEl.textContent = `Could not load AGENTS.md: ${err?.message || err}`;
  }
}

async function saveRulesStudio() {
  const ta = document.getElementById("rules-editor-textarea");
  const pathEl = document.getElementById("rules-file-path");
  const content = ta ? ta.value : "";
  const statusEl = document.getElementById("rules-save-status");
  if (statusEl) statusEl.textContent = "Saving...";
  try {
    const resp = await fetch("/api/rules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content }),
    });
    if (!resp.ok) {
      const errData = await resp.json().catch(() => ({}));
      throw new Error(errData.detail || `HTTP ${resp.status}`);
    }
    const data = await resp.json();
    rulesStudioState.data = data;
    rulesStudioState.dirty = false;
    if (pathEl) {
      const rawP = data.path || "AGENTS.md";
      pathEl.textContent = data.exists ? rawP : `${rawP} (not created yet)`;
      pathEl.title = rawP;
    }
    updateRulesTokenBadge();
    if (statusEl) statusEl.textContent = "Saved AGENTS.md — applies on next message.";
    toast("AGENTS.md saved");
  } catch (err) {
    if (statusEl) statusEl.textContent = `Save failed: ${err?.message || err}`;
  }
}

function insertRulesSnippet(kind) {
  const snippet = _RULES_SNIPPETS[kind];
  const ta = document.getElementById("rules-editor-textarea");
  if (!snippet || !ta) return;
  const cur = ta.value;
  const sep = cur.length > 0 && !cur.endsWith("\n") ? "\n" : "";
  ta.value = cur + sep + snippet.replace(/^\n/, "");
  rulesStudioState.dirty = true;
  updateRulesTokenBadge();
  ta.focus();
}

async function runSlashCommand(rawInput) {
  const tokens = rawInput.trim().split(/\s+/);
  const cmd = (tokens[0] || "").toLowerCase();
  const arg = tokens.slice(1).join(" ").trim();

  switch (cmd) {
    case "/new":
      startNewConversation(true);
      toast("Started new conversation");
      return true;
    case "/help":
      openSettingsAtTab("shortcuts");
      return true;
    case "/models":
      openModelsView("show_in_input");
      return true;
    case "/hf":
      openModelsView("hf");
      return true;
    case "/pull":
    case "/installmodels":
      openModelsView("hf");
      return true;
    case "/voice":
    case "/voicemodel":
      openModelsView("voice");
      return true;
    case "/loader":
      openModelsView("engine");
      return true;
    case "/modelinfo": {
      const m = await ensureModelMeta(state.activeProvider, state.activeModel);
      toast(`${m?.name || state.activeModel} · thinking=${m?.thinking ? state.reasoningLevel : "no"} · source=${m?.source || "catalog"}`);
      return true;
    }
    case "/mode": {
      const target = arg.toLowerCase();
      if (["auto", "plan", "code"].includes(target)) {
        state.mode = normalizeMode(target);
        updateModeUI();
        await fetch("/api/settings/general", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode: state.mode }),
        }).catch(() => {});
        toast(`Agent mode: ${state.mode}`);
      } else {
        await cycleAgentMode();
      }
      return true;
    }
    case "/thinking": {
      const lvl = arg.toLowerCase();
      const offered = findModelMeta(state.activeProvider, state.activeModel).levels || [];
      if (lvl === "off" || offered.includes(lvl)) {
        state.reasoningLevel = lvl;
        await fetch("/api/settings/general", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reasoning_level: lvl }),
        }).catch(() => {});
        syncReasoningUI(findModelMeta(state.activeProvider, state.activeModel));
        toast(`Thinking level: ${lvl}`);
      } else {
        await cycleThinkingLevel();
      }
      return true;
    }
    case "/plan":
      state.mode = "plan";
      updateModeUI();
      await fetch("/api/settings/general", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "plan" }),
      }).catch(() => {});
      if (arg) await dispatchAgentPrompt(arg);
      else await openPlanModal();
      return true;
    case "/sessions":
      document.getElementById("left-sidebar")?.classList.remove("collapsed");
      document.getElementById("btn-expand-sidebar")?.classList.add("hidden");
      toast(`${state.sessions.length} conversations across ${state.workspaces.length} projects`);
      return true;
    case "/tunel":
    case "/tunnel":
      if (arg.toLowerCase() === "stop") await stopShareTunnels();
      else await openShareTunnelModal("tunnel");
      return true;
    case "/share":
      await openShareTunnelModal("share");
      return true;
    case "/spectate":
    case "/live":
      if (arg.toLowerCase() === "stop") await stopShareTunnels();
      else await openShareTunnelModal("live");
      return true;
    case "/unshare":
      await stopShareTunnels();
      return true;
    case "/browser": {
      const sub = arg.toLowerCase();
      if (!sub || sub === "status") {
        await openSecondaryPanel("browser");
      } else if (sub === "on" || sub === "off") {
        const enabled = sub === "on";
        const resp = await fetch("/api/settings/general", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ browser_enabled: enabled }),
        });
        if (resp.ok) {
          const data = await resp.json();
          if (state.bootstrap) state.bootstrap.general_settings = data.general_settings;
          applyGeneralSettingsToModal(data.general_settings || {});
        }
        toast(`Browser Control ${enabled ? "enabled" : "disabled"}`);
      } else if (sub === "close") {
        const res = await fetch("/api/browser/close", { method: "POST" });
        if (res.ok) applyBrowserState({ running: false, has_frame: false, console_logs: [], console_errors: 0 });
        toast("Headless browser closed");
      } else if (sub.startsWith("open ")) {
        const url = arg.slice(5).trim();
        await openSecondaryPanel("browser");
        if (url) {
          const res = await fetch("/api/browser/open", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url }),
          });
          const data = await res.json().catch(() => ({}));
          if (data.state) applyBrowserState(data.state);
          if (!data.ok && data.error) toast(data.error);
        }
      } else {
        await openSecondaryPanel("browser");
      }
      return true;
    }
    case "/bg":
      await openSecondaryPanel("tasks");
      return true;
    case "/todo":
      if (arg) await dispatchAgentPrompt(arg);
      else toggleComposerPopover("popover-tasks", true, true);
      return true;
    case "/files":
    case "/editor":
      await openSecondaryPanel("files");
      return true;
    case "/diff":
    case "/review":
      await openSecondaryPanel("review");
      return true;
    case "/revert":
    case "/checkpoints":
      await openSecondaryPanel("checkpoints");
      toast("Checkpoints opened — select a snapshot to revert");
      return true;
    case "/branch":
    case "/git":
      await openBranchPopover();
      return true;
    case "/worktree":
      await openBranchPopover();
      return true;
    case "/side":
      await toggleSideChat(arg);
      return true;
    case "/commit":
      await dispatchAgentPrompt("Inspect git status and git diff, then propose a concise conventional commit message.");
      return true;
    case "/summarize":
      if (state.isGenerating) toast("Wait for the reply to finish, then summarize");
      else await summarizeChat(arg);
      return true;
    case "/ctx":
      openContextPopover();
      ctxPinned = true;
      return true;
    case "/map":
      await openSecondaryPanel("map");
      return true;
    case "/status":
    case "/stats":
      openContextPopover();
      ctxPinned = true;
      return true;
    case "/settings":
    case "/params":
      openSettingsAtTab("appearance");
      return true;
    case "/updatesettings":
      openSettingsAtTab("updates");
      return true;
    case "/tools":
      openSettingsAtTab("permissions");
      return true;
    case "/add":
      if (arg) {
        togglePinnedFile(arg, true);
      } else {
        const inp = document.getElementById("composer-input");
        if (inp) {
          inp.value = "@";
          inp.focus();
          updateAutocomplete();
        }
      }
      return true;
    case "/drop": {
      if (arg) {
        const needle = arg.replace(/^@/, "").trim().toLowerCase();
        const dropped = [];
        state.pinnedFiles = (state.pinnedFiles || []).filter((p) => {
          const norm = String(p || "").toLowerCase();
          const base = norm.split("/").pop();
          const match = norm === needle || norm.endsWith(`/${needle}`) || base === needle;
          if (match) dropped.push(p);
          return !match;
        });
        state.attachedImages = (state.attachedImages || []).filter((img) => {
          const nm = String(img?.name || "").toLowerCase();
          const match = nm === needle || nm.includes(needle);
          if (match) dropped.push(img.name || "image");
          return !match;
        });
        renderPinnedChips();
        syncChatBottomPadding();
        if (dropped.length) toast(`Dropped ${dropped.length} item(s): ${dropped.join(", ")}`);
        else toast(`No attached file or image matching "${arg}"`);
      } else {
        const total = (state.pinnedFiles?.length || 0) + (state.attachedImages?.length || 0);
        if (!total) {
          toast("No pinned files or images to drop (use @ to pin a file or drop an image)");
        } else {
          state.pinnedFiles = [];
          state.attachedImages = [];
          renderPinnedChips();
          syncChatBottomPadding();
          toast(`Dropped ${total} attached item(s) from context`);
        }
      }
      return true;
    }
    case "/mcp":
      openSettingsAtTab("mcp");
      return true;
    case "/system":
      await openSystemPromptModal();
      return true;
    case "/custom":
      await openCustomCommandsModal();
      return true;
    case "/plugins":
      await openPluginsModal();
      return true;
    case "/oauth":
      openSettingsAtTab("oauth");
      return true;
    case "/loop": {
      const lm = document.getElementById("loop-modal");
      const inp = document.getElementById("loop-prompt-input");
      if (inp) inp.value = arg || "";
      if (lm) lm.style.display = "flex";
      return true;
    }
    case "/activity":
    case "/usage":
      openSettingsAtTab("usage");
      return true;
    case "/memory":
      await openMemoryModal();
      return true;
    case "/rules":
    case "/agents":
      await openRulesModal();
      return true;
    case "/changelog":
      await openReleasesModal();
      return true;
    case "/update":
      await openUpdateModal();
      return true;
    case "/cd":
      if (arg) await switchWorkspacePath(arg);
      else openNewProjectDialog();
      return true;
    case "/terminal":
      await openSecondaryPanel("terminal");
      return true;
    case "/exit":
      closeSecondaryPanel();
      closeModelsView();
      closeAllComposerPopovers();
      closeAllParityModals();
      toast("Closed panels and modals");
      return true;
    default: {
      if (!(state.customCommands || []).some((c) => c.cmd === cmd) || state.isGenerating) return false;
      const d = await fetch("/api/extensions/custom/expand", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: cmd, arg }) }).then((r) => r.json()).catch(() => null);
      if (!d?.ok) return false;
      await dispatchAgentPrompt(d.prompt);
      return true;
    }
  }
}

async function cycleAgentMode() {
  const idx = MODE_ORDER.indexOf(state.mode);
  state.mode = MODE_ORDER[(idx + 1) % MODE_ORDER.length];
  updateModeUI();
  await saveActiveModelSettings(state.activeProvider, state.activeModel);
  toast(`Agent mode: ${state.mode}`);
}

async function cycleThinkingLevel() {
  const meta = await ensureModelMeta(state.activeProvider, state.activeModel);
  if (!meta?.thinking || !meta.levels?.length) {
    toast(`${meta?.name || state.activeModel} does not support thinking`);
    return;
  }
  const idx = meta.levels.indexOf(state.reasoningLevel);
  state.reasoningLevel = meta.levels[(idx + 1) % meta.levels.length];
  await saveActiveModelSettings(state.activeProvider, state.activeModel);
  syncReasoningUI(meta);
  toast(`Thinking effort: ${state.reasoningLevel}`);
}

// Choosing a project: the label changes at once, and a chat of another project stays in its own tab.
async function pickProject(path) {
  closeAllComposerPopovers();
  if (normalizePathKey(path) === normalizePathKey(state.workdir) && !state.scratchNoProject) return true;
  if (state.isGenerating) {
    toast("Wait for the reply to finish, then switch the project");
    return false;
  }
  const label = document.getElementById("ctx-workdir-label");
  const before = label.textContent;
  label.textContent = projectDisplayName((state.workspaces || []).find((w) => normalizePathKey(w.path) === normalizePathKey(path)) || { path, name: path.split(/[\\/]/).filter(Boolean).pop() });
  label.parentElement.classList.add("busy");
  const ok = await switchWorkspacePath(path).catch(() => false);
  label.parentElement.classList.remove("busy");
  if (!ok) label.textContent = before;
  else if (document.querySelector("#chat-messages > *")) startNewConversation(true);
  return ok;
}

function populateWorkdirPopover() {
  const list = document.getElementById("workdir-options-list");
  const secLbl = document.getElementById("wd-pop-section-label");
  const searchInp = document.getElementById("workdir-search-input");
  if (!list) return;
  const q = (searchInp?.value || "").trim().toLowerCase();
  const allWs = state.workspaces || [];
  const activeKey = normalizePathKey(state.workdir);

  let items = [];
  if (q) {
    if (secLbl) secLbl.textContent = "Matching Projects";
    items = allWs.filter((w) => {
      const disp = projectDisplayName(w).toLowerCase();
      const pth = String(w.path || "").toLowerCase();
      return disp.includes(q) || pth.includes(q);
    });
  } else {
    if (secLbl) secLbl.textContent = "Recent";
    const byKey = new Map(allWs.map((w) => [normalizePathKey(w.path), w]));
    const ordered = [];
    const seen = new Set();
    for (const rp of state.recentWorkspaces || []) {
      const k = normalizePathKey(rp);
      if (k && byKey.has(k) && !seen.has(k)) {
        seen.add(k);
        ordered.push(byKey.get(k));
      }
    }
    for (const w of allWs) {
      const k = normalizePathKey(w.path);
      if (k && !seen.has(k)) {
        seen.add(k);
        ordered.push(w);
      }
    }
    items = ordered;
  }

  list.innerHTML = "";
  if (!items.length) {
    list.innerHTML = `<div class="ws-empty-msg">No matching projects</div>`;
    return;
  }

  items.forEach((w) => {
    const active = normalizePathKey(w.path) === activeKey;
    const row = document.createElement("button");
    row.type = "button";
    row.className = `wd-row${active ? " active" : ""}`;
    row.title = w.path;
    row.innerHTML = `<span class="wd-ico">${PROJ_ICON}</span><span class="wd-text"><b>${escapeHtml(projectDisplayName(w))}</b><small>${escapeHtml(w.path)}</small></span>${active ? '<svg class="wd-check" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-label="Open now"><path d="M5 12l5 5l10 -10"/></svg>' : ""}`;
    row.addEventListener("click", (e) => {
      e.stopPropagation();
      pickProject(w.path);
    });
    list.appendChild(row);
  });
}

async function populateBranchPopover() {
  const list = document.getElementById("branch-options-list");
  const changed = document.getElementById("branch-changed-files");
  const commitLbl = document.getElementById("branch-pop-commit");
  if (!list) return;
  const resp = await fetch("/api/git/info");
  const git = await resp.json();
  if (!git.is_repo) {
    if (commitLbl) commitLbl.textContent = "no git";
    list.innerHTML = `
      <div class="git-init-box">
        <div>No Git repository in this workspace folder.</div>
        <button id="btn-pop-git-init" class="ed-action-btn primary small" type="button">Initialize Git Repository (git init)</button>
      </div>
    `;
    if (changed) changed.innerHTML = "";
    list.querySelector("#btn-pop-git-init")?.addEventListener("click", async (e) => {
      e.stopPropagation();
      const res = await fetch("/api/git/init", { method: "POST" });
      if (res.ok) {
        await refreshBootstrap();
        await populateBranchPopover();
        toast("Initialized Git repository");
      } else {
        const er = await res.json().catch(() => ({}));
        toast(er.detail || "git init failed");
      }
    });
    return;
  }

  if (commitLbl) commitLbl.textContent = `HEAD ${git.commit || ""}`;
  list.innerHTML = "";
  (git.branches || ["main"]).forEach((br) => {
    const btn = document.createElement("button");
    btn.className = `pop-opt-row${br === git.branch ? " active" : ""}`;
    btn.innerHTML = `<span>${escapeHtml(br)}</span><span>${br === git.branch ? "active" : ""}</span>`;
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const res = await fetch("/api/git/checkout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ branch: br }),
      });
      if (res.ok) {
        await refreshBootstrap();
        closeAllComposerPopovers();
        toast(`Switched branch to ${br}`);
      } else {
        const er = await res.json().catch(() => ({}));
        toast(er.detail || "Checkout failed");
      }
    });
    list.appendChild(btn);
  });

  const newBrForm = document.createElement("div");
  newBrForm.className = "pop-inline-form";
  newBrForm.innerHTML = `<input type="text" placeholder="New branch name..." /><button class="ed-action-btn compact" type="button">Create</button>`;
  const nbInp = newBrForm.querySelector("input");
  const nbBtn = newBrForm.querySelector("button");
  const createBranch = async (e) => {
    e?.stopPropagation();
    const bName = (nbInp?.value || "").trim();
    if (!bName) return;
    const res = await fetch("/api/git/create_branch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ branch: bName }),
    });
    if (res.ok) {
      await refreshBootstrap();
      await populateBranchPopover();
      toast(`Created branch ${bName}`);
    } else {
      const er = await res.json().catch(() => ({}));
      toast(er.detail || "Branch creation failed");
    }
  };
  nbBtn?.addEventListener("click", createBranch);
  nbInp?.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Enter") createBranch(e);
  });
  nbInp?.addEventListener("click", (e) => e.stopPropagation());
  list.appendChild(newBrForm);
  await populateWorktrees();
}

async function selectActiveModel(providerId, modelId, explicitReasoning = null) {
  state.activeProvider = providerId;
  state.activeModel = modelId;
  state.selectedProvider = providerId;
  if (explicitReasoning) state.reasoningLevel = explicitReasoning;
  state.visibleModels.add(modelKey(providerId, modelId));
  localStorage.setItem("cmdai_visible_models", JSON.stringify(Array.from(state.visibleModels)));

  const ms = state.bootstrap?.models_state;
  if (ms) Object.assign(ms, { active_provider: providerId, active_model: modelId });
  syncReasoningUI(findModelMeta(providerId, modelId));
  updateModelLabels();

  const freshMeta = await ensureModelMeta(providerId, modelId);
  if (providerId !== state.activeProvider || modelId !== state.activeModel) return; // picked another one meanwhile
  syncReasoningUI(freshMeta);
  updateModelLabels();
  await saveActiveModelSettings(providerId, modelId);
  toast(`Model: ${freshMeta?.name || modelId}${explicitReasoning ? ` (${explicitReasoning})` : ""}`);
}

async function persistVisibleModels() {
  const arr = Array.from(state.visibleModels);
  localStorage.setItem("cmdai_visible_models", JSON.stringify(arr));
  try {
    await fetch("/api/settings/general", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visible_models: arr }),
    });
  } catch {
    // non-fatal
  }
}

async function toggleModelVisibility(providerId, modelId, forceVisible = null) {
  const k = modelKey(providerId, modelId);
  const next = forceVisible !== null ? forceVisible : !state.visibleModels.has(k);
  if (next) state.visibleModels.add(k);
  else state.visibleModels.delete(k);
  const vc = document.getElementById("models-visible-count");
  if (vc) vc.textContent = String(pickerCount());
  await persistVisibleModels();
}

/* Antigravity-Style Model Picker Directly Above Model Button with Hover Submenu */
function populateModelPopover() {
  renderModelMenu(document.getElementById("popover-model"), {
    provider: state.activeProvider,
    model: state.activeModel,
    level: state.reasoningLevel,
    pick: (p, m, lvl) => selectActiveModel(p, m, lvl),
  });
}

/* Used by the main and the side chat. `lead` is an optional first row. */
function renderModelMenu(popBox, { provider: curProvider, model: curModel, level: curLevel, pick, lead = null }) {
  const listHost = popBox.querySelector(".pop-models-list");
  const submenu = popBox.querySelector(".hover-flyout-submenu");
  const providers = connectedProviders();
  if (submenu) submenu.classList.add("hidden");
  listHost.innerHTML = "";
  const check = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12l5 5l10 -10"/></svg>`;
  if (lead) {
    const row = document.createElement("button");
    row.type = "button";
    row.className = `model-opt-row${lead.active ? " active" : ""}`;
    row.innerHTML = `<div class="model-opt-main"><span class="model-opt-title">${escapeHtml(lead.label)}</span></div>${lead.active ? `<div class="model-opt-caps">${check}</div>` : ""}`;
    row.addEventListener("mouseenter", () => submenu?.classList.add("hidden"));
    row.addEventListener("click", (e) => {
      e.stopPropagation();
      lead.pick();
      closeAllComposerPopovers();
    });
    listHost.appendChild(row);
  }
  const activeKey = modelKey(curProvider, curModel);

  const allPairs = providers.flatMap((p) =>
    (p.models || [])
      .filter((m) => !m.is_placeholder)
      .map((m) => ({ provider: p, model: m, key: modelKey(p.id, m.id) }))
  );

  const candidates = allPairs.filter(({ key }) => state.visibleModels.has(key) || key === activeKey);
  if (candidates.length === 0 && curModel) {
    const prov = providers.find((p) => p.id === curProvider) || { id: curProvider, name: curProvider };
    candidates.push({ provider: prov, model: findModelMeta(curProvider, curModel), key: activeKey });
  }

  candidates.forEach(({ provider, model }) => {
    const isActive = !lead?.active && provider.id === curProvider && model.id === curModel;
    const hasThinking = Boolean(model.thinking && Array.isArray(model.levels) && model.levels.length > 0);
    const curEff = isActive ? curLevel : (model.default_level || "medium");

    const row = document.createElement("button");
    row.className = `model-opt-row${isActive ? " active" : ""}`;
    row.innerHTML = `
      <div class="model-opt-main">
        <span class="model-opt-title">${escapeHtml(model.name || model.id)}</span>
        ${hasThinking ? `<span class="model-opt-effort">${escapeHtml(formatCapLabel(curEff))}</span>` : ""}
      </div>
      <div class="model-opt-caps">
        ${renderCapabilityIcons(model)}
        ${isActive ? `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12l5 5l10 -10"/></svg>` : ""}
        ${hasThinking ? `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="var(--text-muted)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6l-6 6"/></svg>` : ""}
      </div>
    `;

    // Kept on the submenu: rows are redrawn, its listeners are not.
    const cancelHide = () => clearTimeout(submenu?._hideTimer);
    if (submenu && !submenu.dataset.hoverBound) {
      submenu.dataset.hoverBound = "1";
      submenu.addEventListener("mouseenter", cancelHide);
      submenu.addEventListener("mouseleave", () => {
        submenu._hideTimer = setTimeout(() => submenu.classList.add("hidden"), 110);
      });
    }

    row.addEventListener("mouseenter", () => {
      cancelHide();
      listHost.querySelectorAll(".model-opt-row").forEach((r) => r.classList.remove("hovered"));
      row.classList.add("hovered");
      if (!submenu) return;
      if (!hasThinking) {
        submenu._hideTimer = setTimeout(() => submenu.classList.add("hidden"), 80);
        return;
      }
      submenu.innerHTML = "";
      model.levels.forEach((lvl) => {
        const subRow = document.createElement("button");
        const isSubAct = isActive && curLevel === lvl;
        subRow.className = `flyout-row${isSubAct ? " active" : ""}`;
        subRow.innerHTML = `
          <span>${escapeHtml(formatCapLabel(lvl))}</span>
          ${isSubAct ? `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12l5 5l10 -10"/></svg>` : ""}
        `;
        subRow.addEventListener("click", async (e) => {
          e.stopPropagation();
          closeAllComposerPopovers();
          await pick(provider.id, model.id, lvl);
        });
        submenu.appendChild(subRow);
      });
      const relTop = Math.max(4, row.offsetTop - listHost.scrollTop + listHost.offsetTop);
      submenu.style.top = `${relTop}px`;
      submenu.classList.remove("hidden");
      if (popBox) {
        const popRect = popBox.getBoundingClientRect();
        const subH = submenu.offsetHeight || 160;
        const maxTop = Math.max(4, popBox.clientHeight - subH - 6);
        const clampedTop = Math.min(relTop, maxTop);
        const overflowBottom = popRect.top + clampedTop + subH - (window.innerHeight - 10);
        submenu.style.top = `${Math.max(-40, Math.round(clampedTop - Math.max(0, overflowBottom)))}px`;
      }
    });

    row.addEventListener("click", async (e) => {
      e.stopPropagation();
      closeAllComposerPopovers();
      await pick(provider.id, model.id);
    });

    listHost.appendChild(row);
  });
}

function populateThinkingPopover() {
  const host = document.getElementById("pop-thinking-options");
  if (!host) return;
  const meta = findModelMeta(state.activeProvider, state.activeModel);
  const levels = meta?.levels?.length ? meta.levels : ["low", "medium", "high"];
  host.innerHTML = "";
  levels.forEach((lvl) => {
    const btn = document.createElement("button");
    const isAct = state.reasoningLevel === lvl;
    btn.className = `flyout-row${isAct ? " active" : ""}`;
    btn.innerHTML = `
      <span>${escapeHtml(formatCapLabel(lvl))}</span>
      ${isAct ? `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12l5 5l10 -10"/></svg>` : ""}
    `;
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      state.reasoningLevel = lvl;
      syncReasoningUI(meta);
      closeAllComposerPopovers();
      await saveActiveModelSettings(state.activeProvider, state.activeModel);
      toast(`Thinking: ${formatCapLabel(lvl)}`);
    });
    host.appendChild(btn);
  });
}

/* ================= MODELS (picker, providers, orchestrator, local engine, downloads, voice) ================= */

const MODEL_NAV_PANES = {
  show_in_input: "mpane-show-in-input",
  providers: "mpane-providers",
  provider: "mpane-provider",
  add_provider: "mpane-add-provider",
  orchestrator: "mpane-orchestrator",
  engine: "mpane-engine",
  hf: "mpane-hf",
  voice: "mpane-voice",
};

const MX_STAR = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="M12 17.75l-6.172 3.245l1.179 -6.873l-5 -4.867l6.9 -1l3.086 -6.253l3.086 6.253l6.9 1l-5 4.867l1.179 6.873z"/></svg>`;

/* ================= CONTEXT RING =================
   Context use and session numbers, next to the thinking level. */

let ctxTimer = 0;
let ctxPinned = false; // opened by a click, so moving the mouse away keeps it

function scheduleContextRefresh() {
  clearTimeout(ctxTimer);
  ctxTimer = setTimeout(refreshContextRing, 250);
}

async function refreshContextRing() {
  const sid = state.activeSessionId || "";
  try {
    const resp = await fetch(`/api/context/inspect?session_id=${encodeURIComponent(sid)}`);
    if (!resp.ok) return;
    const info = await resp.json();
    if (sid !== (state.activeSessionId || "")) return; // switched chats meanwhile
    state.contextInfo = info;
  } catch {
    return; // the ring keeps its last value
  }
  paintContextRing();
}

// The saved conversation, or while the agent works what it holds right now.
function contextNow() {
  const info = state.contextInfo;
  const live = state.running && !state.running.away ? state.running.context : null;
  if (!info || !live) return info;
  const tokens = live.messages + Math.round(live.chars / 4);
  const breakdown = info.breakdown.map((r) => (r.label === "Conversation Messages" ? { ...r, tokens } : r));
  const saved = info.breakdown.find((r) => r.label === "Conversation Messages")?.tokens || 0;
  const total = info.total_tokens - saved + tokens;
  return { ...info, breakdown, total_tokens: total, pct: Math.min(100, (total / Math.max(1, info.limit)) * 100) };
}

let ctxPaint = 0;
function paintContextSoon() {
  ctxPaint ||= setTimeout(() => {
    ctxPaint = 0;
    if (state.running) paintContextRing(); // afterwards the saved numbers take over
  }, 250);
}

function paintContextRing() {
  const now = contextNow();
  if (!now) return;
  const pct = Math.max(0, Math.min(100, Number(now.pct || 0)));
  const btn = document.getElementById("btn-composer-context");
  document.getElementById("ctx-ring-fill").setAttribute("stroke-dasharray", `${pct} 100`);
  btn.classList.toggle("warn", pct >= 80 && pct < 95);
  btn.classList.toggle("full", pct >= 95);
  btn.setAttribute("aria-label", `Context: ${formatPct(pct)} used`);
  if (!document.getElementById("popover-context").classList.contains("hidden")) renderContextPopover();
}

function formatPct(pct) {
  return pct > 0 && pct < 1 ? "<1%" : `${Math.round(pct)}%`;
}

function formatTokens(n) {
  const v = Number(n || 0);
  if (v >= 1e6) return `${+(v / 1e6).toFixed(1)}M`;
  return v >= 1000 ? `${+(v / 1000).toFixed(v < 10000 ? 1 : 0)}k` : String(v);
}

function renderContextPopover() {
  const pop = document.getElementById("popover-context");
  const d = contextNow();
  if (!d) {
    pop.innerHTML = `<div class="up-note">Context size isn't available right now.</div>`;
    return;
  }
  const names = { "System Prompt & Tools": "System", "Conversation Messages": "Chat", "Project AGENTS.md": "AGENTS.md", "Persistent Memory": "Memory" };
  const parts = (d.breakdown || []).filter((r) => r.tokens).map((r) => `${names[r.label] || r.label} ${formatTokens(r.tokens)}`);
  const s = state.sessionStats;
  const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const chat = s?.user_turns ? [count(s.user_turns, "message"), s.tool_calls ? count(s.tool_calls, "tool call") : "", s.tokens_total ? `${formatTokens(s.tokens_in)} in, ${formatTokens(s.tokens_out)} out` : ""].filter(Boolean) : [];
  const pct = Number(d.pct || 0);
  pop.innerHTML = `
    <div class="up-row"><span>Context</span><span class="up-dim">${formatTokens(d.total_tokens)} of ${formatTokens(d.limit)}</span><b>${formatPct(pct)}</b></div>
    <div class="up-bar${pct >= 95 ? " full" : pct >= 80 ? " warn" : ""}"><i style="width:${pct ? Math.max(1, Math.min(100, pct)) : 0}%"></i></div>
    <div class="up-dim">${escapeHtml(parts.join(" · "))}</div>
    ${chat.length ? `<div class="up-row up-chat"><span>This chat</span></div><div class="up-dim">${escapeHtml(chat.join(" · "))}</div>` : ""}
  `;
}

function closeContextPopover() {
  ctxPinned = false;
  document.getElementById("popover-context").classList.add("hidden");
}

async function openContextPopover() {
  const pop = document.getElementById("popover-context");
  if (!pop.classList.contains("hidden")) return;
  closeAllComposerPopovers();
  pop.classList.remove("hidden");
  const sid = state.activeSessionId || "";
  state.sessionStats = null;
  renderContextPopover();
  scheduleContextRefresh();
  if (!sid) return;
  const stats = await fetch(`/api/stats?session_id=${encodeURIComponent(sid)}`).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (!stats || sid !== state.activeSessionId) return;
  state.sessionStats = stats;
  renderContextPopover();
}

function bindContextRing() {
  const wrap = document.getElementById("ctx-ring-wrap");
  let leave = 0;
  wrap.addEventListener("pointerenter", (e) => {
    clearTimeout(leave);
    if (e.pointerType === "mouse") openContextPopover();
  });
  wrap.addEventListener("pointerleave", (e) => {
    if (e.pointerType === "mouse" && !ctxPinned) leave = setTimeout(closeContextPopover, 180);
  });
  wrap.addEventListener("click", (e) => e.stopPropagation());
  document.getElementById("btn-composer-context").addEventListener("click", () => {
    if (ctxPinned) return closeContextPopover();
    openContextPopover();
    ctxPinned = true;
  });
}

/* ================= PROJECTS ================= */

const PROJ_ICON = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 4h4l3 3h7a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-11a2 2 0 0 1 2 -2"/></svg>`;

async function openProjectsView(path = "") {
  closeAllComposerPopovers();
  closeSecondaryPanel();
  closeModelsView();
  document.getElementById("settings-overlay").classList.add("hidden");
  document.getElementById("view-chat").classList.remove("active");
  document.getElementById("view-projects").classList.add("active");
  document.getElementById("btn-nav-projects").classList.add("active");
  document.querySelector("#view-projects .mx-scroll").scrollTo(0, 0);
  if (path) await renderProjectPage(path);
  else await renderProjectList();
}

async function renderProjectList() {
  const page = document.getElementById("projects-page");
  page.innerHTML = `
    <div class="pj-top"><h1 class="mx-title">Projects</h1><button type="button" class="ed-action-btn primary" data-pj="new">New project</button></div>
    <input type="search" class="glass-input pj-search" placeholder="Search projects" aria-label="Search projects" />
    <div class="pj-grid"></div>
  `;
  page.querySelector("[data-pj=new]").addEventListener("click", () => openNewProjectDialog());
  const grid = page.querySelector(".pj-grid");
  const search = page.querySelector(".pj-search");
  const data = await fetch("/api/projects").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (!data) {
    grid.innerHTML = `<div class="mx-empty">Couldn't load projects.</div>`;
    return;
  }
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    const items = data.projects.filter((p) => `${projectDisplayName(p)} ${p.path}`.toLowerCase().includes(q));
    grid.innerHTML = items.length ? "" : `<div class="mx-empty">No projects match "${escapeHtml(search.value.trim())}".</div>`;
    items.forEach((p) => {
      const card = document.createElement("article");
      card.className = `pj-card${p.active ? " active" : ""}`;
      const chats = p.count ? `${p.count} conversation${p.count === 1 ? "" : "s"}` : "No conversations";
      card.innerHTML = `
        <button type="button" class="pj-main" title="${escapeHtml(p.path)}"${p.active ? ' aria-current="true"' : ""}>
          <span class="wd-ico">${PROJ_ICON}</span>
          <span class="wd-text"><b>${escapeHtml(projectDisplayName(p))}${p.active ? '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-label="Open now"><path d="M5 12l5 5l10 -10"/></svg>' : ""}</b><small>${escapeHtml(p.path)}</small></span>
          <span class="pj-meta"><span>${chats}</span><span>${escapeHtml(p.last || "")}</span></span>
        </button>
        <button type="button" class="sb-icon-tiny pj-more" title="Conversations, instructions and skills" aria-label="Details of ${escapeHtml(projectDisplayName(p))}"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h.01"/><path d="M12 12h.01"/><path d="M19 12h.01"/></svg></button>
      `;
      card.querySelector(".pj-more").addEventListener("click", () => openProjectsView(p.path));
      card.querySelector(".pj-main").addEventListener("click", async () => {
        card.classList.add("busy");
        if (await pickProject(p.path)) closeModelsView();
        else card.classList.remove("busy");
      });
      grid.appendChild(card);
    });
  };
  search.addEventListener("input", draw);
  draw();
}

async function renderProjectPage(path) {
  const page = document.getElementById("projects-page");
  const key = normalizePathKey(path);
  const ws = (state.workspaces || []).find((w) => normalizePathKey(w.path) === key) || { name: path.split(/[\\/]/).filter(Boolean).pop() || path, path };
  const isOpen = key === normalizePathKey(state.workdir);
  page.innerHTML = `
    <button type="button" class="pj-back" data-pj="back"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 6l-6 6l6 6"/></svg>Projects</button>
    <div class="pj-top">
      <h1 class="mx-title">${escapeHtml(projectDisplayName(ws))}</h1>
      <div class="pj-actions">
        <button type="button" class="ed-action-btn" data-pj="rename">Rename</button>
        ${isOpen ? "" : `<button type="button" class="ed-action-btn" data-pj="remove" title="Files and conversations stay on disk">Remove from list</button>`}
        <button type="button" class="ed-action-btn primary" data-pj="chat">New conversation</button>
      </div>
    </div>
    <div class="pj-path">${escapeHtml(path)}</div>
    <div class="pj-cols">
      <section><h2 class="mx-h2">Conversations</h2><div class="pj-sessions"></div></section>
      <aside>
        <section class="pj-box"><div class="pj-box-head"><h2 class="mx-h2">Instructions</h2><button type="button" class="ed-action-btn" data-pj="edit">Edit</button></div><div class="pj-rules"></div></section>
        <section class="pj-box"><h2 class="mx-h2">Skills and files</h2><div class="pj-skills"></div></section>
      </aside>
    </div>
  `;
  const on = (name, handler) => page.querySelector(`[data-pj=${name}]`)?.addEventListener("click", handler);
  on("back", () => openProjectsView());
  on("chat", async () => {
    if (!isOpen && !(await pickProject(path))) return;
    startNewConversation(true);
  });
  on("remove", async () => {
    const r = await fetch("/api/workspace/remove", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path }) });
    if (!r.ok) return toast((await r.json().catch(() => ({}))).detail || "Couldn't remove the project");
    await refreshBootstrap();
    toast("Removed from the list. Files are untouched.");
    openProjectsView();
  });
  on("rename", () => {
    const title = page.querySelector(".mx-title");
    const inp = document.createElement("input");
    inp.className = "glass-input pj-rename";
    inp.value = title.textContent;
    inp.setAttribute("aria-label", "Project name");
    title.replaceWith(inp);
    inp.select();
    let finished = false;
    const finish = (save) => {
      if (finished) return;
      finished = true;
      const name = inp.value.trim();
      if (save && name) {
        state.projectLabels[key] = name;
        localStorage.setItem("cmdai_project_labels", JSON.stringify(state.projectLabels));
        title.textContent = name;
        renderWorkspacesSidebar();
      }
      inp.replaceWith(title);
    };
    inp.addEventListener("blur", () => finish(true));
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") finish(true);
      if (e.key === "Escape") {
        e.stopPropagation();
        finish(false);
      }
    });
  });

  const rulesHost = page.querySelector(".pj-rules");
  const editBtn = page.querySelector("[data-pj=edit]");
  const [details, rules] = await Promise.all([
    fetch(`/api/project/details?path=${encodeURIComponent(path)}`).then((r) => (r.ok ? r.json() : null)).catch(() => null),
    fetch(`/api/rules?path=${encodeURIComponent(path)}`).then((r) => (r.ok ? r.json() : null)).catch(() => null),
  ]);
  if (!page.contains(rulesHost)) return; // another page was opened meanwhile

  const sessHost = page.querySelector(".pj-sessions");
  const sessions = details?.sessions || [];
  sessHost.innerHTML = sessions.length ? "" : `<div class="mx-empty">${details ? "No conversations yet." : "Couldn't load this project."}</div>`;
  sessions.forEach((s) => sessHost.appendChild(createSessionRowEl(s, false)));

  let text = rules?.content || "";
  const showRules = () => {
    editBtn.classList.toggle("hidden", !rules);
    editBtn.textContent = text ? "Edit" : "Add";
    rulesHost.innerHTML = text ? `<pre>${escapeHtml(text)}</pre>` : `<p>${rules ? "Tell the agent how to work in this project. Saved as AGENTS.md." : "Couldn't load the instructions."}</p>`;
  };
  showRules();
  editBtn.addEventListener("click", () => {
    editBtn.classList.add("hidden");
    rulesHost.innerHTML = `<textarea class="glass-input" aria-label="Project instructions"></textarea><div class="pj-actions"><button type="button" class="ed-action-btn">Cancel</button><button type="button" class="ed-action-btn primary">Save</button></div>`;
    const area = rulesHost.querySelector("textarea");
    const [cancel, save] = rulesHost.querySelectorAll("button");
    area.value = text;
    area.focus();
    cancel.addEventListener("click", showRules);
    save.addEventListener("click", async () => {
      const r = await fetch("/api/rules", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content: area.value, path }) }).catch(() => null);
      if (!r?.ok) return toast("Couldn't save the instructions");
      text = area.value;
      showRules();
      toast("Instructions saved");
    });
  });

  const extras = [...(details?.skills || []), ...(details?.customizations || []).filter((c) => c.path !== "AGENTS.md")];
  page.querySelector(".pj-skills").innerHTML = extras.length
    ? extras.map((x, i) => `<button type="button" class="pj-extra" data-extra="${i}" title="${escapeHtml(x.path)}"${isOpen ? "" : " disabled"}><b>${escapeHtml(x.name)}</b><span>${escapeHtml(x.desc || "")}</span></button>`).join("")
    : `<p>Add skills as markdown files in <code>.cmdaicode/skills</code>.</p>`;
  // The reader loads files of the open project only.
  page.querySelectorAll("[data-extra]").forEach((b) => b.addEventListener("click", () => openCustomizationReader(extras[b.dataset.extra].name, extras[b.dataset.extra].path)));
}

/* One dialog for every "add project" button. */

const newProject = { mode: "open", dir: "", names: [], seq: 0, picked: null };

/** With `picked` it only hands over the chosen folder and opens no project. */
function openNewProjectDialog({ title = "New project", start = "", picked = null } = {}) {
  newProject.picked = picked;
  document.getElementById("np-title").textContent = title;
  document.getElementById("settings-overlay").classList.add("hidden");
  document.getElementById("new-project-overlay").classList.remove("hidden");
  document.getElementById("np-name").value = "";
  setNewProjectMode("open");
  browseProjectFolder(start).then((found) => found || !start || browseProjectFolder(""));
}

function setNewProjectMode(mode) {
  newProject.mode = mode;
  const creating = mode === "create";
  document.querySelectorAll("[data-np]").forEach((b) => b.classList.toggle("active", b.dataset.np === mode));
  document.getElementById("np-name-row").classList.toggle("hidden", !creating);
  document.getElementById("np-path-label").textContent = creating ? "Location" : "Folder";
  document.getElementById("btn-np-go").textContent = creating ? (newProject.picked ? "Create folder" : "Create project") : newProject.picked ? "Use this folder" : "Open folder";
  syncNewProject();
  if (creating && !mobileUI.isMobile) document.getElementById("np-name").focus();
}

function newProjectTarget() {
  if (!newProject.dir || newProject.dir === "/") return newProject.mode === "open" && newProject.dir === "/" && newProject.unixRoot ? "/" : "";
  if (newProject.mode === "open") return newProject.dir;
  const name = document.getElementById("np-name").value.trim();
  return name && !/[<>:"/\\|?*]/.test(name) && !/^\.+$/.test(name) ? `${newProject.dir.replace(/\/$/, "")}/${name}` : "";
}

function syncNewProject() {
  const target = newProjectTarget();
  const name = document.getElementById("np-name").value.trim();
  const exists = newProject.mode === "create" && target && newProject.names.includes(name.toLowerCase());
  document.getElementById("btn-np-go").disabled = !target;
  let note = "";
  if (newProject.mode === "create") {
    if (exists) note = "This folder already exists and will be opened.";
    else if (target) note = target;
    else if (name && newProject.dir !== "/") note = "This name can't be used for a folder.";
  }
  document.getElementById("np-result").textContent = note;
}

async function browseProjectFolder(path) {
  const seq = ++newProject.seq;
  const host = document.getElementById("np-dirs");
  const r = await fetch(`/api/fs/dirs?path=${encodeURIComponent(path)}`).catch(() => null);
  const d = await r?.json().catch(() => null);
  if (seq !== newProject.seq) return false;
  if (!r?.ok) {
    host.innerHTML = `<div class="mx-empty">${escapeHtml(d?.detail || "Couldn't open this folder")}.</div>`;
    newProject.dir = "";
    syncNewProject();
    return false;
  }
  newProject.dir = d.path;
  newProject.unixRoot = d.path === "/" && d.parent === null && !d.dirs.some((x) => /^[A-Z]:\/$/.test(x.path));
  newProject.names = d.dirs.map((x) => x.name.toLowerCase());
  document.getElementById("np-path").value = d.path === "/" && !newProject.unixRoot ? "" : d.path;
  host.innerHTML = "";
  const add = (label, target, up) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "np-dir";
    b.innerHTML = `${up ? `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14"/><path d="M18 11l-6 -6l-6 6"/></svg>` : PROJ_ICON}<span>${escapeHtml(label)}</span>`;
    b.addEventListener("click", () => browseProjectFolder(target));
    host.appendChild(b);
  };
  if (d.parent) add(d.parent === "/" ? "All drives" : "Up one folder", d.parent, true);
  d.dirs.forEach((x) => add(x.name, x.path, false));
  if (!d.dirs.length) host.insertAdjacentHTML("beforeend", `<div class="mx-empty">No folders inside.</div>`);
  host.scrollTop = 0;
  syncNewProject();
  return true;
}

async function submitNewProject() {
  const typed = document.getElementById("np-path").value.trim();
  if (typed && normalizePathKey(typed) !== normalizePathKey(newProject.dir) && !(await browseProjectFolder(typed))) return;
  const target = newProjectTarget();
  if (!target) return;
  const { picked } = newProject;
  if (picked) {
    if (newProject.mode === "create" && !(await folderRequest("create", { path: target }))) return;
  } else if (!(await switchWorkspacePath(target, newProject.mode === "create"))) return;
  document.getElementById("new-project-overlay").classList.add("hidden");
  if (picked) return picked(target);
  startNewConversation(true);
}

/** The answer with a folder, "" when the user cancelled, null after a message about a problem. */
async function folderRequest(action, body) {
  const r = await fetch(`/api/fs/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => null);
  const d = await r?.json().catch(() => null);
  if (r?.ok) return d.folder;
  toast(d?.detail || "Couldn't reach CMDAI CODE", "error");
  return null;
}

async function chooseInExplorer(button) {
  button.disabled = true;
  const folder = await folderRequest("ask", { start: newProject.dir === "/" ? "" : newProject.dir });
  button.disabled = false;
  if (!folder || document.getElementById("new-project-overlay").classList.contains("hidden") || !(await browseProjectFolder(folder))) return;
  if (newProject.mode === "open") submitNewProject();
}

function bindProjects() {
  const explorer = document.getElementById("btn-np-explorer");
  // The window opens on the computer CMDAI CODE runs on, so not from a phone.
  explorer.classList.toggle("hidden", !["127.0.0.1", "localhost"].includes(location.hostname) || !navigator.userAgent.includes("Windows"));
  explorer.addEventListener("click", () => chooseInExplorer(explorer));
  const overlay = document.getElementById("new-project-overlay");
  document.getElementById("btn-nav-projects").addEventListener("click", () => openProjectsView());
  document.getElementById("btn-close-np").addEventListener("click", () => overlay.classList.add("hidden"));
  document.querySelectorAll("[data-np]").forEach((b) => b.addEventListener("click", () => setNewProjectMode(b.dataset.np)));
  document.getElementById("np-name").addEventListener("input", syncNewProject);
  document.getElementById("np-path").addEventListener("change", (e) => browseProjectFolder(e.target.value.trim()));
  document.getElementById("btn-np-go").addEventListener("click", submitNewProject);
  overlay.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.id === "np-name") submitNewProject();
    if (e.key === "Enter" && e.target.id === "np-path") browseProjectFolder(e.target.value.trim());
  });
}

/* ================= AUTOMATIONS ================= */

// The page itself is installed with the automations; here is only the way to it.
let automationsPage = null;

async function loadAutomationsPage() {
  const r = await fetch("/api/automations").catch(() => null);
  const status = r?.ok ? await r.json() : null;
  if (!status) throw new Error((await r?.json().catch(() => null))?.detail || "Couldn't load the automations.");
  if (!status.installed) return null;
  if (automationsPage?.version === status.version) return automationsPage.show;
  const file = (name) => `/api/automations/page/${name}?v=${status.version}`;
  const style = Object.assign(document.createElement("link"), { rel: "stylesheet", href: file("automations.css") });
  await new Promise((done) => {
    style.onload = style.onerror = done;
    document.head.appendChild(style);
  });
  const { start } = await import(file("automations.js"));
  automationsPage = {
    version: status.version,
    show: start({
      host: document.getElementById("automations-page"),
      openView: openAutomationsView,
      toast,
      escapeHtml,
      formatMd,
      formatDiffHtml,
      formatElapsed,
      enhanceSelect,
      pickFolder: (start, picked) => openNewProjectDialog({ title: "Project folder", start, picked }),
      openRunPanel(id, title, elapsed, goal, steps) {
        SUBAPP_VIEW_MAP.run.label = title;
        document.getElementById("run-pane-title").textContent = title;
        document.getElementById("run-pane-elapsed").textContent = elapsed;
        renderAgentRun(document.getElementById("run-pane-body"), id, goal, steps);
        openSecondaryPanel("run");
      },
      closeRunPanel() {
        const open = state.secondaryView === "run" && document.getElementById("view-automations").classList.contains("active");
        if (open) closeSecondaryPanel("run");
        return open;
      },
      openSettings: () => openSettingsAtTab("automations"),
      removed() {
        closeModelsView();
        loadAutomationsSettings();
      },
      projects: () => state.workspaces || [],
      current: () => ({ provider: state.activeProvider, model: state.activeModel, workdir: state.scratchNoProject ? "" : state.workdir }),
      models: () =>
        connectedProviders().flatMap((p) =>
          (p.models || [])
            .filter((m) => !m.is_placeholder && p.id !== "orchestrator" && state.visibleModels.has(modelKey(p.id, m.id)))
            .map((m) => ({ provider: p.id, model: m.id, name: m.name || m.id }))
        ),
    }),
  };
  return automationsPage.show;
}

function showAutomationsPane() {
  closeAllComposerPopovers();
  state.openSubapps = [];
  closeSecondaryPanel();
  closeModelsView();
  document.getElementById("settings-overlay").classList.add("hidden");
  document.getElementById("view-chat").classList.remove("active");
  document.getElementById("view-automations").classList.add("active");
  document.getElementById("btn-nav-automations").classList.add("active");
}

async function openAutomationsView(page = "list", id = "") {
  showAutomationsPane();
  const host = document.getElementById("automations-page");
  try {
    const show = await loadAutomationsPage();
    if (show) return await show(page, id);
  } catch (err) {
    host.innerHTML = `<div class="mx-empty">${escapeHtml(err.message)}</div>`;
    return;
  }
  host.innerHTML = `<h1 class="mx-title">Automations</h1><p class="mx-sub">Tasks the agent does for you on schedule.</p><div style="margin-top:18px"></div>`;
  offerAutomations(host.lastElementChild, () => openAutomationsView());
}

async function loadAutomationsSettings() {
  const host = document.getElementById("automations-settings");
  try {
    const show = await loadAutomationsPage();
    if (show) await show("settings", host);
    else offerAutomations(host, loadAutomationsSettings);
  } catch (err) {
    host.innerHTML = `<div class="mx-empty">${escapeHtml(err.message)}</div>`;
  }
}

function offerAutomations(host, installed) {
  host.innerHTML = `<div class="ag-card-group"><div class="ag-card-row">
    <div><div class="ag-row-title">Not installed</div><div class="ag-row-desc">They are installed separately. On Windows this adds one entry to the Task Scheduler, so they start also when CMDAI CODE is closed.</div></div>
    <button type="button" class="ed-action-btn primary" style="height:36px;padding:0 18px;font-size:13.5px">Install</button></div></div>`;
  const button = host.querySelector("button");
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.textContent = "Installing...";
    const r = await fetch("/api/automations/install", { method: "POST" }).catch(() => null);
    if (r?.ok) return installed();
    toast((await r?.json().catch(() => null))?.detail || "Couldn't install the automations", "error");
    button.disabled = false;
    button.textContent = "Install";
  });
}

function openModelsView(navTab = null) {
  closeAllComposerPopovers();
  closeSecondaryPanel();
  closeModelsView();
  document.getElementById("settings-overlay")?.classList.add("hidden");
  document.getElementById("view-chat")?.classList.remove("active");
  document.getElementById("view-models")?.classList.add("active");
  document.getElementById("btn-nav-models")?.classList.add("active");
  if (!state.modalProvider) state.modalProvider = state.activeProvider || getAllProviders()[0]?.id || "openrouter";
  setModelsNav(navTab || state.modelsNav);
  mobileUI.syncNav();
}

function closeModelsView() {
  document.getElementById("view-models")?.classList.remove("active");
  document.getElementById("btn-nav-models")?.classList.remove("active");
  document.getElementById("view-projects").classList.remove("active");
  document.getElementById("btn-nav-projects").classList.remove("active");
  document.getElementById("view-automations").classList.remove("active");
  document.getElementById("btn-nav-automations").classList.remove("active");
  document.getElementById("view-chat")?.classList.add("active");
  mobileUI.syncNav();
}

function setModelsNav(nav) {
  state.modelsNav = MODEL_NAV_PANES[nav] ? nav : "show_in_input";
  renderModelsView();
  document.querySelector("#view-models .mx-scroll")?.scrollTo(0, 0);
  if (state.modelsNav === "voice") refreshVoiceStatus();
  else if (state.modelsNav === "hf") {
    if (!document.getElementById("hf-results-list")?.childElementCount) runHfSearch();
    pollHfDownloadProgress();
  } else if (state.modelsNav === "orchestrator") {
    loadOrchestratorPresets();
    loadRemoteModels().then(renderOrchestratorPicker);
  }
}

/* Local servers count as ready only while they answer; cloud ones once a key is stored. */
function providerStatus(p) {
  const usable = (p.models || []).filter((m) => !m.is_placeholder).length;
  if (LOCAL_FIRST_IDS.includes(p.id)) {
    if (p.id === "local_gguf") return usable ? { ready: true, label: `${usable} on disk` } : { ready: false, label: "No models yet" };
    return usable ? { ready: true, label: "Running" } : { ready: false, label: "Not running" };
  }
  return p.has_key ? { ready: true, label: "Key saved" } : { ready: false, label: "No key" };
}

/* Models can only be used where there is a key, or a local server that answers. */
function connectedProviders() {
  return getAllProviders().filter((p) => providerStatus(p).ready || p.id === state.activeProvider);
}

function pickerCount() {
  const ids = connectedProviders().map((p) => `${p.id}:`);
  return Array.from(state.visibleModels).filter((k) => ids.some((id) => k.startsWith(id)) && !isRetiredModel(k)).length;
}

/* Starred once, but the provider's own list no longer has it. */
function isRetiredModel(key) {
  const p = getAllProviders().find((x) => key.startsWith(`${x.id}:`));
  return Boolean(p?._remoteListed) && !(p.models || []).some((m) => modelKey(p.id, m.id) === key);
}

function providerStatusHtml(p) {
  const st = providerStatus(p);
  return `<span class="mx-status${st.ready ? " ready" : ""}">${escapeHtml(st.label)}</span>`;
}

function formatContextLimit(n) {
  const v = Number(n || 0);
  if (!v) return "";
  return v >= 1000000 ? `${+(v / 1000000).toFixed(1)}M` : `${Math.round(v / 1024)}K`;
}

function renderActiveModelPanel() {
  const host = document.getElementById("mx-active");
  if (!host) return;
  const m = findModelMeta(state.activeProvider, state.activeModel);
  const prov = getAllProviders().find((p) => p.id === state.activeProvider);
  const levels = m.thinking && Array.isArray(m.levels) ? m.levels : [];
  const facts = [prov?.name || state.activeProvider, m.context_limit ? `${formatContextLimit(m.context_limit)} context` : ""].filter(Boolean);
  host.innerHTML = `
    <div class="mx-active-main">
      <div class="mx-active-name">${escapeHtml(m.name || state.activeModel || "No model selected")}</div>
      <div class="mx-sub mx-active-facts">${escapeHtml(facts.join(" · "))}${renderCapabilityIcons(m)}</div>
    </div>
    ${levels.length ? `<div class="mx-effort"><span class="mx-sub">Thinking</span><div class="seg-switch">${levels
      .map((l) => `<button type="button" class="seg-btn${l === state.reasoningLevel ? " active" : ""}" data-mx-level="${escapeHtml(l)}">${escapeHtml(formatCapLabel(l))}</button>`)
      .join("")}</div></div>` : ""}
  `;
  host.querySelectorAll("[data-mx-level]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.reasoningLevel = btn.dataset.mxLevel;
      syncReasoningUI(m);
      renderActiveModelPanel();
      await saveActiveModelSettings(state.activeProvider, state.activeModel);
    });
  });
}

function renderModelRow(prov, model, { missing = false } = {}) {
  const isActive = prov.id === state.activeProvider && model.id === state.activeModel;
  const inPicker = state.visibleModels.has(modelKey(prov.id, model.id));
  const label = model.name || model.id;
  const row = document.createElement("div");
  row.className = `mx-row${isActive ? " active" : ""}${missing ? " missing" : ""}`;
  const facts = missing
    ? [LOCAL_FIRST_IDS.includes(prov.id) ? "Not available now" : ""].filter(Boolean)
    : [];
  row.innerHTML = `
    <button type="button" class="mx-row-main" ${model.is_placeholder ? "disabled" : ""} aria-pressed="${isActive}">
      <span class="mx-radio" aria-hidden="true"></span>
      <span class="mx-row-text">
        <span class="mx-row-name">${escapeHtml(label)}</span>
        ${label !== model.id ? `<span class="mx-row-id">${escapeHtml(model.id)}</span>` : ""}
      </span>
      <span class="mx-row-facts">${facts.map((f) => `<span>${escapeHtml(f)}</span>`).join("")}${missing ? "" : `${renderCapabilityIcons(model)}<span class="mx-row-ctx">${formatContextLimit(model.context_limit)}</span>`}</span>
    </button>
    ${model.is_placeholder ? "" : `<button type="button" class="mx-star${inPicker ? " on" : ""}" aria-pressed="${inPicker}" title="${inPicker ? "Remove from the chat picker" : "Show in the chat picker"}" aria-label="${escapeHtml(`Show ${label} in the chat picker`)}">${MX_STAR}</button>`}
  `;
  row.querySelector(".mx-row-main").addEventListener("click", async () => {
    document.querySelectorAll(".mx-row.active").forEach((r) => {
      r.classList.remove("active");
      r.querySelector(".mx-row-main").setAttribute("aria-pressed", "false");
    });
    row.classList.add("active");
    row.querySelector(".mx-row-main").setAttribute("aria-pressed", "true");
    const star = row.querySelector(".mx-star");
    star?.classList.add("on");
    star?.setAttribute("aria-pressed", "true");
    const saved = selectActiveModel(prov.id, model.id);
    renderActiveModelPanel();
    await saved;
    renderActiveModelPanel();
  });
  row.querySelector(".mx-star")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    toggleModelVisibility(prov.id, model.id); // saved in the background
    const on = state.visibleModels.has(modelKey(prov.id, model.id));
    btn.classList.toggle("on", on);
    btn.setAttribute("aria-pressed", String(on));
    btn.title = on ? "Remove from the chat picker" : "Show in the chat picker";
  });
  return row;
}

function appendModelGroup(host, prov, entries, cap = Infinity) {
  // Starring a model re-renders the list; an opened group stays open.
  state.expandedModelGroups ||= new Set();
  if (state.expandedModelGroups.has(prov.id)) cap = Infinity;
  const group = document.createElement("section");
  group.className = "mx-group";
  group.innerHTML = `<h2 class="mx-group-head">${escapeHtml(prov.name)} <span class="mx-group-n">${entries.length}</span></h2><div class="mx-list"></div>`;
  const list = group.querySelector(".mx-list");
  entries.slice(0, cap).forEach((e) => list.appendChild(renderModelRow(prov, e.model, e)));
  if (entries.length > cap) {
    const more = document.createElement("button");
    more.type = "button";
    more.className = "mx-more";
    more.textContent = `Show all ${entries.length}`;
    more.addEventListener("click", () => {
      state.expandedModelGroups.add(prov.id);
      more.remove();
      entries.slice(cap).forEach((e) => list.appendChild(renderModelRow(prov, e.model, e)));
    });
    list.appendChild(more);
  }
  host.appendChild(group);
}

function renderModelPickerPane(providers) {
  const host = document.getElementById("models-show-in-input-list");
  if (!host) return;
  const q = (document.getElementById("models-input-search")?.value || "").trim().toLowerCase();
  // The whole catalogue comes first; a search always covers everything, whatever chip is on.
  const filter = q ? "all" : state.modelsFilter || "all";
  document.querySelectorAll("#mx-filters .mx-chip").forEach((c) => c.classList.toggle("active", c.dataset.mxFilter === filter));

  const pass = (p, m) => {
    if (q) return [m.id, m.name, p.name].some((s) => String(s || "").toLowerCase().includes(q));
    if (filter === "picker") return state.visibleModels.has(modelKey(p.id, m.id));
    if (filter === "thinking") return m.thinking;
    if (filter === "vision") return m.vision;
    if (filter === "local") return LOCAL_FIRST_IDS.includes(p.id);
    return true;
  };

  if (filter !== "local") loadRemoteModels();

  host.innerHTML = "";
  const listed = new Set();
  providers.forEach((p) => {
    const entries = (p.models || []).filter((m) => !m.is_placeholder && pass(p, m)).map((model) => ({ model }));
    entries.forEach((e) => listed.add(modelKey(p.id, e.model.id)));
    if (filter === "picker") {
      state.visibleModels.forEach((key) => {
        const id = key.slice(p.id.length + 1);
        if (!key.startsWith(`${p.id}:`) || listed.has(key) || isRetiredModel(key)) return;
        listed.add(key);
        entries.push({ model: { id, name: id }, missing: true });
      });
    }
    // Models in use and starred ones lead, so the short view is the useful one.
    const lead = ({ model: m }) => {
      const key = modelKey(p.id, m.id);
      return key === modelKey(state.activeProvider, state.activeModel) ? 0 : state.visibleModels.has(key) ? 1 : 2;
    };
    entries.sort((a, b) => lead(a) - lead(b));
    if (entries.length) appendModelGroup(host, p, entries, filter === "picker" ? Infinity : 10);
  });
  if (!host.childElementCount) {
    host.innerHTML = `<div class="mx-empty">${
      q
        ? `No model matches "${escapeHtml(q)}".`
        : filter === "picker"
          ? "No models in the chat picker yet. Open All and star the ones you use."
          : filter === "local"
            ? "No local models detected. Start Ollama or LM Studio, or get a model from Download."
            : "No models found. Add a key under Providers."
    }</div>`;
  }
}

function renderProvidersPane(providers) {
  const host = document.getElementById("mx-prov-list");
  if (!host) return;
  const q = (document.getElementById("models-prov-search")?.value || "").trim().toLowerCase();
  const matches = providers.filter((p) => !q || p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q));
  const local = matches.filter((p) => LOCAL_FIRST_IDS.includes(p.id));
  const cloud = matches.filter((p) => !LOCAL_FIRST_IDS.includes(p.id));
  const groups = [
    ["Ready", cloud.filter((p) => p.has_key)],
    ["On this PC", local],
    ["Needs a key", cloud.filter((p) => !p.has_key)],
  ];
  host.innerHTML = "";
  groups.forEach(([title, items]) => {
    if (!items.length) return;
    const sec = document.createElement("section");
    sec.className = "mx-group";
    sec.innerHTML = `<h2 class="mx-group-head">${title}</h2><div class="mx-list"></div>`;
    const list = sec.querySelector(".mx-list");
    items.forEach((p) => {
      const n = (p.models || []).filter((m) => !m.is_placeholder).length;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "mx-prov";
      btn.innerHTML = `
        <span class="mx-row-name">${escapeHtml(p.name)}</span>
        ${p.id === state.activeProvider ? `<span class="mx-inuse">In use</span>` : ""}
        <span class="mx-prov-count">${n ? `${n} model${n === 1 ? "" : "s"}` : ""}</span>
        ${providerStatusHtml(p)}
      `;
      btn.addEventListener("click", () => openProviderPane(p.id));
      list.appendChild(btn);
    });
    host.appendChild(sec);
  });
  if (!host.childElementCount) host.innerHTML = `<div class="mx-empty">No provider matches "${escapeHtml(q)}".</div>`;
}

async function openProviderPane(providerId) {
  state.modalProvider = providerId;
  const search = document.getElementById("models-list-search");
  if (search) search.value = "";
  fillProviderForm();
  setModelsNav("provider");
  await loadRemoteModels([providerId]);
}

/* The bootstrap only knows a few models per cloud provider; the full lists come from the providers. */
async function loadRemoteModels(ids = null) {
  const todo = (state.bootstrap?.models_state?.providers || []).filter((p) => !p._remoteFetched && (ids ? ids.includes(p.id) : p.has_key));
  await Promise.all(
    todo.map(async (p) => {
      p._remoteFetched = true;
      try {
        const resp = await fetch(`/api/providers/${encodeURIComponent(p.id)}/models`);
        const data = resp.ok ? await resp.json() : {};
        if (Array.isArray(data.models) && data.models.length > 0) {
          p.models = data.models;
          p._remoteListed = true;
          renderModelsView();
        }
      } catch {
        // The catalogued list stays on screen.
      }
    })
  );
}

/* Starred models can sit outside the built-in list, so redraw an open menu once the live lists arrive. */
async function refreshOpenMenu(id, redraw) {
  const pending = (state.bootstrap?.models_state?.providers || []).some((p) => p.has_key && !p._remoteFetched);
  if (!pending) return;
  await loadRemoteModels();
  if (!document.getElementById(id).classList.contains("hidden")) redraw();
}

/* Kept apart from rendering so a refresh never wipes a half-typed key. */
function fillProviderForm() {
  const prov = getAllProviders().find((p) => p.id === state.modalProvider);
  if (!prov) return;
  const keyInp = document.getElementById("models-api-key-input");
  const urlInp = document.getElementById("models-base-url-input");
  if (keyInp) keyInp.value = "";
  if (urlInp) urlInp.value = prov.base_url || "";
}

function renderProviderPane(providers) {
  const prov = providers.find((p) => p.id === state.modalProvider) || providers[0];
  if (!prov) return;
  const models = (prov.models || []).filter((m) => !m.is_placeholder);
  document.getElementById("models-pane-title").textContent = prov.name;
  document.getElementById("models-pane-sub").textContent = prov.id;
  document.getElementById("models-provider-status").outerHTML = providerStatusHtml(prov).replace("<span ", `<span id="models-provider-status" `);
  document.getElementById("models-key-status").textContent = prov.has_key
    ? `Saved (${prov.masked_key}). Paste a new one to replace it.`
    : LOCAL_FIRST_IDS.includes(prov.id) ? "Usually not needed for a local server" : "Not set";
  const link = document.getElementById("models-key-link");
  const safeUrl = /^https?:\/\//i.test(prov.key_url || "") ? prov.key_url : "";
  link.classList.toggle("hidden", !safeUrl);
  if (safeUrl) link.href = safeUrl;

  const host = document.getElementById("models-pane-list");
  const q = (document.getElementById("models-list-search")?.value || "").trim().toLowerCase();
  const hits = models.filter((m) => !q || m.id.toLowerCase().includes(q) || String(m.name || "").toLowerCase().includes(q));
  host.innerHTML = "";
  if (hits.length) appendModelGroup(host, { ...prov, name: "Models" }, hits.map((model) => ({ model })), 40);
  else host.innerHTML = `<div class="mx-empty">${q ? `No model matches "${escapeHtml(q)}".` : "No models listed. Save a key, or add a model ID above."}</div>`;
}

function renderEnginePane(providers) {
  const gs = state.bootstrap?.general_settings || {};
  const setVal = (id, v) => {
    const el = document.getElementById(id);
    if (el && document.activeElement !== el) el.value = v;
  };
  setVal("engine-loader-select", gs.active_loader || "cpu");
  setVal("engine-port-input", String(gs.server_port || 8080));
  setVal("set-server-host", gs.server_host || "127.0.0.1");
  const srv = document.getElementById("set-server-enabled");
  if (srv) srv.checked = gs.server_enabled !== false;

  const host = document.getElementById("engine-local-models-list");
  if (!host) return;
  host.innerHTML = `<div class="mx-list"></div>`;
  providers.filter((p) => LOCAL_FIRST_IDS.includes(p.id)).forEach((p) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "mx-prov";
    btn.innerHTML = `<span class="mx-row-name">${escapeHtml(p.name)}</span><span class="mx-prov-count">${escapeHtml(p.base_url || "models folder")}</span>${providerStatusHtml(p)}`;
    btn.addEventListener("click", () => openProviderPane(p.id));
    host.firstElementChild.appendChild(btn);
  });
}

/* ---- Orchestrator presets ---- */

let _orchPresets = [];
let _orchEditingId = "";

async function loadOrchestratorPresets() {
  try {
    const r = await fetch("/api/orchestrator/presets");
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    _orchPresets = (await r.json()).presets || [];
    renderOrchestratorPane();
  } catch (err) {
    const host = document.getElementById("mx-orch-list");
    if (host) host.innerHTML = `<div class="mx-empty">Couldn't load presets: ${escapeHtml(err.message)}</div>`;
  }
}

const _orchPick = { slot: "planner", planner: "", coder: "" };

function orchModelName(key) {
  const i = key.indexOf(":");
  return i > 0 ? findModelMeta(key.slice(0, i), key.slice(i + 1)).name || key.slice(i + 1) : "";
}

function fillOrchestratorForm(preset = null) {
  _orchEditingId = preset?.id || "";
  _orchPick.slot = "planner";
  _orchPick.planner = preset ? modelKey(preset.planner_provider, preset.planner_model) : "";
  _orchPick.coder = preset ? modelKey(preset.coder_provider, preset.coder_model) : "";
  document.getElementById("mx-orch-name").value = preset?.name || "";
  document.getElementById("mx-orch-search").value = "";
  document.getElementById("mx-orch-form-title").textContent = preset ? `Edit ${preset.name}` : "New preset";
  document.getElementById("btn-mx-orch-cancel")?.classList.toggle("hidden", !preset);
  renderOrchestratorPicker();
}

/* Two slots and one list: a click fills the highlighted slot, then moves on to the empty one. */
function renderOrchestratorPicker() {
  document.querySelectorAll("[data-orch-slot]").forEach((btn) => {
    const slot = btn.dataset.orchSlot;
    const key = _orchPick[slot];
    btn.classList.toggle("active", slot === _orchPick.slot);
    btn.classList.toggle("empty", !key);
    btn.setAttribute("aria-pressed", String(slot === _orchPick.slot));
    btn.innerHTML = `<span class="mx-sub">${slot === "planner" ? "Plans the work" : "Writes the code"}</span><span class="mx-row-name">${escapeHtml(orchModelName(key) || "Pick a model below")}</span>`;
  });
  const host = document.getElementById("mx-orch-models");
  if (!host) return;
  const q = (document.getElementById("mx-orch-search")?.value || "").trim().toLowerCase();
  const top = host.scrollTop;
  host.innerHTML = "";
  connectedProviders().forEach((p) => {
    (p.models || []).forEach((m) => {
      if (m.is_placeholder || (q && ![m.id, m.name, p.name].some((t) => String(t || "").toLowerCase().includes(q)))) return;
      const key = modelKey(p.id, m.id);
      const on = key === _orchPick[_orchPick.slot];
      const row = document.createElement("div");
      row.className = `mx-row${on ? " active" : ""}`;
      row.innerHTML = `
        <button type="button" class="mx-row-main" aria-pressed="${on}" style="padding-right:14px;">
          <span class="mx-radio" aria-hidden="true"></span>
          <span class="mx-row-text"><span class="mx-row-name">${escapeHtml(m.name || m.id)}</span><span class="mx-sub">${escapeHtml(p.name)}</span></span>
          <span class="mx-row-facts">${renderCapabilityIcons(m)}<span class="mx-row-ctx">${formatContextLimit(m.context_limit)}</span></span>
        </button>`;
      row.firstElementChild.addEventListener("click", () => {
        _orchPick[_orchPick.slot] = key;
        const other = _orchPick.slot === "planner" ? "coder" : "planner";
        if (!_orchPick[other]) _orchPick.slot = other;
        renderOrchestratorPicker();
      });
      host.appendChild(row);
    });
  });
  if (!host.childElementCount) host.innerHTML = `<div class="mx-empty">${q ? "No connected model matches." : "No connected models. Add a key under Providers or start a local server."}</div>`;
  host.scrollTop = top;
}

function renderOrchestratorPane() {
  const host = document.getElementById("mx-orch-list");
  if (!host) return;
  host.innerHTML = _orchPresets.length ? `<div class="mx-list"></div>` : "";
  _orchPresets.forEach((p) => {
    const row = document.createElement("div");
    row.className = "mx-orch";
    row.innerHTML = `
      <span class="mx-row-text">
        <span class="mx-row-name">${escapeHtml(p.name)}</span>
        <span class="mx-row-id">${escapeHtml(p.planner_model)} plans, ${escapeHtml(p.coder_model)} codes</span>
      </span>
      <button type="button" class="ed-action-btn">Edit</button>
      <button type="button" class="ed-action-btn danger-soft">Delete</button>
    `;
    const [edit, del] = row.querySelectorAll("button");
    edit.addEventListener("click", () => {
      fillOrchestratorForm(p);
      document.getElementById("mx-orch-form-title")?.scrollIntoView({ block: "start", behavior: "smooth" });
    });
    del.addEventListener("click", async () => {
      if (!window.confirm(`Delete the preset "${p.name}"?`)) return;
      const r = await fetch(`/api/orchestrator/presets/${encodeURIComponent(p.id)}`, { method: "DELETE" });
      if (!r.ok) return toast("Couldn't delete the preset");
      _orchPresets = (await r.json()).presets || [];
      renderOrchestratorPane();
    });
    host.firstElementChild.appendChild(row);
  });
  fillOrchestratorForm();
}

async function saveOrchestratorPreset() {
  const split = (v) => {
    const i = v.indexOf(":");
    return i > 0 ? [v.slice(0, i), v.slice(i + 1)] : ["", ""];
  };
  const [planner_provider, planner_model] = split(_orchPick.planner);
  const [coder_provider, coder_model] = split(_orchPick.coder);
  if (!planner_model || !coder_model) return toast("Choose both a planner and a coder");
  const r = await fetch("/api/orchestrator/presets", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: _orchEditingId, name: document.getElementById("mx-orch-name").value.trim(), planner_provider, planner_model, coder_provider, coder_model }),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) return toast(d.detail || "Couldn't save the preset");
  _orchPresets = d.presets || [];
  renderOrchestratorPane();
  toast(`Saved ${d.preset.name}`);
}

function renderModelsView() {
  const nav = state.modelsNav;
  const providers = getAllProviders();
  const count = document.getElementById("models-visible-count");
  if (count) count.textContent = String(pickerCount());

  Object.entries(MODEL_NAV_PANES).forEach(([key, id]) => document.getElementById(id)?.classList.toggle("active", key === nav));
  const tabKey = nav === "provider" || nav === "add_provider" ? "providers" : nav;
  document.querySelectorAll("#view-models .mx-tab").forEach((t) => {
    const on = t.dataset.mnav === tabKey;
    t.classList.toggle("active", on);
    t.setAttribute("aria-selected", String(on));
  });

  renderActiveModelPanel();
  if (nav === "show_in_input") renderModelPickerPane(connectedProviders());
  else if (nav === "providers") renderProvidersPane(providers);
  else if (nav === "provider") renderProviderPane(providers);
  else if (nav === "engine") renderEnginePane(providers);
}

/* The system dropdown can't be styled, so the <select> keeps the value and a menu of ours shows it. */
function enhanceSelect(sel) {
  if (sel._enhanced) return;
  sel._enhanced = true;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "sel-btn";
  btn.setAttribute("aria-haspopup", "listbox");
  btn.setAttribute("aria-expanded", "false");
  btn.style.width = sel.style.width;
  btn.innerHTML = `<span></span><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 10l5 5l5 -5"/></svg>`;
  const sync = () => {
    const text = sel.selectedOptions[0]?.textContent || "";
    btn.firstElementChild.textContent = text;
    btn.setAttribute("aria-label", `${sel.getAttribute("aria-label") || sel.closest(".ag-card-row")?.querySelector(".ag-row-title")?.textContent || "Choose"}: ${text}`);
  };
  // Code sets sel.value directly all over the app, and that fires no event.
  const native = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
  Object.defineProperty(sel, "value", {
    get: () => native.get.call(sel),
    set: (v) => {
      native.set.call(sel, v);
      sync();
    },
  });
  sel.addEventListener("change", sync);
  sel.style.display = "none";
  sel.after(btn);
  sync();

  let menu = null;
  let index = 0;
  const close = () => {
    menu?.remove();
    menu = null;
    btn.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", outside, true);
    window.removeEventListener("resize", close);
    document.removeEventListener("scroll", onScroll, true);
  };
  const outside = (e) => {
    if (!menu?.contains(e.target) && !btn.contains(e.target)) close();
  };
  const onScroll = (e) => {
    if (e.target !== menu) close();
  };
  const focusOpt = (i) => {
    const opts = Array.from(menu.children);
    index = Math.max(0, Math.min(opts.length - 1, i));
    opts.forEach((o, n) => o.classList.toggle("focus", n === index));
    opts[index]?.scrollIntoView({ block: "nearest" });
  };
  const choose = (i) => {
    const opt = sel.options[i];
    close();
    btn.focus();
    if (!opt || opt.value === sel.value) return;
    sel.value = opt.value;
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const open = () => {
    menu = document.createElement("div");
    menu.className = "sel-menu";
    menu.setAttribute("role", "listbox");
    Array.from(sel.options).forEach((o, i) => {
      const el = document.createElement("div");
      el.className = "sel-opt";
      el.setAttribute("role", "option");
      el.setAttribute("aria-selected", String(i === sel.selectedIndex));
      el.innerHTML = `<span>${escapeHtml(o.textContent)}</span><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12l5 5l10 -10"/></svg>`;
      el.addEventListener("pointerenter", () => focusOpt(i));
      el.addEventListener("click", () => choose(i));
      menu.appendChild(el);
    });
    document.body.appendChild(menu);
    const r = btn.getBoundingClientRect();
    const below = window.innerHeight - r.bottom - 14;
    const up = below < menu.offsetHeight && r.top > below;
    menu.style.minWidth = `${r.width}px`;
    menu.style.maxHeight = `${Math.min(320, up ? r.top - 14 : below)}px`;
    menu.style.left = `${Math.max(8, r.right - Math.max(menu.offsetWidth, r.width))}px`;
    if (up) menu.style.bottom = `${window.innerHeight - r.top + 5}px`;
    else menu.style.top = `${r.bottom + 5}px`;
    btn.setAttribute("aria-expanded", "true");
    focusOpt(sel.selectedIndex);
    document.addEventListener("pointerdown", outside, true);
    window.addEventListener("resize", close);
    document.addEventListener("scroll", onScroll, true);
  };
  btn.addEventListener("click", (e) => {
    e.preventDefault();
    menu ? close() : open();
  });
  btn.addEventListener("blur", () => setTimeout(() => menu && document.activeElement !== btn && close(), 150));
  btn.addEventListener("keydown", (e) => {
    if (!menu) {
      if (["ArrowDown", "ArrowUp"].includes(e.key)) {
        e.preventDefault();
        open();
      }
      return;
    }
    const step = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: sel.options.length - 1 }[e.key];
    if (step !== undefined) focusOpt(step);
    else if (e.key === "Enter" || e.key === " ") choose(index);
    else if (e.key === "Escape") close();
    else if (e.key.length === 1) {
      const hit = Array.from(sel.options).findIndex((o) => o.textContent.toLowerCase().startsWith(e.key.toLowerCase()));
      if (hit >= 0) focusOpt(hit);
    } else return;
    e.preventDefault();
    e.stopPropagation();
  });
}

function bindModelsViewEvents() {
  const $ = (id) => document.getElementById(id);
  document.querySelectorAll("#view-models .mx-tab").forEach((t) => t.addEventListener("click", () => setModelsNav(t.dataset.mnav)));
  document.querySelectorAll("[data-mnav-back]").forEach((b) => b.addEventListener("click", () => setModelsNav("providers")));
  document.querySelectorAll("#mx-filters .mx-chip").forEach((c) =>
    c.addEventListener("click", () => {
      state.modelsFilter = c.dataset.mxFilter;
      if ($("models-input-search")) $("models-input-search").value = "";
      renderModelsView();
    })
  );
  $("btn-mnav-add-provider")?.addEventListener("click", () => setModelsNav("add_provider"));
  document.querySelectorAll("[data-orch-slot]").forEach((b) =>
    b.addEventListener("click", () => {
      _orchPick.slot = b.dataset.orchSlot;
      renderOrchestratorPicker();
    })
  );
  $("mx-orch-search")?.addEventListener("input", renderOrchestratorPicker);
  document.querySelector('[data-mx-filter="thinking"]')?.insertAdjacentHTML("afterbegin", renderCapabilityIcons({ thinking: true }));
  document.querySelector('[data-mx-filter="vision"]')?.insertAdjacentHTML("afterbegin", renderCapabilityIcons({ vision: true }));
  document.querySelectorAll("select.glass-select").forEach(enhanceSelect);
  $("btn-mx-orch-save")?.addEventListener("click", saveOrchestratorPreset);
  $("btn-mx-orch-cancel")?.addEventListener("click", () => fillOrchestratorForm());

  const saveEngine = async () => {
    const port = Number($("engine-port-input").value);
    if (!Number.isInteger(port) || port < 1024 || port > 65535) return toast("Port must be between 1024 and 65535");
    const resp = await fetch("/api/settings/general", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        active_loader: $("engine-loader-select").value,
        server_port: port,
        server_enabled: $("set-server-enabled").checked,
        server_host: $("set-server-host").value.trim() || "127.0.0.1",
      }),
    }).catch(() => null);
    if (!resp?.ok) return toast("Couldn't save engine settings");
    const data = await resp.json();
    if (state.bootstrap) state.bootstrap.general_settings = data.general_settings;
    applyGeneralSettingsToModal(data.general_settings || {});
    toast("Engine settings saved");
  };
  ["engine-loader-select", "engine-port-input", "set-server-enabled", "set-server-host"].forEach((id) => $(id)?.addEventListener("change", saveEngine));

  const saveVoice = async () => {
    const r = await fetch("/api/voice/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        voice_provider: $("voice-provider-select").value,
        voice_model: $("voice-model-select").value,
        voice_language: $("voice-lang-select").value,
      }),
    }).catch(() => null);
    toast(r?.ok ? "Voice settings saved" : "Couldn't save voice settings");
    await refreshVoiceStatus();
  };
  ["voice-provider-select", "voice-model-select", "voice-lang-select"].forEach((id) => $(id)?.addEventListener("change", saveVoice));
}

/* ================= CLI PARITY: /side, /verify, /worktree, /oauth ================= */

const sideChat = { messages: [], abort: null, images: [], provider: "", model: "", level: "" };

/* The side chat follows the main chat until you pick something here. */
function sideModel() {
  const provider = sideChat.model ? sideChat.provider : state.activeProvider;
  const model = sideChat.model || state.activeModel;
  const meta = findModelMeta(provider, model) || {};
  const levels = meta.thinking && Array.isArray(meta.levels) ? meta.levels : [];
  const level = [sideChat.level, state.reasoningLevel, meta.default_level].find((l) => levels.includes(l)) || levels[0] || "off";
  return { provider, model, meta, levels, level };
}

function syncSideComposer() {
  const name = document.getElementById("side-model-name");
  if (!name) return;
  const { model, meta, levels, level } = sideModel();
  name.textContent = meta.name || model || "Select model";
  document.getElementById("btn-side-thinking").classList.toggle("hidden", !levels.length);
  document.getElementById("side-thinking-label").textContent = formatCapLabel(level);
}

function renderSideChips() {
  const host = document.getElementById("side-chips");
  host.innerHTML = "";
  sideChat.images.forEach((img) =>
    host.appendChild(
      buildImageChip(img, () => {
        sideChat.images.splice(sideChat.images.indexOf(img), 1);
        renderSideChips();
      })
    )
  );
}

function openSideMenu(id, title, items) {
  const pop = document.getElementById(id);
  const wasHidden = pop.classList.contains("hidden");
  toggleComposerPopover(id, false, wasHidden);
  if (!wasHidden) return;
  pop.innerHTML = `<div class="ag-pop-title">${title}</div>`;
  items.forEach(({ label, active, pick }) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `flyout-row${active ? " active" : ""}`;
    btn.innerHTML = `<span>${escapeHtml(label)}</span>${active ? `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12l5 5l10 -10"/></svg>` : ""}`;
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      pick();
      closeAllComposerPopovers();
      syncSideComposer();
    });
    pop.appendChild(btn);
  });
}

function openSideModelMenu() {
  const pop = document.getElementById("popover-side-model");
  const wasHidden = pop.classList.contains("hidden");
  toggleComposerPopover(pop.id, false, wasHidden);
  if (!wasHidden) return;
  const cur = sideModel();
  const use = (provider, model, level) => {
    Object.assign(sideChat, { provider, model }, level ? { level } : {});
    syncSideComposer();
  };
  renderModelMenu(pop, { ...cur, pick: use, lead: { label: "Same as main chat", active: !sideChat.model, pick: () => use("", "") } });
}

function openSideThinkingMenu() {
  const { levels, level } = sideModel();
  openSideMenu("popover-side-thinking", "Thinking", levels.map((l) => ({ label: formatCapLabel(l), active: l === level, pick: () => (sideChat.level = l) })));
}

function setSideBusy(busy) {
  const btn = document.getElementById("btn-side-send");
  if (!btn) return;
  btn.classList.toggle("is-stopping", busy);
  btn.title = busy ? "Stop" : "Send (Enter)";
  btn.innerHTML = busy
    ? `<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><rect x="5" y="5" width="14" height="14" rx="2"/></svg>`
    : `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5l0 14"/><path d="M18 11l-6 -6"/><path d="M6 11l6 -6"/></svg>`;
}

/* Each message is drawn once and kept. Only the running answer changes, so
   nothing blinks while the model thinks. */
const sideEls = new WeakMap();

function sideTurnEl() {
  const el = document.createElement("div");
  el.className = "msg-assistant-turn";
  el.innerHTML = `<div class="side-steps"></div><div class="assistant-md hidden"></div><div class="side-note hidden"></div>`;
  return el;
}

function fillSideTurn(el, { tools = [], text = "", note = "" }) {
  const steps = el.querySelector(".side-steps");
  tools.slice(steps.children.length).forEach(({ name, target }) => {
    const row = document.createElement("div");
    row.className = "side-step";
    row.innerHTML = `<span class="cli-tool-ico">${getToolIconSvg(name)}</span><span class="cli-tool-name">${escapeHtml(formatCliToolTitle(name))}</span><span class="cli-tool-arg">${escapeHtml(target)}</span>`;
    steps.appendChild(row);
  });
  const md = el.querySelector(".assistant-md");
  if (el._sideText !== text) {
    el._sideText = text;
    md.innerHTML = text ? formatMd(text) : "";
    md.classList.toggle("hidden", !text);
  }
  const foot = el.querySelector(".side-note");
  foot.textContent = note;
  foot.classList.toggle("hidden", !note);
}

function sideMessageEl(m) {
  let el = sideEls.get(m);
  if (el) return el;
  if (m.role === "user") {
    el = document.createElement("div");
    el.className = "msg-user-row";
    el.innerHTML = `<div class="msg-user-wrap"><div class="msg-user-bubble">${m.images?.length ? `<div class="msg-user-images${m.content ? "" : " no-text"}">${m.images.map((src) => `<img class="msg-user-img-thumb" src="${escapeHtml(src)}" alt="Attached image" />`).join("")}</div>` : ""}${escapeHtml(m.content)}</div></div>`;
    el.querySelectorAll("img").forEach((im) => im.addEventListener("click", () => openImageLightbox(im.src)));
  } else {
    el = sideTurnEl();
    fillSideTurn(el, { tools: m.tools, text: m.content, note: m.note });
  }
  sideEls.set(m, el);
  return el;
}

function renderSideMessages(live = null) {
  const host = document.getElementById("side-messages");
  if (!host) return;
  const stick = host.scrollHeight - host.scrollTop - host.clientHeight < 60;
  if (!sideChat.messages.length && !live) {
    host.innerHTML = `<div class="side-empty"><h4>Ask on the side</h4>It sees the recent main chat and can read files, but can't change anything.</div>`;
    return;
  }
  const want = sideChat.messages.map(sideMessageEl);
  if (live) {
    if (!live.el) {
      live.el = sideTurnEl();
      live.el.insertAdjacentHTML("beforeend", `<div class="cli-loading-block" role="status">${workingMark()}<span class="cli-loading-text"></span></div>`);
    }
    fillSideTurn(live.el, live);
    const label = live.text ? "Writing" : live.tools.length ? "Looking through the code" : "Thinking";
    const labelEl = live.el.querySelector(".cli-loading-text");
    if (labelEl.textContent !== label) labelEl.textContent = label;
    want.push(live.el);
  }
  Array.from(host.children).forEach((el) => want.includes(el) || el.remove());
  want.forEach((el, i) => host.children[i] === el || host.insertBefore(el, host.children[i] || null));
  if (stick || !live) host.scrollTop = host.scrollHeight;
}

function mainChatTurns() {
  return Array.from(document.querySelectorAll("#chat-messages .msg-user-bubble, #chat-messages .msg-assistant-turn .assistant-md"))
    .slice(-4)
    .map((el) => ({ role: el.classList.contains("assistant-md") ? "assistant" : "user", content: el.innerText.slice(0, 700) }));
}

function clearSideChat() {
  const running = sideChat.abort;
  sideChat.abort = null;
  running?.abort();
  sideChat.messages = [];
  sideChat.images.length = 0;
  renderSideChips();
  setSideBusy(false);
  renderSideMessages();
}

async function askSideChat(text) {
  const clean = String(text || "").trim();
  if (clean === "/clear") return clearSideChat();
  if ((!clean && !sideChat.images.length) || sideChat.abort) return;
  const use = sideModel();
  if (sideChat.images.length && !use.meta.vision) {
    toast(`${use.meta.name || use.model} can't read images. Pick a model with vision or remove the image.`);
    const inp = document.getElementById("side-input");
    if (inp && !inp.value) inp.value = clean;
    return;
  }
  sideChat.messages.push({ role: "user", content: clean, images: sideChat.images.map((i) => i.dataUrl) });
  sideChat.images.length = 0;
  renderSideChips();
  const live = { text: "", tools: [] };
  const abort = new AbortController();
  sideChat.abort = abort;
  setSideBusy(true);
  renderSideMessages(live);
  let answer = "";
  let note = "";
  try {
    const resp = await fetch("/api/side/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: abort.signal,
      body: JSON.stringify({
        messages: sideChat.messages.filter((m) => m.content || m.images?.length).map(({ role, content, images }) => ({ role, content, images })),
        main_context: mainChatTurns(),
        provider: use.provider,
        model: use.model,
        thinking_level: use.level,
      }),
    });
    if (!resp.ok) throw new Error((await resp.json().catch(() => ({}))).detail || `HTTP ${resp.status}`);
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();
      for (const part of parts) {
        if (!part.startsWith("data: ")) continue;
        const ev = JSON.parse(part.slice(6));
        if (ev.type === "text") live.text = ev.text;
        else if (ev.type === "tool") {
          live.tools.push({ name: ev.name, target: ev.target || "" });
          live.text = "";
        } else if (ev.type === "final") answer = ev.text;
        else if (ev.type === "error") throw new Error(ev.error);
      }
      if (sideChat.abort === abort) renderSideMessages(live);
    }
  } catch (err) {
    note = err.name === "AbortError" ? "Stopped" : `Error: ${err.message}`;
  }
  if (sideChat.abort !== abort) return; // cleared meanwhile
  sideChat.abort = null;
  answer = answer || live.text;
  if (!answer && !note) note = "No answer came back. Ask again.";
  const reply = { role: "assistant", content: answer, tools: live.tools, note };
  live.el.querySelector(".cli-loading-block")?.remove();
  fillSideTurn(live.el, { tools: live.tools, text: answer, note });
  sideEls.set(reply, live.el);
  sideChat.messages.push(reply);
  setSideBusy(false);
  renderSideMessages();
}

async function toggleSideChat(prompt = "") {
  if (state.secondaryView === "side" && !prompt) return closeSecondaryPanel("side");
  await openSecondaryPanel("side");
  if (prompt) askSideChat(prompt);
}

async function worktreeAction(action, name) {
  const r = await fetch(`/api/worktrees/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || !d.ok) {
    toast(d.error || d.detail || `Worktree ${action} failed`);
    return null;
  }
  return d;
}

async function createWorktree(name) {
  const d = await worktreeAction("create", name);
  if (!d) return;
  closeAllComposerPopovers();
  await switchWorkspacePath(d.path);
  toast(`Working in ${d.branch}`);
}

async function finishWorktree(action, name) {
  const d = await worktreeAction(action, name);
  if (d) toast(action === "merge" ? `Merged ${d.merged_branch} into ${d.into_branch}` : "Worktree removed");
  await refreshBootstrap();
  await populateBranchPopover();
}

async function openBranchPopover() {
  if (!state.bootstrap?.git?.is_repo) return toast("This project isn't a git repository");
  await populateBranchPopover();
  toggleComposerPopover("popover-branch", true, true);
}

async function populateWorktrees() {
  const host = document.getElementById("worktree-options");
  const d = await fetch("/api/worktrees").then((r) => r.json()).catch(() => null);
  if (!d?.is_git) {
    host.innerHTML = "";
    return;
  }
  host.innerHTML = `
    <div class="pop-divider"></div>
    <div class="pop-header"><span>Worktrees</span></div>
    <div class="wt-note">Separate copies of the project, each on its own branch.</div>
    <div class="pop-list"></div>
    <form class="pop-inline-form"><input type="text" placeholder="New worktree name..." aria-label="Worktree name" /><button class="ed-action-btn compact">Create</button></form>
  `;
  const list = host.querySelector(".pop-list");
  d.worktrees.forEach((wt) => {
    const row = document.createElement("div");
    row.className = `wt-row${wt.active ? " active" : ""}`;
    const ask = (action) => {
      row.innerHTML = `
        <span class="wt-ask">${action === "merge" ? "Merge into the main checkout? Uncommitted changes are committed first, then this copy is removed." : "Remove this copy? Its branch and any unmerged work are deleted for good."}</span>
        <span class="wt-acts"><button type="button" class="ed-action-btn compact" data-no>Cancel</button><button type="button" class="ed-action-btn compact ${action === "merge" ? "primary" : "danger-soft"}" data-yes>${action === "merge" ? "Merge" : "Remove"}</button></span>
      `;
      row.querySelector("[data-no]").addEventListener("click", draw);
      row.querySelector("[data-yes]").addEventListener("click", (e) => {
        row.querySelectorAll("button").forEach((b) => (b.disabled = true));
        finishWorktree(action, wt.name);
      });
    };
    const draw = () => {
      row.innerHTML = `
        <button type="button" class="wt-open" title="${escapeHtml(wt.path)}"><span>${escapeHtml(wt.branch)}</span>${wt.active ? "<i>Open</i>" : ""}</button>
        ${wt.managed ? `<span class="wt-acts"><button type="button" class="ed-action-btn compact" data-act="merge">Merge</button><button type="button" class="ed-action-btn compact" data-act="remove">Remove</button></span>` : ""}
      `;
      row.querySelector(".wt-open").addEventListener("click", async () => {
        if (wt.active) return;
        closeAllComposerPopovers();
        await switchWorkspacePath(wt.path);
      });
      row.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", () => ask(b.dataset.act)));
    };
    draw();
    list.appendChild(row);
  });
  host.querySelector("form").addEventListener("submit", (e) => {
    e.preventDefault();
    const name = host.querySelector("input").value.trim();
    if (name) createWorktree(name);
  });
}

function setOauthStatus(html) {
  const el = document.getElementById("oauth-status");
  if (!el) return;
  el.innerHTML = html;
  el.classList.toggle("hidden", !html);
}

async function loadOauthPane() {
  const accHost = document.getElementById("oauth-accounts");
  const provHost = document.getElementById("oauth-providers");
  if (!accHost || !provHost) return;
  const d = await fetch("/api/oauth/accounts").then((r) => r.json()).catch(() => null);
  if (!d?.ok) {
    accHost.innerHTML = `<div class="mx-empty">Couldn't load accounts.</div>`;
    return;
  }
  accHost.innerHTML = d.accounts.length ? "" : `<div class="mx-empty">No accounts connected.</div>`;
  d.accounts.forEach((a) => {
    const row = document.createElement("div");
    row.className = "ag-card-row";
    row.innerHTML = `<div><div class="ag-row-title">${escapeHtml(a.label)}</div><div class="ag-row-desc">${a.expired ? "Expired, connect again" : "Connected"}</div></div><button type="button" class="ed-action-btn danger-soft">Disconnect</button>`;
    row.querySelector("button").addEventListener("click", async () => {
      if (!window.confirm(`Disconnect ${a.label}?`)) return;
      await fetch("/api/oauth/remove", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: a.id }) });
      loadOauthPane();
    });
    accHost.appendChild(row);
  });
  provHost.innerHTML = "";
  // Only these two have a sign-in flow in core/oauth.py.
  d.providers.filter((p) => ["openrouter_oauth", "github_copilot"].includes(p.id)).forEach((p) => {
    const row = document.createElement("div");
    row.className = "ag-card-row";
    row.innerHTML = `<div class="ag-row-title">${escapeHtml(p.name)}</div><button type="button" class="ed-action-btn">Connect</button>`;
    const btn = row.querySelector("button");
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      setOauthStatus("Finish signing in on the page that just opened. This waits up to 2 minutes.");
      const res = await fetch("/api/oauth/connect", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ provider: p.id }) }).then((r) => r.json()).catch((err) => ({ ok: false, error: err.message }));
      btn.disabled = false;
      if (res.user_code) setOauthStatus(`Enter code <strong>${escapeHtml(res.user_code)}</strong> at ${escapeHtml(res.verification_uri)}`);
      else setOauthStatus(escapeHtml(res.ok ? res.message : res.error || "Sign-in failed"));
      if (res.ok && !res.user_code) {
        await refreshBootstrap();
        loadOauthPane();
      }
    });
    provHost.appendChild(row);
  });
}

function bindCliParityEvents() {
  const $ = (id) => document.getElementById(id);
  $("side-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    if (sideChat.abort) return sideChat.abort.abort();
    const inp = $("side-input");
    const text = inp.value;
    inp.value = "";
    askSideChat(text);
  });
  $("side-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      if (!sideChat.abort) $("side-form").requestSubmit();
    }
  });
  $("btn-side-model")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const wasHidden = $("popover-side-model").classList.contains("hidden");
    openSideModelMenu();
    if (wasHidden) {
      refreshOpenMenu("popover-side-model", () => {
        $("popover-side-model").classList.add("hidden");
        openSideModelMenu();
      });
    }
  });
  $("btn-side-thinking")?.addEventListener("click", (e) => {
    e.stopPropagation();
    openSideThinkingMenu();
  });
  const addSideImages = async (files) => {
    for (const f of files) await addImageAttachmentFromFile(f, sideChat.images);
    $("side-input").focus();
  };
  $("btn-side-image")?.addEventListener("click", () => $("side-image-input").click());
  $("side-image-input")?.addEventListener("change", async (e) => {
    await addSideImages(Array.from(e.target.files));
    e.target.value = "";
  });
  const pane = $("view-side");
  const drag = (on) => $("side-form").classList.toggle("drag-over", on);
  pane?.addEventListener("dragover", (e) => {
    if (!Array.from(e.dataTransfer?.types || []).includes("Files")) return;
    e.preventDefault();
    e.stopPropagation(); // the window handler would mark it as not droppable
    e.dataTransfer.dropEffect = "copy";
    drag(true);
  });
  pane?.addEventListener("dragleave", (e) => {
    if (!pane.contains(e.relatedTarget)) drag(false);
  });
  pane?.addEventListener("drop", async (e) => {
    drag(false);
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    const images = Array.from(e.dataTransfer.files).filter(isImageAttachmentFile);
    if (!images.length) return toast("Only images can be dropped here");
    await addSideImages(images);
  });
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey && e.key === "\\") || (e.altKey && !e.ctrlKey && e.key.toLowerCase() === "s")) {
      e.preventDefault();
      toggleSideChat();
    }
  });
  document.querySelector('.settings-tab[data-stab="oauth"]')?.addEventListener("click", loadOauthPane);
}

/* ================= INLINE SLASH & FILE AUTOCOMPLETE ================= */

function updateAutocomplete() {
  const inp = document.getElementById("composer-input");
  const pop = document.getElementById("composer-autocomplete");
  const list = document.getElementById("autocomplete-list");
  const title = document.getElementById("autocomplete-title");
  if (!inp || !pop || !list) return;

  const val = inp.value;
  const pos = inp.selectionStart ?? val.length;
  const before = val.slice(0, pos);

  if (before.startsWith("/") && !before.includes("\n") && !before.includes(" ")) {
    state.acMode = "slash";
    state.acTokenStart = 0;
    const query = before.toLowerCase();
    // Exact name first, then names that start with the text, then the rest.
    const rank = (c) => (c.cmd === query ? 0 : c.cmd.startsWith(query) ? 1 : c.cmd.includes(query.slice(1)) ? 2 : 3);
    state.acItems = [...SLASH_COMMANDS, ...(state.customCommands || [])]
      .filter((c) => rank(c) < 3 || (query.length > 3 && c.desc.toLowerCase().includes(query.slice(1))))
      .sort((a, b) => rank(a) - rank(b));
    title.textContent = `Commands (${state.acItems.length})`;
  } else {
    const atMatch = before.match(/(^|\s)@([^\s]*)$/);
    if (atMatch) {
      state.acMode = "mention";
      state.acTokenStart = before.length - atMatch[2].length - 1;
      const q = atMatch[2].toLowerCase();
      state.acItems = state.filePaths
        .filter((p) => !/(?:^|\/)(?:node_modules[^/]*|\.git|\.venv|venv|__pycache__|target|dist|build)(?:\/|$)/i.test(p))
        .filter((p) => !q || p.toLowerCase().includes(q))
        .slice(0, 50)
        .map((p) => ({ cmd: p, label: p.split("/").pop(), desc: p }));
      title.textContent = "Attach Workspace File";
    } else {
      state.acMode = null;
      state.acItems = [];
    }
  }

  if (!state.acItems.length) {
    pop.classList.add("hidden");
    return;
  }

  state.acIndex = 0;
  list.innerHTML = "";
  state.acItems.forEach((it, idx) => {
    const row = document.createElement("button");
    row.className = `ac-row${idx === state.acIndex ? " selected" : ""}`;
    if (state.acMode === "mention") {
      row.innerHTML = `<span class="ac-file-left">${getFileIconHtml(it.label)}<span>${escapeHtml(it.label)}</span></span><span class="ac-desc">${escapeHtml(it.desc)}</span>`;
    } else {
      const bareName = String(it.cmd || "").replace(/^\//, "");
      row.innerHTML = `<span class="ac-cmd-left">${getSlashCommandIconHtml(it.icon)}<span>${escapeHtml(bareName)}</span></span><span class="ac-desc">${escapeHtml(it.desc)}</span>`;
    }
    row.addEventListener("click", (e) => {
      e.stopPropagation();
      applyAutocompleteItem(it);
    });
    list.appendChild(row);
  });
  pop.classList.remove("hidden");
  list.scrollTop = 0;
}

function updateAutocompleteSelection() {
  const list = document.getElementById("autocomplete-list");
  if (!list) return;
  const rows = list.querySelectorAll(".ac-row");
  rows.forEach((row, idx) => {
    const isSel = idx === state.acIndex;
    row.classList.toggle("selected", isSel);
    if (isSel) {
      row.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  });
}

function applyAutocompleteItem(it) {
  const inp = document.getElementById("composer-input");
  const pop = document.getElementById("composer-autocomplete");
  pop?.classList.add("hidden");
  if (state.acMode === "slash") {
    inp.value = it.cmd;
    state.acMode = null;
    runSlashCommand(it.cmd);
    inp.value = "";
  } else if (state.acMode === "mention") {
    const val = inp.value;
    const pos = inp.selectionStart ?? val.length;
    const head = val.slice(0, state.acTokenStart);
    const tail = val.slice(pos);
    inp.value = (head + tail).replace(/  +/g, " ").trimStart();
    togglePinnedFile(it.cmd, true);
    state.acMode = null;
    inp.focus();
  }
  autoResizeComposer();
}

function autoResizeComposer() {
  const inp = document.getElementById("composer-input");
  if (!inp) return;
  inp.style.height = "auto";
  inp.style.height = Math.min(150, Math.max(24, inp.scrollHeight)) + "px";
}

async function submitAddMcpServer(nameInp, cmdInp, argsInp) {
  const name = (nameInp?.value || "").trim();
  const command = (cmdInp?.value || "").trim();
  const args = (argsInp?.value || "").trim();
  if (!name || !command) return toast("Server name and command/URL are required");
  const resp = await fetch("/api/mcp/add", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, command, args }),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    return toast(err.detail || "Failed to add MCP server");
  }
  const data = await resp.json();
  if (state.bootstrap && Array.isArray(data.mcp_servers)) {
    state.bootstrap.mcp_servers = data.mcp_servers;
  }
  if (nameInp) nameInp.value = "";
  if (cmdInp) cmdInp.value = "";
  if (argsInp) argsInp.value = "";
  renderOrbitPanels();
  toast(`Added MCP server: ${name}`);
}

function openSubagentInspector(subagentId) {
  state.activeSubagentId = String(subagentId || "");
  const subs = state.bootstrap?.subagents || [];
  const item = subs.find((s) => String(s.id || "") === state.activeSubagentId) || subs[0];
  if (item) {
    state.activeSubagentId = String(item.id || "");
    SUBAPP_VIEW_MAP.subagent.label = `Subagent: ${item.role || item.name || "Agent"}`;
  } else {
    SUBAPP_VIEW_MAP.subagent.label = "Subagent";
  }
  openSecondaryPanel("subagent");
  renderSubagentInspector();
}

function renderSubagentInspector() {
  const subs = state.bootstrap?.subagents || [];
  const item = subs.find((s) => String(s.id || "") === String(state.activeSubagentId || "")) || subs[0];
  const titleEl = document.getElementById("subagent-pane-title");
  const statusEl = document.getElementById("subagent-pane-status");
  const elapsedEl = document.getElementById("subagent-pane-elapsed");
  const stopBtn = document.getElementById("btn-subagent-pane-stop");
  const bodyEl = document.getElementById("subagent-pane-body");
  if (!bodyEl) return;

  if (!item) {
    if (titleEl) titleEl.textContent = "Subagent";
    statusEl?.classList.add("hidden");
    elapsedEl?.classList.add("hidden");
    stopBtn?.classList.add("hidden");
    bodyEl.innerHTML = `<div class="orbit-card" style="color:var(--text-muted);">Select a subagent from the chat or Background Tasks to inspect its tool calls and report.</div>`;
    return;
  }

  const role = String(item.role || item.name || "Subagent");
  const st = String(item.status || "running").toLowerCase();
  const isDone = st === "finished" || st === "completed";
  const isErr = st === "failed" || st === "error" || st === "cancelled";
  if (titleEl) titleEl.textContent = role;
  if (statusEl) {
    statusEl.textContent = isErr ? st : "running";
    statusEl.classList.toggle("hidden", isDone);
  }
  if (elapsedEl) {
    const secs = Number(item.elapsed || 0);
    if (secs > 0.05) {
      elapsedEl.textContent = `${secs.toFixed(1)}s`;
      elapsedEl.classList.remove("hidden");
    } else {
      elapsedEl.classList.add("hidden");
    }
  }
  if (stopBtn) {
    const canStop = st === "running" || st === "pending";
    stopBtn.classList.toggle("hidden", !canStop);
    stopBtn.onclick = async () => {
      const res = await fetch("/api/subagents/cancel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: item.id }),
      });
      if (res.ok) {
        const data = await res.json();
        if (state.bootstrap && Array.isArray(data.subagents)) state.bootstrap.subagents = data.subagents;
        renderOrbitPanels();
        renderSubagentInspector();
        toast("Subagent stopped");
      }
    };
  }

  const live = st === "running" || st === "pending";
  const steps = (Array.isArray(item.events) ? item.events : []).filter((e) => e && e.type !== "thinking");
  if (live && item.tool) steps.push({ tool: item.tool, target: item.tool === "thinking" ? "" : item.arg, going: true });
  const report = live ? "" : String(item.output || item.summary || "").trim();
  if (report && String(steps[steps.length - 1]?.content || "").trim() !== report) steps.push({ type: "text", content: report });
  renderAgentRun(bodyEl, `subagent:${item.id}`, item.goal, steps, live);
}

/** Everything an agent did, drawn like a chat, with its task below. For subagents and automations. */
function renderAgentRun(host, key, goal, steps, live = false) {
  const mark = JSON.stringify([key, goal, steps.length, steps[steps.length - 1]?.tool, steps[steps.length - 1]?.target, steps[steps.length - 1]?.content, live]);
  if (host.dataset.mark === mark) return;
  const before = host.dataset.key === key ? host.querySelector(".run-chat") : null;
  const top = before?.scrollTop || 0;
  const atEnd = before && before.scrollHeight - before.scrollTop - before.clientHeight < 40;
  host.dataset.mark = mark;
  host.dataset.key = key;
  host.innerHTML = `<div class="run-chat"></div>${goal ? `<div class="run-task"><b>Task</b><p>${escapeHtml(goal)}</p></div>` : ""}`;
  const chat = host.firstElementChild;
  const card = createAssistantTurnCard("", "", false, false, chat);
  card.el.querySelector(".turn-head").remove();
  steps.forEach((ev, i) => {
    if (!ev.tool || ev.type === "text") return card.appendToken(`${ev.content || ev.text || ""}\n\n`);
    const step = { id: `run_${i}`, name: ev.tool, args: String(ev.target || ev.arg || ""), historical: !ev.going };
    card.startTool(step);
    if (ev.going) return;
    const r = ev.result || {};
    card.finishTool({ ...step, ok: ev.ok !== false && ev.success !== false, preview: String(r.content || r.output || r.error || ev.output || ""), result: r });
  });
  if (!live) card.setDone();
  chat.scrollTop = atEnd && live ? chat.scrollHeight : top;
}

function renderOrbitPanels() {
  const subs = state.bootstrap?.subagents || [];
  const mcps = state.bootstrap?.mcp_servers || [];
  const cps = state.bootstrap?.checkpoints || [];

  const subHtml = subs.length
    ? subs.map((s) => {
        const st = String(s.status || "running").toLowerCase();
        const canCancel = st === "running" || st === "pending";
        const toolCnt = Array.isArray(s.events) ? s.events.filter((e) => e && e.tool && e.type !== "text" && e.type !== "thinking").length : 0;
        return `<div class="orbit-card sub-orbit-open" data-sub-open="${escapeHtml(s.id || "")}" style="cursor:pointer;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
            <div><strong>${escapeHtml(s.name || s.role || "Subagent")}</strong> <span class="cap-tag">${escapeHtml(st)}</span>${toolCnt ? ` <span class="cap-tag">${toolCnt} tools</span>` : ""}</div>
            <div style="display:flex;align-items:center;gap:6px;">
              ${canCancel ? `<button class="ed-action-btn compact btn-sub-cancel" data-sub-id="${escapeHtml(s.id || "")}" type="button">Stop</button>` : ""}
              <span style="font-size:11.5px;color:var(--text-muted);">Inspect ↗</span>
            </div>
          </div>
          <div style="font-size:11.5px;color:var(--text-secondary);margin-top:4px;">${escapeHtml(s.summary || s.goal || "")}</div>
        </div>`;
      }).join("")
    : `<div class="mx-empty">Nothing is running. Subagents and background commands show up here.</div>`;

  const mcpHtml = mcps.length
    ? mcps
        .map(
          (m) => `
          <div class="cp-row">
            <div class="cp-meta">
              <div class="cp-title">${escapeHtml(m.name)} <span class="cap-tag">${escapeHtml(m.type)}</span></div>
              <div class="cp-sub">${escapeHtml(m.target)}</div>
            </div>
            <button class="ed-action-btn compact btn-mcp-del" data-mcp-del="${escapeHtml(m.name)}" type="button">Remove</button>
          </div>`
        )
        .join("")
    : `<div class="orbit-card" style="color:var(--text-muted);">No MCP servers configured in mcp_config.json</div>`;

  const cpHtml = cps.length
    ? cps.map((c) => `<div class="orbit-card"><strong>${escapeHtml(c.prompt || c.id)}</strong> <span class="cap-tag">${escapeHtml(c.timestamp)}</span></div>`).join("")
    : `<div class="mx-empty">No checkpoints yet.</div>`;

  [["orbit-subagent-count", subs.length], ["orbit-mcp-count", mcps.length], ["orbit-cp-count", cps.length],
   ["set-orbit-sub-count", subs.length], ["set-orbit-mcp-count", mcps.length], ["set-orbit-cp-count", cps.length]]
    .forEach(([id, v]) => { const el = document.getElementById(id); if (el) el.textContent = String(v); });

  [["orbit-subagents-list", subHtml], ["set-orbit-sub-list", subHtml],
   ["orbit-mcp-list", mcpHtml], ["set-orbit-mcp-list", mcpHtml],
   ["orbit-checkpoints-list", cpHtml], ["set-orbit-cp-list", cpHtml]]
    .forEach(([id, h]) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.innerHTML = h;
      if (id === "orbit-subagents-list" || id === "set-orbit-sub-list") {
        el.querySelectorAll(".sub-orbit-open").forEach((cardEl) => {
          cardEl.addEventListener("click", (ev) => {
            if (ev.target.closest(".btn-sub-cancel")) return;
            const sid = cardEl.dataset.subOpen || "";
            if (sid) openSubagentInspector(sid);
          });
        });
        el.querySelectorAll(".btn-sub-cancel").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const sid = btn.dataset.subId || "";
            if (!sid) return;
            const res = await fetch("/api/subagents/cancel", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ id: sid }),
            });
            if (res.ok) {
              const data = await res.json();
              if (state.bootstrap && Array.isArray(data.subagents)) {
                state.bootstrap.subagents = data.subagents;
              }
              renderOrbitPanels();
              toast("Subagent stopped");
            }
          });
        });
      }
      if (id === "orbit-mcp-list" || id === "set-orbit-mcp-list") {
        el.querySelectorAll(".btn-mcp-del").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const targetName = btn.dataset.mcpDel || "";
            if (!targetName) return;
            const res = await fetch(`/api/mcp/remove?name=${encodeURIComponent(targetName)}`, { method: "DELETE" });
            if (res.ok) {
              const data = await res.json();
              if (state.bootstrap && Array.isArray(data.mcp_servers)) {
                state.bootstrap.mcp_servers = data.mcp_servers;
              }
              renderOrbitPanels();
              toast(`Removed MCP: ${targetName}`);
            }
          });
        });
      }
    });
}

async function openCustomizationReader(title, relPath) {
  const modal = document.getElementById("customization-reader-modal");
  const tEl = document.getElementById("reader-title");
  const pEl = document.getElementById("reader-path");
  const bEl = document.getElementById("reader-body");
  if (!modal || !bEl) return;
  if (tEl) tEl.textContent = title || relPath;
  if (pEl) pEl.textContent = relPath;
  bEl.textContent = "Loading...";
  modal.classList.remove("hidden");
  try {
    const resp = await fetch(`/api/editor/file?path=${encodeURIComponent(relPath)}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    bEl.textContent = data.content || "(empty file)";
  } catch (err) {
    bEl.textContent = `Could not read ${relPath}: ${err.message}`;
  }
}

function setSegValue(inputId, val) {
  const inp = document.getElementById(inputId);
  if (inp && val !== undefined) inp.value = String(val);
  const wrap = document.querySelector(`.seg-switch[data-seg-input="${inputId}"]`);
  if (wrap) {
    wrap.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.segVal === String(val));
    });
  }
}

function applyModePermissionsToUI(modeVal) {
  const m = normalizeMode(modeVal);
  const perms = state.modePermissions?.[m] || { read: "allow", write: "ask", edit: "ask", command: "ask" };
  setSegValue("set-perm-read", perms.read || "allow");
  setSegValue("set-perm-write", perms.write || "ask");
  setSegValue("set-perm-edit", perms.edit || "ask");
  setSegValue("set-perm-command", perms.command || "ask");
}

async function startScratchWithoutProject() {
  state.scratchNoProject = true;
  try { localStorage.setItem("cmdai_scratch_no_project", "1"); } catch {}
  try {
    const r = await fetch("/api/workspace/switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ workdir: "__withoutprojectweb__", create_if_missing: true }),
    });
    const sw = await r.json().catch(() => ({}));
    if (sw && sw.workdir) state.workdir = sw.workdir;
  } catch {}
  startNewConversation(true);
  const lbl = document.getElementById("ctx-workdir-label");
  if (lbl) lbl.textContent = "Without Project";
  document.getElementById("ctx-branch-wrap")?.classList.add("hidden");
  renderWorkspacesSidebar();
  toast("Started conversation without project");
}

function applyGeneralSettingsToModal(gs) {
  const setVal = (id, val) => { const el = document.getElementById(id); if (el && val !== undefined) el.value = String(val); };
  const setChk = (id, val) => { const el = document.getElementById(id); if (el && val !== undefined) el.checked = Boolean(val); };

  setSegValue("set-agent-mode", normalizeMode(gs.mode));
  setChk("set-teams", gs.enable_teams !== false);
  setChk("set-worktree", Boolean(gs.enable_worktree));
  setVal("set-compact-at", gs.auto_compact_threshold ?? 97);
  setChk("set-trim-history", gs.trim_history !== false);
  setChk("set-browser-enabled", Boolean(gs.browser_enabled));
  setChk("set-auto-update", Boolean(gs.auto_update));
  setChk("set-rail", localStorage.getItem("cmdai_session_rail") !== "0");

  setSegValue("set-perm-read", gs.perm_read || "allow");
  setSegValue("set-perm-write", gs.perm_write || "ask");
  setSegValue("set-perm-edit", gs.perm_edit || "ask");
  setSegValue("set-perm-command", gs.perm_command || "ask");

  setChk("set-enable-anim", gs.enable_thinking_animation !== false);
  document.body.classList.toggle("no-anim", gs.enable_thinking_animation === false);

  setChk("set-server-enabled", gs.server_enabled !== false);
  setVal("set-server-host", gs.server_host || "127.0.0.1");
  setVal("engine-port-input", gs.server_port ?? 8080);
  if (gs.active_loader) setVal("engine-loader-select", gs.active_loader);

  setVal("set-editor-fontsize", gs.font_size ?? 13);
  setVal("set-editor-tabsize", gs.tab_size ?? 4);
  setVal("set-terminal-shell", gs.shell || "powershell.exe");

  editor.applyPreferences({ fontSize: gs.font_size || 13, tabSize: gs.tab_size || 4 });
}

function bindEvents() {
  document.querySelectorAll(".seg-switch .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const wrap = btn.closest(".seg-switch");
      const targetId = wrap?.dataset.segInput;
      if (!targetId) return;
      const val = btn.dataset.segVal;
      setSegValue(targetId, val);
      if (targetId === "set-agent-mode") {
        applyModePermissionsToUI(val);
      } else if (["set-perm-read", "set-perm-write", "set-perm-edit", "set-perm-command"].includes(targetId)) {
        const activeMode = normalizeMode(document.getElementById("set-agent-mode")?.value || state.mode);
        const field = targetId.replace("set-perm-", "");
        if (!state.modePermissions[activeMode]) {
          state.modePermissions[activeMode] = { read: "allow", write: "ask", edit: "ask", command: "ask" };
        }
        state.modePermissions[activeMode][field] = val;
        localStorage.setItem("cmdai_mode_permissions", JSON.stringify(state.modePermissions));
      }
    });
  });

  document.getElementById("btn-close-reader")?.addEventListener("click", () => {
    document.getElementById("customization-reader-modal")?.classList.add("hidden");
  });
  document.getElementById("customization-reader-modal")?.addEventListener("click", (e) => {
    if (e.target.id === "customization-reader-modal") {
      e.target.classList.add("hidden");
    }
  });

  ["popover-add", "popover-context", "popover-model", "popover-thinking", "popover-permissions", "popover-workdir", "popover-branch", "popover-tasks", "composer-autocomplete"].forEach((id) => {
    document.getElementById(id)?.addEventListener("click", (e) => e.stopPropagation());
  });

  document.addEventListener("click", (e) => {
    const img = e.target.closest?.(".md-img img");
    if (img) openImageLightbox(img.src, img.alt);
  });
  // Neither event bubbles, so both are caught on the way down.
  document.addEventListener("load", (e) => e.target.matches?.(".md-img img") && stickToBottom(), true);
  document.addEventListener("error", (e) => {
    if (!e.target.matches?.(".md-img img")) return;
    const note = document.createElement("div");
    note.className = "img-missing";
    note.textContent = `Image not available: ${e.target.dataset.path}`;
    e.target.replaceWith(note);
  }, true);
  const chatScroll = document.getElementById("chat-scroll");
  let lastTop = 0;
  chatScroll.addEventListener("scroll", () => {
    // The event comes late, when the reply has already grown, so only moving up means "stop".
    const top = chatScroll.scrollTop;
    if (chatScroll.scrollHeight - top - chatScroll.clientHeight < 60) following = true;
    else if (top < lastTop - 2) following = false;
    lastTop = top;
  }, { passive: true });
  document.getElementById("btn-toggle-sidebar")?.addEventListener("click", () => {
    document.getElementById("left-sidebar")?.classList.add("collapsed");
    document.getElementById("btn-expand-sidebar")?.classList.remove("hidden");
  });
  document.getElementById("btn-expand-sidebar")?.addEventListener("click", () => {
    document.getElementById("left-sidebar")?.classList.remove("collapsed");
    document.getElementById("btn-expand-sidebar")?.classList.add("hidden");
  });

  document.addEventListener("keydown", (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== "b") return;
    e.preventDefault();
    const hidden = document.getElementById("left-sidebar").classList.contains("collapsed");
    document.getElementById(hidden ? "btn-expand-sidebar" : "btn-toggle-sidebar").click();
  });

  document.getElementById("btn-new-thread")?.addEventListener("click", () => startNewConversation(true));
  document.getElementById("btn-topbar-new-tab")?.addEventListener("click", () => startNewConversation(true));
  document.getElementById("btn-nav-models")?.addEventListener("click", () => openModelsView("show_in_input"));
  document.getElementById("btn-add-workspace")?.addEventListener("click", (e) => {
    e.stopPropagation();
    document.getElementById("sb-plus-menu")?.classList.toggle("hidden");
  });
  document.getElementById("btn-plus-with-project")?.addEventListener("click", () => {
    document.getElementById("sb-plus-menu")?.classList.add("hidden");
    openNewProjectDialog();
  });
  document.getElementById("btn-plus-without-project")?.addEventListener("click", () => {
    document.getElementById("sb-plus-menu")?.classList.add("hidden");
    startScratchWithoutProject();
  });
  document.getElementById("btn-pop-without-project")?.addEventListener("click", () => {
    closeAllComposerPopovers();
    startScratchWithoutProject();
  });
  document.addEventListener("click", () => {
    document.getElementById("sb-plus-menu")?.classList.add("hidden");
  });
  bindProjects();
  document.getElementById("btn-nav-automations").addEventListener("click", () => openAutomationsView());
  bindContextRing();

  // Top-right Overview dropdown
  const ovBtn = document.getElementById("btn-overview-menu");
  const ovPop = document.getElementById("overview-popover");
  ovBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    const isHidden = ovPop.classList.contains("hidden");
    if (isHidden) renderOverviewHead();
    ovPop.classList.toggle("hidden", !isHidden);
    ovBtn.classList.toggle("open", isHidden);
  });
  bindSessionPanel();
  document.querySelectorAll(".ov-item[data-ov-action]").forEach((b) => {
    b.addEventListener("click", () => openSecondaryPanel(b.dataset.ovAction));
  });
  document.querySelectorAll("[data-run-cmd]").forEach((b) => b.addEventListener("click", () => runSlashCommand(b.dataset.runCmd)));
  document.getElementById("btn-close-secondary")?.addEventListener("click", closeSecondaryPanel);

  // Composer strip & footer popovers anchored directly above each button
  document.getElementById("btn-ctx-workdir")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const searchInp = document.getElementById("workdir-search-input");
    if (searchInp) searchInp.value = "";
    populateWorkdirPopover();
    // The list opens upwards, so it can only be as tall as the room above the button.
    document.getElementById("workdir-options-list").style.maxHeight = `${Math.max(130, Math.min(340, e.currentTarget.getBoundingClientRect().top - 220))}px`;
    toggleComposerPopover("popover-workdir", true);
    if (!mobileUI.isMobile) setTimeout(() => searchInp?.focus(), 20);
  });
  document.getElementById("workdir-search-input")?.addEventListener("input", () => populateWorkdirPopover());
  document.getElementById("workdir-search-input")?.addEventListener("click", (e) => e.stopPropagation());
  document.getElementById("popover-workdir").addEventListener("keydown", (e) => {
    const rows = Array.from(document.querySelectorAll("#workdir-options-list .wd-row"));
    if (e.key === "Enter" && e.target.id === "workdir-search-input") rows[0]?.click();
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const at = rows.indexOf(document.activeElement) + (e.key === "ArrowDown" ? 1 : -1);
    (rows[at] || (at < 0 ? document.getElementById("workdir-search-input") : rows[rows.length - 1]))?.focus();
  });
  document.getElementById("btn-pop-new-project")?.addEventListener("click", (e) => {
    e.stopPropagation();
    closeAllComposerPopovers();
    openNewProjectDialog();
  });
  document.getElementById("btn-ctx-branch")?.addEventListener("click", async (e) => {
    e.stopPropagation();
    await populateBranchPopover();
    toggleComposerPopover("popover-branch", true);
  });

  document.getElementById("btn-composer-model")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const wasHidden = document.getElementById("popover-model")?.classList.contains("hidden");
    toggleComposerPopover("popover-model", false, wasHidden);
    if (wasHidden) {
      populateModelPopover();
      refreshOpenMenu("popover-model", populateModelPopover);
    }
  });
  document.getElementById("btn-side-models-window")?.addEventListener("click", () => {
    closeAllComposerPopovers();
    openModelsView();
  });
  document.getElementById("btn-open-models-window")?.addEventListener("click", () => {
    closeAllComposerPopovers();
    openModelsView("show_in_input");
  });

  document.getElementById("btn-composer-thinking")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const wasHidden = document.getElementById("popover-thinking")?.classList.contains("hidden");
    toggleComposerPopover("popover-thinking", false, wasHidden);
    if (wasHidden) populateThinkingPopover();
  });

  document.getElementById("btn-cycle-mode")?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleComposerPopover("popover-permissions");
  });
  document.querySelectorAll(".perm-option").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      state.mode = normalizeMode(btn.dataset.permMode);
      updateModeUI();
      closeAllComposerPopovers();
      await saveActiveModelSettings(state.activeProvider, state.activeModel);
      toast(`Mode: ${state.mode}`);
    });
  });

  document.getElementById("btn-pin-file")?.addEventListener("click", (e) => {
    e.stopPropagation();
    closeAllComposerPopovers();
    const inp = document.getElementById("composer-input");
    if (!inp) return;
    inp.value = inp.value ? `${inp.value.trimEnd()} @` : "@";
    inp.focus();
    updateAutocomplete();
  });

  const imgInputEl = document.getElementById("composer-image-input");
  document.getElementById("btn-attach-image")?.addEventListener("click", (e) => {
    e.stopPropagation();
    closeAllComposerPopovers();
    imgInputEl?.click();
  });
  imgInputEl?.addEventListener("change", async () => {
    const files = Array.from(imgInputEl.files || []);
    for (const f of files) {
      await addImageAttachmentFromFile(f);
    }
    imgInputEl.value = "";
  });

  // Ctrl+V paste image into composer (works across chat view unless inside modals/code editor/terminal)
  document.addEventListener("paste", async (e) => {
    if (document.body.classList.contains("spectate-readonly")) return;
    const tgt = e.target;
    if (!document.getElementById("view-chat")?.classList.contains("active") && !tgt?.closest?.("#view-side")) return;
    if (
      tgt &&
      tgt.closest &&
      tgt.closest("#rules-overlay, #settings-overlay, #quick-open-overlay, #view-models, #view-editor, #view-terminal")
    ) {
      return;
    }
    const cd = e.clipboardData;
    if (!cd) return;
    const imgFiles = [];
    if (cd.items) {
      for (const item of Array.from(cd.items)) {
        if (item.kind === "file" && /^image\//i.test(item.type || "")) {
          const f = item.getAsFile();
          if (f) imgFiles.push(f);
        }
      }
    }
    if (!imgFiles.length && cd.files) {
      for (const f of Array.from(cd.files)) {
        if (isImageAttachmentFile(f)) imgFiles.push(f);
      }
    }
    if (!imgFiles.length) return;
    e.preventDefault();
    e.stopPropagation();
    const side = tgt?.closest?.("#view-side");
    for (const f of imgFiles) {
      await addImageAttachmentFromFile(f, side ? sideChat.images : null);
    }
    document.getElementById(side ? "side-input" : "composer-input")?.focus();
  });

  // Prevent browser navigation on file drops anywhere in window, and attach images/workspace files in chat
  const viewChatEl = document.getElementById("view-chat");
  const compShellEl = document.querySelector(".composer-shell-frame");
  let _chatDragDepth = 0;
  const _hasFilesDrag = (e) => {
    const types = Array.from(e.dataTransfer?.types || []);
    return types.includes("Files") || (e.dataTransfer?.files?.length || 0) > 0;
  };
  const _setDragHighlight = (on) => {
    viewChatEl?.classList.toggle("drag-over-chat", on);
    compShellEl?.classList.toggle("drag-over", on);
  };
  window.addEventListener("dragover", (e) => {
    if (_hasFilesDrag(e)) {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = viewChatEl?.classList.contains("active") ? "copy" : "none";
    }
  });
  window.addEventListener("drop", (e) => {
    if (_hasFilesDrag(e)) {
      e.preventDefault();
    }
  });
  viewChatEl?.addEventListener("dragenter", (e) => {
    if (!_hasFilesDrag(e)) return;
    e.preventDefault();
    if (document.body.classList.contains("spectate-readonly")) return;
    _chatDragDepth += 1;
    _setDragHighlight(true);
  });
  viewChatEl?.addEventListener("dragover", (e) => {
    if (!_hasFilesDrag(e)) return;
    e.preventDefault();
    if (document.body.classList.contains("spectate-readonly")) return;
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    _setDragHighlight(true);
  });
  viewChatEl?.addEventListener("dragleave", () => {
    if (document.body.classList.contains("spectate-readonly")) return;
    if (_chatDragDepth > 0) _chatDragDepth -= 1;
    if (_chatDragDepth <= 0) {
      _chatDragDepth = 0;
      _setDragHighlight(false);
    }
  });
  viewChatEl?.addEventListener("drop", async (e) => {
    if (!_hasFilesDrag(e)) return;
    e.preventDefault();
    e.stopPropagation();
    _chatDragDepth = 0;
    _setDragHighlight(false);
    if (document.body.classList.contains("spectate-readonly")) return;
    const files = Array.from(e.dataTransfer?.files || []);
    if (!files.length) return;
    const pinnedNames = [];
    const unknownNames = [];
    for (const f of files) {
      if (isImageAttachmentFile(f)) {
        await addImageAttachmentFromFile(f);
      } else {
        const fname = String(f.name || "").trim();
        const lower = fname.toLowerCase();
        const matched = (state.filePaths || []).find(
          (p) => p.toLowerCase() === lower || p.toLowerCase().endsWith(`/${lower}`)
        );
        if (matched) {
          togglePinnedFile(matched, true);
          pinnedNames.push(matched);
        } else if (fname) {
          unknownNames.push(fname);
        }
      }
    }
    if (pinnedNames.length) toast(`Pinned file(s): ${pinnedNames.join(", ")}`);
    if (unknownNames.length) toast(`Not a workspace file or image: ${unknownNames.join(", ")} (use @ to attach files)`);
    document.getElementById("composer-input")?.focus();
  });

  document.getElementById("btn-close-lightbox")?.addEventListener("click", closeImageLightbox);
  document.getElementById("img-lightbox-overlay")?.addEventListener("click", (e) => {
    if (e.target.id === "img-lightbox-overlay") closeImageLightbox();
  });

  document.getElementById("btn-send-prompt")?.addEventListener("click", () => {
    if (state.isGenerating) stopActiveGeneration();
    else sendPrompt();
  });

  const compInp = document.getElementById("composer-input");
  compInp?.addEventListener("input", () => {
    autoResizeComposer();
    updateAutocomplete();
  });
  compInp?.addEventListener("keydown", (e) => {
    const acOpen = state.acItems.length > 0 && !document.getElementById("composer-autocomplete")?.classList.contains("hidden");
    if (acOpen) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        state.acIndex = (state.acIndex + 1) % state.acItems.length;
        updateAutocompleteSelection();
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        state.acIndex = (state.acIndex - 1 + state.acItems.length) % state.acItems.length;
        updateAutocompleteSelection();
        return;
      }
      if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) {
        e.preventDefault();
        applyAutocompleteItem(state.acItems[state.acIndex]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        document.getElementById("composer-autocomplete")?.classList.add("hidden");
        return;
      }
    }
    if (e.key === "Tab" && e.shiftKey) {
      e.preventDefault();
      cycleAgentMode();
      return;
    }
    if (e.key === "t" && e.ctrlKey) {
      e.preventDefault();
      cycleThinkingLevel();
      return;
    }
    if ((e.key === "ArrowUp" || e.key === "ArrowDown") && !e.shiftKey && !e.ctrlKey && !e.altKey && walkPromptHistory(compInp, e.key === "ArrowUp" ? -1 : 1)) {
      e.preventDefault();
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendPrompt();
    }
  });

  bindModelsViewEvents();
  bindCliParityEvents();

  document.getElementById("tl-arrow-up")?.addEventListener("click", () => jumpTimelineStep(-1));
  document.getElementById("tl-arrow-down")?.addEventListener("click", () => jumpTimelineStep(1));

  document.getElementById("btn-ctx-quick-files")?.addEventListener("click", () => toggleSecondaryPanel("files"));
  document.getElementById("btn-ctx-quick-cp")?.addEventListener("click", () => toggleSecondaryPanel("checkpoints"));
  document.getElementById("btn-ctx-tasks")?.addEventListener("click", () => toggleDockPanel("tasks"));

  document.querySelectorAll(".btn-subapp-maximize").forEach((btn) => {
    btn.addEventListener("click", () => {
      const stage = document.getElementById("main-stage");
      if (!stage) return;
      const isMax = !stage.classList.contains("subapp-maximized");
      stage.classList.toggle("subapp-maximized", isMax);
      stage.classList.toggle("editor-maximized", isMax);
      document.querySelectorAll(".btn-subapp-maximize span").forEach((sp) => {
        sp.textContent = isMax ? "Split View" : "Full Window";
      });
      if (state.secondaryView === "map") mindMap.resizeCanvas();
    });
  });

  document.querySelectorAll(".btn-subapp-close").forEach((btn) => {
    btn.addEventListener("click", () => closeSecondaryPanel());
  });

  // Dedicated Sub-App Actions: Review, Terminal, Checkpoints, Tasks, MCP, CLI Sync, Add Provider
  document.getElementById("btn-review-refresh")?.addEventListener("click", () => {
    loadReviewSubApp(state.reviewSelectedPath || "");
  });
  document.getElementById("btn-review-stage")?.addEventListener("click", () => reviewFileAction("stage", ""));
  const doReviewCommit = async () => {
    const inp = document.getElementById("review-commit-msg");
    const msg = (inp?.value || "").trim();
    if (!msg) return toast("Enter a commit message first");
    try {
      const resp = await fetch("/api/git/commit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: msg, stage_all: true }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) return toast(data.detail || "Commit failed");
      if (inp) inp.value = "";
      toast(`Committed: ${msg.slice(0, 48)}`);
      state.reviewSelectedPath = "";
      await loadReviewSubApp("");
      await refreshBootstrap();
    } catch (err) {
      toast(`Commit failed: ${err.message}`);
    }
  };
  document.getElementById("btn-review-commit")?.addEventListener("click", doReviewCommit);
  document.getElementById("review-commit-msg")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      doReviewCommit();
    }
  });


  document.querySelectorAll(".term-quick-cmd").forEach((btn) => {
    btn.addEventListener("click", () => runSubappTerminalCommand(btn.dataset.cmd || ""));
  });
  document.getElementById("btn-subapp-terminal-run")?.addEventListener("click", async () => {
    const inp = document.getElementById("subapp-terminal-input");
    const cmd = inp?.value.trim();
    if (!cmd) return;
    inp.value = "";
    await runSubappTerminalCommand(cmd);
  });
  document.getElementById("subapp-terminal-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      document.getElementById("btn-subapp-terminal-run")?.click();
    }
  });
  document.getElementById("btn-subapp-terminal-clear")?.addEventListener("click", () => {
    ptyTerm.clear();
  });
  document.getElementById("btn-pty-ctrlc")?.addEventListener("click", () => {
    ptyTerm.ctrlC();
  });
  document.getElementById("btn-pty-restart")?.addEventListener("click", () => {
    ptyTerm.restart();
  });

  // Draggable split divider between Chat and active Sub-App (Terminal / Files / Browser / Review / Mind Map)
  (() => {
    const resizer = document.getElementById("split-resizer");
    const stage = document.getElementById("main-stage");
    if (!resizer || !stage) return;

    const applyPct = (pct, persist = false) => {
      const clamped = Math.max(22, Math.min(76, pct));
      stage.style.setProperty("--split-chat-pct", `${clamped.toFixed(2)}%`);
      if (persist) {
        try { localStorage.setItem("cmdai_split_chat_pct", clamped.toFixed(2)); } catch (_) {}
      }
      if (state.secondaryView === "terminal") ptyTerm.fitAndResize();
      else if (state.secondaryView === "map") mindMap?.resizeCanvas?.();
    };

    try {
      const saved = parseFloat(localStorage.getItem("cmdai_split_chat_pct") || "");
      if (Number.isFinite(saved) && saved >= 22 && saved <= 76) {
        stage.style.setProperty("--split-chat-pct", `${saved.toFixed(2)}%`);
      }
    } catch (_) {}

    let dragging = false;
    let lastPct = 42;

    resizer.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 && e.pointerType === "mouse") return;
      e.preventDefault();
      dragging = true;
      resizer.classList.add("dragging");
      document.body.classList.add("is-resizing-split");
      try { resizer.setPointerCapture(e.pointerId); } catch (_) {}
    });

    resizer.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const rect = stage.getBoundingClientRect();
      if (rect.width <= 0) return;
      lastPct = ((e.clientX - rect.left) / rect.width) * 100;
      applyPct(lastPct, false);
    });

    const endDrag = (e) => {
      if (!dragging) return;
      dragging = false;
      resizer.classList.remove("dragging");
      document.body.classList.remove("is-resizing-split");
      try { resizer.releasePointerCapture(e.pointerId); } catch (_) {}
      applyPct(lastPct, true);
    };

    resizer.addEventListener("pointerup", endDrag);
    resizer.addEventListener("pointercancel", endDrag);
    resizer.addEventListener("dblclick", () => applyPct(42, true));
  })();

  document.getElementById("btn-cp-create")?.addEventListener("click", async () => {
    const inp = document.getElementById("cp-prompt-input");
    const promptVal = (inp?.value || "").trim() || "Manual Desktop Snapshot";
    const resp = await fetch("/api/checkpoints/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: promptVal }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      return toast(err.detail || "Failed to create checkpoint");
    }
    if (inp) inp.value = "";
    await loadCheckpointsOverlay();
    await refreshBootstrap();
    toast("Checkpoint created");
  });

  document.getElementById("btn-task-run")?.addEventListener("click", async () => {
    const inp = document.getElementById("task-cmd-input");
    const cmd = (inp?.value || "").trim();
    if (!cmd) return toast("Enter a command to run as a workspace task");
    inp.value = "";
    const resp = await fetch("/api/terminal/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ command: cmd }),
    });
    const data = await resp.json().catch(() => ({}));
    if (state.bootstrap) {
      state.bootstrap.subagents = [
        {
          id: `task_${Date.now()}`,
          name: cmd,
          status: data.returncode === 0 ? "done" : `exit ${data.returncode ?? 1}`,
          summary: String(data.output || data.stdout || data.stderr || "Completed").slice(0, 260),
        },
        ...(state.bootstrap.subagents || []),
      ];
    }
    renderOrbitPanels();
    toast(`Task finished (exit ${data.returncode ?? 0})`);
  });

  document.getElementById("btn-mcp-add")?.addEventListener("click", () =>
    submitAddMcpServer(
      document.getElementById("mcp-name-input"),
      document.getElementById("mcp-cmd-input"),
      document.getElementById("mcp-args-input")
    )
  );
  document.getElementById("btn-set-mcp-add")?.addEventListener("click", () =>
    submitAddMcpServer(
      document.getElementById("set-mcp-name"),
      document.getElementById("set-mcp-cmd"),
      document.getElementById("set-mcp-args")
    )
  );

  document.getElementById("btn-sync-scan")?.addEventListener("click", () => loadCliSyncOverlay());
  document.getElementById("btn-sync-transfer-all")?.addEventListener("click", async () => {
    const cliRoot = (document.getElementById("sync-cli-path-input")?.value || "").trim();
    const resp = await fetch("/api/sync/cli_transfer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cli_root: cliRoot }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      return toast(err.detail || "CLI transfer failed");
    }
    const data = await resp.json();
    await loadCliSyncOverlay();
    await refreshBootstrap();
    toast(`Transferred ${(data.copied || []).length} file(s) from CLI`);
  });

  document.getElementById("btn-save-custom-provider")?.addEventListener("click", async () => {
    const nameEl = document.getElementById("custom-prov-name");
    const idEl = document.getElementById("custom-prov-id");
    const urlEl = document.getElementById("custom-prov-url");
    const keyEl = document.getElementById("custom-prov-key");
    const modelsEl = document.getElementById("custom-prov-models");
    const name = (nameEl?.value || "").trim();
    const base_url = (urlEl?.value || "").trim();
    if (!name || !base_url) return toast("Provider name and Base URL are required");
    const resp = await fetch("/api/providers/custom", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        provider_id: (idEl?.value || "").trim(),
        base_url,
        api_key: (keyEl?.value || "").trim(),
        models: (modelsEl?.value || "").trim(),
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      return toast(err.detail || "Failed to add custom provider");
    }
    const data = await resp.json();
    if (nameEl) nameEl.value = "";
    if (idEl) idEl.value = "";
    if (urlEl) urlEl.value = "";
    if (keyEl) keyEl.value = "";
    if (modelsEl) modelsEl.value = "";
    await refreshBootstrap();
    if (data.provider_id) {
      state.modalProvider = data.provider_id;
      state.modelsNav = "provider";
    }
    renderModelsView();
    toast(`Added provider: ${name}`);
  });
  document.getElementById("models-prov-search")?.addEventListener("input", renderModelsView);
  document.getElementById("models-input-search")?.addEventListener("input", renderModelsView);
  document.getElementById("models-list-search")?.addEventListener("input", renderModelsView);

  document.getElementById("btn-models-save-provider")?.addEventListener("click", async () => {
    const resp = await fetch("/api/settings/general", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider: state.modalProvider,
        api_key: document.getElementById("models-api-key-input")?.value || "",
        base_url: document.getElementById("models-base-url-input")?.value || "",
      }),
    });
    if (resp.ok) {
      const data = await resp.json();
      if (state.bootstrap && data.models_state) state.bootstrap.models_state = data.models_state;
      renderModelsView();
      toast(`Saved credentials for ${state.modalProvider}`);
    }
  });

  const submitAddCustomModel = async () => {
    const inp = document.getElementById("provider-custom-model-input");
    const modelId = (inp?.value || "").trim();
    if (!modelId) return toast("Enter a model ID first");
    const provId = state.modalProvider || state.activeProvider || "openrouter";
    const resp = await fetch(`/api/providers/${encodeURIComponent(provId)}/models/add`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: modelId }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      return toast(err.detail || "Failed to add custom model");
    }
    const data = await resp.json();
    if (state.bootstrap && data.models_state) state.bootstrap.models_state = data.models_state;
    if (inp) inp.value = "";
    renderModelsView();
    toast(`Added ${modelId} to ${provId}`);
  };
  document.getElementById("btn-add-custom-model")?.addEventListener("click", submitAddCustomModel);
  document.getElementById("provider-custom-model-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submitAddCustomModel();
    }
  });

  // Settings Split Modal Events
  document.getElementById("btn-sidebar-settings")?.addEventListener("click", () => openSettingsAtTab("appearance"));
  ["btn-close-settings", "btn-settings-cancel"].forEach((id) => {
    document.getElementById(id)?.addEventListener("click", () => {
      document.getElementById("settings-overlay")?.classList.add("hidden");
    });
  });
  document.querySelectorAll(".settings-tab").forEach((tab) => {
    tab.addEventListener("click", () => openSettingsAtTab(tab.dataset.stab));
  });
  document.querySelectorAll("#rules-snippets-bar .rules-chip").forEach((chip) => {
    chip.addEventListener("click", () => insertRulesSnippet(chip.dataset.snippet));
  });
  document.getElementById("btn-rules-save")?.addEventListener("click", saveRulesStudio);
  document.getElementById("rules-editor-textarea")?.addEventListener("input", () => {
    rulesStudioState.dirty = true;
    updateRulesTokenBadge();
  });
  document.getElementById("rules-editor-textarea")?.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      e.stopPropagation();
      saveRulesStudio();
    }
  });
  document.querySelectorAll(".ag-theme-card").forEach((card) => {
    card.addEventListener("click", async () => {
      const choice = card.dataset.themeChoice || "light";
      applyTheme(choice);
      await fetch("/api/settings/general", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ theme: choice }),
      }).catch(() => {});
      toast(`Theme: ${choice === "dark" ? "Matte Dark Slate" : "Clear Light"}`);
    });
  });

  document.getElementById("btn-open-releases")?.addEventListener("click", () => {
    document.getElementById("settings-overlay")?.classList.add("hidden");
    openReleasesModal();
  });
  document.getElementById("btn-open-updater")?.addEventListener("click", () => {
    document.getElementById("settings-overlay")?.classList.add("hidden");
    openUpdateModal();
  });

  // Every setting is saved as soon as it changes, like in the terminal.
  const saveSetting = async (patch) => {
    const status = document.getElementById("settings-save-status");
    try {
      const resp = await fetch("/api/settings/general", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (state.bootstrap) state.bootstrap.general_settings = data.general_settings;
      if (patch.mode) {
        state.mode = normalizeMode(patch.mode);
        updateModeUI();
      }
      applyGeneralSettingsToModal(data.general_settings || {});
      status.textContent = "Saved";
    } catch (err) {
      status.textContent = "";
      toast(`Could not save the setting: ${err.message}`);
      applyGeneralSettingsToModal(state.bootstrap?.general_settings || {});
    }
  };
  Object.entries({
    "set-teams": "enable_teams",
    "set-worktree": "enable_worktree",
    "set-compact-at": "auto_compact_threshold",
    "set-trim-history": "trim_history",
    "set-browser-enabled": "browser_enabled",
    "set-auto-update": "auto_update",
    "set-enable-anim": "enable_thinking_animation",
    "set-editor-fontsize": "font_size",
    "set-editor-tabsize": "tab_size",
    "set-terminal-shell": "shell",
  }).forEach(([id, field]) => {
    document.getElementById(id).addEventListener("change", (e) => {
      const el = e.target;
      const text = el.value.trim();
      if (el.type !== "checkbox" && !text) return applyGeneralSettingsToModal(state.bootstrap?.general_settings || {});
      saveSetting({ [field]: el.type === "checkbox" ? el.checked : field === "shell" ? text : Number(text) });
    });
  });
  document.querySelectorAll("#settings-overlay .seg-switch .seg-btn").forEach((btn) => btn.addEventListener("click", () => {
    const value = (id) => document.getElementById(id).value;
    saveSetting({
      mode: value("set-agent-mode"),
      perm_read: value("set-perm-read"),
      perm_write: value("set-perm-write"),
      perm_edit: value("set-perm-edit"),
      perm_command: value("set-perm-command"),
    });
  }));

  document.getElementById("qo-search-input")?.addEventListener("input", (e) => renderQuickOpen(e.target.value));
  document.getElementById("qo-search-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Escape") document.getElementById("quick-open-overlay")?.classList.add("hidden");
  });

  // Menus above the inputs close as soon as you press, type or go anywhere else.
  document.addEventListener("pointerdown", (e) => {
    const away = (el) => el && !el.classList.contains("hidden") && !el.contains(e.target);
    if (Array.from(document.querySelectorAll(".ctrl-anchor-wrap > .upward-popover, .ctx-anchor-wrap > .upward-popover")).some((p) => away(p) && !p.parentElement.contains(e.target))) closeAllComposerPopovers();
    const ac = document.getElementById("composer-autocomplete");
    if (away(ac) && e.target.id !== "composer-input") ac.classList.add("hidden");
  }, true);
  ["composer-input", "side-input"].forEach((id) => document.getElementById(id).addEventListener("input", closeAllComposerPopovers));
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".overview-anchor")) {
      closeOverview();
    }
    if (!e.target.closest("#composer-dock")) {
      closeAllComposerPopovers();
      document.getElementById("composer-autocomplete")?.classList.add("hidden");
    }
  });

  document.getElementById("btn-close-rules")?.addEventListener("click", closeRulesModal);
  [
    "settings-overlay",
    "quick-open-overlay",
    "rules-overlay",
    "system-prompt-overlay",
    "memory-overlay",
    "new-project-overlay",
    "plan-overlay",
    "custom-commands-overlay",
    "plugins-overlay",
    "releases-overlay",
    "update-modal",
    "share-tunnel-overlay",
  ].forEach((id) => {
    document.getElementById(id)?.addEventListener("click", (e) => {
      if (e.target.id === id) e.target.classList.add("hidden");
    });
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const lbOv = document.getElementById("img-lightbox-overlay");
    if (lbOv && !lbOv.classList.contains("hidden")) {
      closeImageLightbox();
      return;
    }
    const rulesOv = document.getElementById("rules-overlay");
    if (rulesOv && !rulesOv.classList.contains("hidden")) {
      closeRulesModal();
      return;
    }
    for (const pid of [
      "system-prompt-overlay",
      "memory-overlay",
      "new-project-overlay",
      "plan-overlay",
      "custom-commands-overlay",
      "plugins-overlay",
      "releases-overlay",
      "update-modal",
      "share-tunnel-overlay",
    ]) {
      const pEl = document.getElementById(pid);
      if (pEl && !pEl.classList.contains("hidden")) {
        pEl.classList.add("hidden");
        return;
      }
    }
    const settingsOv = document.getElementById("settings-overlay");
    if (settingsOv && !settingsOv.classList.contains("hidden")) {
      settingsOv.classList.add("hidden");
      return;
    }
    const qoOv = document.getElementById("quick-open-overlay");
    if (qoOv && !qoOv.classList.contains("hidden")) {
      qoOv.classList.add("hidden");
      return;
    }
    if (!document.getElementById("overview-popover")?.classList.contains("hidden")) {
      closeOverview();
      return;
    }
    if (document.querySelector(".upward-popover:not(.hidden)")) {
      closeAllComposerPopovers();
      document.getElementById("composer-autocomplete")?.classList.add("hidden");
      return;
    }
    const asking = !document.getElementById("composer-approval-bar").classList.contains("hidden");
    if (state.isGenerating && state.activeAbortController && !asking && !e.defaultPrevented) stopActiveGeneration();
  });
}

function renderQuickOpen(query) {
  const list = document.getElementById("qo-results-list");
  if (!list) return;
  const q = (query || "").trim().toLowerCase();
  list.innerHTML = "";
  state.filePaths
    .filter((p) => !q || p.toLowerCase().includes(q))
    .slice(0, 24)
    .forEach((p) => {
      const btn = document.createElement("button");
      const base = p.split("/").pop();
      btn.className = "ac-row";
      btn.innerHTML = `<span class="ac-file-left">${getFileIconHtml(base)}<span>${escapeHtml(p)}</span></span><span class="ac-desc">Open</span>`;
      btn.addEventListener("click", async () => {
        document.getElementById("quick-open-overlay")?.classList.add("hidden");
        await openSecondaryPanel("files");
        await editor.openFile(p);
      });
      list.appendChild(btn);
    });
}

let _spectateLastSig = "";
let _spectateEventSource = null;
let _spectatePollTimer = null;
let _spectateInFlight = false;

function _markSpectateEnded() {
  const bar = document.getElementById("spectate-composer-bar");
  const txt = document.getElementById("spectate-composer-text");
  const frame = document.querySelector(".composer-shell-frame");
  bar?.classList.remove("is-active");
  frame?.classList.remove("spectate-active");
  if (txt) txt.textContent = "Live stream ended";
  if (_spectateEventSource) {
    try { _spectateEventSource.close(); } catch {}
    _spectateEventSource = null;
  }
  if (_spectatePollTimer) {
    clearInterval(_spectatePollTimer);
    _spectatePollTimer = null;
  }
}

function _formatSpectateStatus(isGen, phase, detail) {
  if (!isGen) return "Live Spectate · Read-Only — waiting for next prompt";
  if (phase === "thinking") return "Agent is thinking...";
  if (phase === "tool") return detail ? `Running ${detail}...` : "Agent is running a tool...";
  if (phase === "writing") return "Agent is writing live...";
  return "Agent is preparing response...";
}

function renderSpectatePayload(data) {
  if (!data || typeof data !== "object") return;
  const isGen = Boolean(data.is_generating);
  const livePhase = String(data.live_phase || (isGen ? "loading" : "idle"));
  const liveDetail = String(data.live_detail || "");
  const modelId = String(data.model_id || state.activeModel || "cmdai-code");
  const mode = String(data.mode || state.mode || "auto");

  const wdEl = document.getElementById("ctx-workdir-label");
  if (wdEl && data.workdir) {
    const shortWd = String(data.workdir).split(/[\\/]/).filter(Boolean).pop() || String(data.workdir);
    wdEl.textContent = shortWd;
  }

  const compBar = document.getElementById("spectate-composer-bar");
  const compTxt = document.getElementById("spectate-composer-text");
  const compModel = document.getElementById("spectate-composer-model");
  const compMode = document.getElementById("spectate-composer-mode");
  const shellFrame = document.querySelector(".composer-shell-frame");
  compBar?.classList.toggle("is-active", isGen);
  shellFrame?.classList.toggle("spectate-active", isGen);
  if (compTxt) compTxt.textContent = _formatSpectateStatus(isGen, livePhase, liveDetail);
  if (compModel) {
    compModel.textContent = modelId;
    compModel.classList.toggle("hidden", !String(data.model_id || "").trim());
  }
  if (compMode) compMode.textContent = mode;

  const sig = JSON.stringify({
    t: data.transcript || [],
    m: data.messages || [],
    s: data.streaming_text || "",
    g: isGen,
    p: livePhase,
    d: liveDetail,
  });
  if (sig === _spectateLastSig) return;
  _spectateLastSig = sig;

  const sc = document.getElementById("chat-scroll");
  const nearBottom = !sc || (sc.scrollHeight - sc.scrollTop - sc.clientHeight < 240) || sc.scrollTop === 0;

  const msgsHost = document.getElementById("chat-messages");
  if (!msgsHost) return;
  msgsHost.innerHTML = "";
  const tlDots = document.getElementById("timeline-dots");
  if (tlDots) tlDots.innerHTML = "";
  document.getElementById("timeline-rail")?.classList.remove("has-items");
  hideTimelineTooltip();

  const transcript = Array.isArray(data.transcript) ? data.transcript : [];
  const messages = Array.isArray(data.messages) ? data.messages : [];
  const streamingText = String(data.streaming_text || "");

  let curCard = null;
  let lastAssistantRendered = "";
  let lastAssistantStreaming = false;
  const ensureCard = () => {
    if (!curCard) {
      curCard = createAssistantTurnCard(modelId, mode, false);
    }
    return curCard;
  };

  if (transcript.length > 0) {
    for (const ev of transcript) {
      if (!ev || typeof ev !== "object") continue;
      if (ev.kind === "user") {
        curCard = null;
        lastAssistantRendered = "";
        lastAssistantStreaming = false;
        const txt = cleanMessageContent(String(ev.prompt || ev.content || ev.text || ""));
        const imgs = Array.isArray(ev.images) ? ev.images : [];
        const tStr = formatShortTimestamp(ev.time || ev.timestamp || "");
        if (txt || imgs.length) appendUserBubble(txt, tStr, imgs);
      } else if (ev.kind === "loading") {
        const c = ensureCard();
        c.setActivity(String(ev.text || "Thinking"));
      } else if (ev.kind === "thinking") {
        const th = String(ev.text || ev.content || "");
        if (th.trim()) ensureCard().appendThinking(th);
      } else if (ev.kind === "tool" || ev.kind === "tool_result") {
        const c = ensureCard();
        const tId = `spec_${Math.random().toString(36).slice(2, 7)}`;
        const tName = ev.tool || ev.name || "tool";
        const tArgs = ev.target || ev.args || "";
        const isRunning = Boolean(ev.running);
        c.startTool({ id: tId, name: tName, args: tArgs, historical: !isRunning });
        if (!isRunning) {
          const resObj = ev.result || {};
          const ok = ev.ok !== false && ev.success !== false && resObj.success !== false;
          const rawOut = String(resObj.content || resObj.output || resObj.error || ev.preview || ev.content || "").trim();
          const firstLine = rawOut ? rawOut.split("\n")[0].slice(0, 140) : "";
          c.finishTool({
            id: tId,
            name: tName,
            args: tArgs,
            historical: true,
            ok,
            summary: ev.summary || firstLine || (ok ? "Completed" : "Failed"),
            preview: rawOut,
          result: resObj,
          });
        }
      } else if (ev.kind === "assistant") {
        const txt = cleanMessageContent(String(ev.text || ev.content || ""));
        if (txt) {
          lastAssistantRendered = txt;
          lastAssistantStreaming = Boolean(ev.streaming);
          ensureCard().setDone(txt);
        }
      }
    }
    const cleanStream = cleanMessageContent(streamingText);
    if (cleanStream && cleanStream !== lastAssistantRendered) {
      lastAssistantStreaming = isGen;
      ensureCard().setDone(cleanStream);
    }
  } else {
    for (const m of messages) {
      if (!m || typeof m !== "object") continue;
      const rawContent = String(m.content || "");
      if (m.role === "user") {
        curCard = null;
        if (/^\s*<tool_result\b/i.test(rawContent)) continue;
        const cleanedUser = cleanMessageContent(rawContent);
        const imgs = Array.isArray(m.images) ? m.images : [];
        if (cleanedUser || imgs.length) appendUserBubble(cleanedUser, "", imgs);
      } else if (m.role === "assistant") {
        curCard = null;
        const cleanedAssistant = cleanMessageContent(rawContent);
        if (!cleanedAssistant) continue;
        const card = createAssistantTurnCard(m.model || modelId, mode, false);
        card.setDone(cleanedAssistant);
      }
    }
    if (isGen || streamingText.trim()) {
      const card = ensureCard();
      const cleanStream = cleanMessageContent(streamingText);
      if (cleanStream) {
        lastAssistantStreaming = isGen;
        card.setDone(cleanStream);
      }
    }
  }

  if (isGen && curCard?.el) {
    curCard.el.classList.add("is-live-streaming");
    if (livePhase === "writing" || lastAssistantStreaming) {
      const mdSegs = curCard.el.querySelectorAll(".turn-flow .turn-md-seg");
      const lastMd = mdSegs.length ? mdSegs[mdSegs.length - 1] : null;
      if (lastMd) lastMd.classList.add("streaming-cursor");
    }
  }

  const hasAny = transcript.length > 0 || messages.length > 0 || Boolean(streamingText.trim()) || isGen;
  document.getElementById("hero-welcome")?.classList.toggle("hidden-hero", hasAny);
  syncChatBottomPadding();

  if (sc && nearBottom) {
    sc.scrollTop = sc.scrollHeight;
  }
}

async function initSpectateMode() {
  document.body.classList.add("spectate-readonly");
  document.getElementById("spectate-banner")?.classList.remove("hidden");
  document.getElementById("spectate-composer-bar")?.classList.remove("hidden");
  document.getElementById("btn-expand-sidebar")?.classList.remove("hidden");

  const themeBtn = document.getElementById("btn-spectate-theme");
  const syncThemeBtnLabel = () => {
    if (themeBtn) themeBtn.textContent = state.theme === "dark" ? "Light Theme" : "Dark Theme";
  };
  syncThemeBtnLabel();
  themeBtn?.addEventListener("click", () => {
    const next = state.theme === "dark" ? "light" : "dark";
    applyTheme(next);
    syncThemeBtnLabel();
  });

  const fetchLiveOnce = async () => {
    if (_spectateInFlight) return;
    _spectateInFlight = true;
    try {
      const resp = await fetch("/api/live/state", { cache: "no-store" });
      if (resp.status === 401 || resp.status === 403) {
        _markSpectateEnded();
        return;
      }
      if (resp.ok) {
        renderSpectatePayload(await resp.json());
      }
    } catch {
      // keep retry active
    } finally {
      _spectateInFlight = false;
    }
  };

  await fetchLiveOnce();

  if (typeof EventSource !== "undefined") {
    try {
      _spectateEventSource = new EventSource("/api/live/events");
      _spectateEventSource.onmessage = (ev) => {
        try {
          renderSpectatePayload(JSON.parse(ev.data));
        } catch {
          // ignore malformed chunk
        }
      };
      _spectateEventSource.onerror = () => {
        fetchLiveOnce();
      };
    } catch {
      // fallback polling handles updates
    }
  }

  _spectatePollTimer = setInterval(fetchLiveOnce, 350);
}

async function boot() {
  document.querySelectorAll("[data-logo]").forEach((el) => (el.innerHTML = LOGO_MARK));
  updateHeroTitle();
  loadCustomCommands();

  applyTheme(state.theme);
  renderTopbarTabs();
  bindEvents();
  mobileUI.init();

  const webMode = window.location.pathname.startsWith("/l/")
    ? { spectate: true, readonly: true }
    : await fetch("/api/web/mode").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (webMode && webMode.spectate) {
    await initSpectateMode();
    setTimeout(() => {
      document.getElementById("startup-splash")?.classList.add("fade-out");
    }, 350);
    return;
  }

  try {
    await refreshBootstrap();
    await refreshTree();
    refreshVoiceStatus();
  } catch (err) {
    toast("Bridge warning: " + err.message);
  }
  loadAutomationsPage().then((show) => show?.("news")).catch(() => {});

  const params = new URLSearchParams(window.location.search);
  const holdSplash = params.get("splash") === "hold";
  setTimeout(() => {
    if (!holdSplash) {
      document.getElementById("startup-splash")?.classList.add("fade-out");
    }
    // Long enough for the logo to finish drawing, no longer.
  }, Math.max(0, 1150 - performance.now()));
}

boot();


// ============================================================================
// CMDAI CODE CLI PARITY EXTENSIONS (Voice Dictation, HF GGUF Hub, CLI Settings)
// ============================================================================
// CMDAI CODE CLI <-> WEB PARITY HELPERS & MODAL CONTROLLERS
// ============================================================================
const PARITY_OVERLAY_IDS = [
  "system-prompt-overlay",
  "memory-overlay",
  "plan-overlay",
  "custom-commands-overlay",
  "plugins-overlay",
  "releases-overlay",
  "update-modal",
  "share-tunnel-overlay",
];

function closeAllParityModals() {
  PARITY_OVERLAY_IDS.forEach((id) => {
    document.getElementById(id)?.classList.add("hidden");
  });
}

async function loadToolsCatalog() {
  const host = document.getElementById("set-tools-catalog-list");
  if (!host) return;
  host.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc">Loading registered tools...</span></div>`;
  try {
    const r = await fetch("/api/tools/catalog");
    const d = await r.json();
    const tools = Array.isArray(d.tools) ? d.tools : [];
    if (!tools.length) {
      host.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc">No tools registered.</span></div>`;
      return;
    }
    host.innerHTML = tools.map((t) => `
      <div class="parity-list-row">
        <div style="min-width:0;">
          <div class="ag-row-title" style="font-family:var(--font-mono);font-size:12px;">${escapeHtml(t.name)}</div>
          <div class="ag-row-desc">${escapeHtml(String(t.description || "").slice(0, 140))}</div>
        </div>
        <span class="cap-tag">${escapeHtml(String(t.policy || "ask").toUpperCase())}</span>
      </div>
    `).join("");
  } catch (err) {
    host.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc" style="color:var(--accent-red);">Failed to load tools: ${escapeHtml(err.message)}</span></div>`;
  }
}

async function refreshVoiceStatus() {
  try {
    const r = await fetch("/api/voice/status");
    if (!r.ok) return;
    const d = await r.json();
    const tag = document.getElementById("voice-status-tag");
    const detail = document.getElementById("voice-status-detail");
    const provSel = document.getElementById("voice-provider-select");
    const modelSel = document.getElementById("voice-model-select");
    const langSel = document.getElementById("voice-lang-select");
    state.voiceReady = Boolean(d.ready);
    state.voiceDetail = d.detail || "";
    if (tag) {
      tag.textContent = d.ready ? "Ready" : "Not ready";
      tag.classList.toggle("ready", Boolean(d.ready));
    }
    if (detail) detail.textContent = d.detail || (d.ready ? "Whisper model ready." : "Configure local or API voice dictation.");
    if (provSel && d.provider) provSel.value = d.provider;
    if (modelSel && d.model) modelSel.value = d.model;
    if (langSel && d.language) langSel.value = d.language;
  } catch (_) {}
}

let _hfDlPollTimer = null;
async function pollHfDownloadProgress() {
  const bar = document.getElementById("hf-download-status-bar");
  const titleEl = document.getElementById("hf-dl-title");
  const metaEl = document.getElementById("hf-dl-meta");
  const fillEl = document.getElementById("hf-progress-fill");
  try {
    const r = await fetch("/api/hf/download/status");
    const d = await r.json();
    if (!d.running && !d.repo_id) return;
    bar?.classList.remove("hidden");
    const pct = Math.max(0, Math.min(100, Number(d.pct || 0)));
    if (titleEl) titleEl.textContent = `${d.repo_id || ""} · ${d.filename || "model.gguf"}`;
    if (metaEl) metaEl.textContent = d.error ? `Error: ${d.error}` : (d.status || `${pct.toFixed(1)}%`);
    if (fillEl) fillEl.style.width = `${pct}%`;
    if (!d.running) {
      if (_hfDlPollTimer) { clearInterval(_hfDlPollTimer); _hfDlPollTimer = null; }
      if (d.status === "completed") {
        await refreshBootstrap().catch(() => {});
        toast(`Downloaded GGUF: ${d.filename || ""}`);
      } else if (d.error) {
        toast(`Download failed: ${d.error}`);
      }
    }
  } catch (_) {}
}

async function startHfDownload(repoId, filename) {
  const bar = document.getElementById("hf-download-status-bar");
  const titleEl = document.getElementById("hf-dl-title");
  const metaEl = document.getElementById("hf-dl-meta");
  const fillEl = document.getElementById("hf-progress-fill");
  bar?.classList.remove("hidden");
  if (titleEl) titleEl.textContent = `${repoId} · ${filename}`;
  if (metaEl) metaEl.textContent = "Starting...";
  if (fillEl) fillEl.style.width = "0%";
  const resp = await fetch("/api/hf/download", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ repo_id: repoId, filename }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!data.ok && data.error) return toast(data.error);
  if (_hfDlPollTimer) clearInterval(_hfDlPollTimer);
  _hfDlPollTimer = setInterval(pollHfDownloadProgress, 900);
  pollHfDownloadProgress();
}

async function runHfSearch() {
  const q = (document.getElementById("hf-search-input")?.value || "qwen coder").trim();
  const list = document.getElementById("hf-results-list");
  if (!list) return;
  list.innerHTML = `<div style="padding:14px;color:var(--text-muted)">Searching Hugging Face for "${escapeHtml(q)}"...</div>`;
  try {
    const r = await fetch(`/api/hf/search?q=${encodeURIComponent(q)}`);
    const d = await r.json();
    if (d.ok === false && d.error) {
      list.innerHTML = `<div style="padding:14px;color:var(--accent-red)">Hugging Face error: ${escapeHtml(d.error)}</div>`;
      return;
    }
    const items = d.items || [];
    if (!items.length) {
      list.innerHTML = `<div style="padding:14px;color:var(--text-muted)">No GGUF models found.</div>`;
      return;
    }
    list.innerHTML = items.map((it) => {
      const repo = String(it.repo_id || it.id || it.name || "");
      const dl = it.downloads ? `${Number(it.downloads).toLocaleString()} downloads` : "";
      const likes = it.likes ? `★ ${it.likes}` : "";
      return `<div class="ag-card-row" style="flex-direction:column;align-items:stretch;border:1px solid var(--border-hairline);border-radius:10px;padding:11px 13px;background:var(--bg-card);">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div>
            <div class="ag-row-title" style="font-family:var(--font-mono);font-size:12.5px;">${escapeHtml(repo)}</div>
            <div class="ag-row-desc">${escapeHtml([dl, likes, it.description].filter(Boolean).join(" · ") || "Hugging Face GGUF Repository")}</div>
          </div>
          <div style="display:flex;gap:6px;align-items:center;">
            <button type="button" class="ed-action-btn small primary btn-hf-files" data-hf-repo="${escapeHtml(repo)}">Files &amp; Download</button>
            <a class="ed-action-btn small" href="https://huggingface.co/${escapeHtml(repo)}" target="_blank" rel="noopener">Open HF ↗</a>
          </div>
        </div>
        <div class="hf-files-drawer hidden"></div>
      </div>`;
    }).join("");

    list.querySelectorAll(".btn-hf-files").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const repoId = btn.dataset.hfRepo || "";
        const card = btn.closest(".ag-card-row");
        const drawer = card?.querySelector(".hf-files-drawer");
        if (!drawer || !repoId) return;
        if (!drawer.classList.contains("hidden") && drawer.dataset.loaded === "1") {
          drawer.classList.add("hidden");
          return;
        }
        drawer.classList.remove("hidden");
        drawer.innerHTML = `<span class="ag-row-desc">Loading GGUF files in ${escapeHtml(repoId)}...</span>`;
        try {
          const fr = await fetch(`/api/hf/files?repo_id=${encodeURIComponent(repoId)}`);
          const fd = await fr.json();
          const files = (fd.files || []).filter((f) => !f.is_mmproj);
          drawer.dataset.loaded = "1";
          if (!files.length) {
            drawer.innerHTML = `<span class="ag-row-desc">No downloadable GGUF shards found.</span>`;
            return;
          }
          drawer.innerHTML = files.slice(0, 12).map((f) => `
            <div class="parity-list-row" style="padding:7px 10px;">
              <div style="min-width:0;">
                <div class="ag-row-title" style="font-family:var(--font-mono);font-size:11.5px;">${escapeHtml(f.filename)}</div>
                <div class="ag-row-desc">${escapeHtml(f.quant || "GGUF")} · ${escapeHtml(f.size_str || "")} · RAM: ${escapeHtml(f.ram_fit?.label || "Unknown")}</div>
              </div>
              <button type="button" class="ed-action-btn compact primary btn-hf-dl" data-hf-repo="${escapeHtml(repoId)}" data-hf-file="${escapeHtml(f.filename)}">Download</button>
            </div>
          `).join("");
          drawer.querySelectorAll(".btn-hf-dl").forEach((dlBtn) => {
            dlBtn.addEventListener("click", () => startHfDownload(dlBtn.dataset.hfRepo || "", dlBtn.dataset.hfFile || ""));
          });
        } catch (err) {
          drawer.innerHTML = `<span class="ag-row-desc" style="color:var(--accent-red);">Failed to list files: ${escapeHtml(err.message)}</span>`;
        }
      });
    });
  } catch (err) {
    list.innerHTML = `<div style="padding:14px;color:var(--accent-red)">Search error: ${escapeHtml(err.message)}</div>`;
  }
}

async function openSystemPromptModal() {
  document.getElementById("system-prompt-overlay")?.classList.remove("hidden");
  const listEl = document.getElementById("system-prompts-list");
  if (!listEl) return;
  listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc">Loading system prompts...</span></div>`;
  try {
    const r = await fetch("/api/prompts");
    const d = await r.json();
    const prompts = Array.isArray(d.prompts) ? d.prompts : [];
    const active = String(d.active || "Code Agent (Standard)");
    listEl.innerHTML = prompts.map((p) => {
      const isAct = p.name === active;
      const isStd = p.name === "Code Agent (Standard)";
      return `<div class="parity-list-row${isAct ? " active" : ""}">
        <div style="min-width:0;flex:1;">
          <div class="ag-row-title">${escapeHtml(p.name)} ${isAct ? '<span class="cap-tag">ACTIVE</span>' : ""}</div>
          <div class="ag-row-desc">${escapeHtml(String(p.text || "").slice(0, 150))}</div>
        </div>
        <div style="display:flex;gap:6px;align-items:center;">
          <button type="button" class="ed-action-btn compact ${isAct ? "" : "primary"} btn-sp-select" data-sp-name="${escapeHtml(p.name)}">${isAct ? "Active" : "Use"}</button>
          ${isStd ? "" : `<button type="button" class="ed-action-btn compact danger-soft btn-sp-del" data-sp-del="${escapeHtml(p.name)}">Delete</button>`}
        </div>
      </div>`;
    }).join("");
    listEl.querySelectorAll(".btn-sp-select").forEach((b) => {
      b.addEventListener("click", async () => {
        const name = b.dataset.spName || "";
        await fetch("/api/prompts/select", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
        toast(`Active prompt: ${name}`);
        openSystemPromptModal();
      });
    });
    listEl.querySelectorAll(".btn-sp-del").forEach((b) => {
      b.addEventListener("click", async () => {
        const name = b.dataset.spDel || "";
        await fetch(`/api/prompts?name=${encodeURIComponent(name)}`, { method: "DELETE" });
        toast(`Deleted prompt: ${name}`);
        openSystemPromptModal();
      });
    });
  } catch (err) {
    listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc" style="color:var(--accent-red);">${escapeHtml(err.message)}</span></div>`;
  }
}

async function openMemoryModal() {
  document.getElementById("memory-overlay")?.classList.remove("hidden");
  const pathLbl = document.getElementById("memory-path-label");
  const listEl = document.getElementById("memory-entries-list");
  if (!listEl) return;
  try {
    const r = await fetch("/api/memory");
    const d = await r.json();
    const entries = d.entries || d.project_entries || [];
    if (pathLbl) pathLbl.textContent = d.path || d.project_path || ".cmdaicode/memory.md";
    if (!entries.length) {
      listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc">No facts stored in project memory yet.</span></div>`;
      return;
    }
    listEl.innerHTML = entries.map((entry, idx) => `
      <div class="parity-list-row">
        <div style="min-width:0;flex:1;font-size:12.5px;color:var(--text-primary);">${escapeHtml(entry)}</div>
        <button type="button" class="ed-action-btn compact danger-soft btn-mem-rm" data-mem-idx="${idx + 1}">Remove</button>
      </div>
    `).join("");
    listEl.querySelectorAll(".btn-mem-rm").forEach((b) => {
      b.addEventListener("click", async () => {
        const index = Number(b.dataset.memIdx || 0);
        await fetch("/api/memory/remove", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ index }) });
        openMemoryModal();
      });
    });
  } catch (err) {
    listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc" style="color:var(--accent-red);">${escapeHtml(err.message)}</span></div>`;
  }
}

async function openPlanModal() {
  document.getElementById("plan-overlay")?.classList.remove("hidden");
  const listEl = document.getElementById("plan-steps-list");
  if (!listEl) return;
  const todos = (Array.isArray(state.todos) && state.todos.length) ? state.todos : (state.bootstrap?.todos || []);
  if (!todos.length) {
    listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc">Plan mode is active. Describe a task in chat to generate step-by-step TODOs before editing files.</span></div>`;
    return;
  }
  listEl.innerHTML = todos.map((t, i) => `
    <div class="parity-list-row">
      <div style="min-width:0;flex:1;">
        <div class="ag-row-title">${i + 1}. ${escapeHtml(t.content || t.title || String(t))}</div>
      </div>
      <span class="cap-tag">${escapeHtml(String(t.status || "pending").toUpperCase())}</span>
    </div>
  `).join("");
}

async function openCustomCommandsModal() {
  document.getElementById("custom-commands-overlay")?.classList.remove("hidden");
  const cmdsEl = document.getElementById("cc-commands-list");
  const hooksEl = document.getElementById("cc-hooks-list");
  try {
    const r = await fetch("/api/extensions/custom");
    const d = await r.json();
    const cmds = d.commands || [];
    if (cmdsEl) {
      cmdsEl.innerHTML = cmds.length
        ? cmds.map((c) => `
            <div class="parity-list-row">
              <div style="min-width:0;flex:1;">
                <div class="ag-row-title" style="font-family:var(--font-mono);">${escapeHtml(c.name)}</div>
                <div class="ag-row-desc">${escapeHtml(c.description || "")}</div>
              </div>
              <button type="button" class="ed-action-btn compact primary btn-cc-run" data-cc-body="${escapeHtml(c.body || "")}">Run</button>
            </div>
          `).join("")
        : `<div class="parity-list-row"><span class="ag-row-desc">No custom commands in .cmdaicode/commands/ yet.</span></div>`;
      cmdsEl.querySelectorAll(".btn-cc-run").forEach((b) => {
        b.addEventListener("click", async () => {
          const promptTxt = b.dataset.ccBody || "";
          document.getElementById("custom-commands-overlay")?.classList.add("hidden");
          if (promptTxt) await dispatchAgentPrompt(promptTxt);
        });
      });
    }
    if (hooksEl) {
      const hookRows = [];
      for (const evName of ["PreToolUse", "PostToolUse", "SessionStart", "Stop"]) {
        const evList = Array.isArray(d.hooks?.[evName]) ? d.hooks[evName] : [];
        for (const h of evList) {
          hookRows.push({ event: evName, matcher: h.matcher || "*", command: h.command || "" });
        }
      }
      hooksEl.innerHTML = hookRows.length
        ? hookRows.map((h) => `
            <div class="parity-list-row">
              <span class="cap-tag">${escapeHtml(h.event)}</span>
              <span class="cap-tag">${escapeHtml(h.matcher || "*")}</span>
              <span class="ag-row-desc" style="flex:1;font-family:var(--font-mono);">${escapeHtml(h.command || "")}</span>
            </div>
          `).join("")
        : `<div class="parity-list-row"><span class="ag-row-desc">No hooks in .cmdaicode/hooks.json yet.</span></div>`;
    }
  } catch (err) {
    if (cmdsEl) cmdsEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc" style="color:var(--accent-red);">${escapeHtml(err.message)}</span></div>`;
  }
}

async function openPluginsModal() {
  document.getElementById("plugins-overlay")?.classList.remove("hidden");
  const listEl = document.getElementById("plugins-list");
  if (!listEl) return;
  listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc">Discovering plugins...</span></div>`;
  try {
    const r = await fetch("/api/plugins");
    const d = await r.json();
    const plugins = d.plugins || [];
    if (!plugins.length) {
      listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc">No plugins found in .cmdaicode/plugins or ~/.cmdaicode/plugins.</span></div>`;
      return;
    }
    listEl.innerHTML = plugins.map((p) => `
      <div class="parity-list-row">
        <div style="min-width:0;flex:1;">
          <div class="ag-row-title">${escapeHtml(p.name)} <span class="cap-tag">${escapeHtml(p.scope || "project")} · v${escapeHtml(p.version || "1.0.0")}</span></div>
          <div class="ag-row-desc">${escapeHtml(p.description || "")} (${p.commands_count || 0} cmds, ${p.rules_count || 0} rules, ${p.hooks_count || 0} hooks)</div>
        </div>
        <div style="display:flex;gap:6px;align-items:center;">
          <button type="button" class="ed-action-btn compact ${p.enabled ? "" : "primary"} btn-plug-tog" data-plug-id="${escapeHtml(p.id)}" data-plug-en="${p.enabled ? "1" : "0"}">${p.enabled ? "Disable" : "Enable"}</button>
          <button type="button" class="ed-action-btn compact danger-soft btn-plug-del" data-plug-path="${escapeHtml(p.path || "")}">Delete</button>
        </div>
      </div>
    `).join("");
    listEl.querySelectorAll(".btn-plug-tog").forEach((b) => {
      b.addEventListener("click", async () => {
        const id = b.dataset.plugId || "";
        const enabled = b.dataset.plugEn !== "1";
        await fetch("/api/plugins/toggle", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id, enabled }) });
        openPluginsModal();
      });
    });
    listEl.querySelectorAll(".btn-plug-del").forEach((b) => {
      b.addEventListener("click", async () => {
        const path = b.dataset.plugPath || "";
        await fetch("/api/plugins/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path }) });
        openPluginsModal();
      });
    });
  } catch (err) {
    listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc" style="color:var(--accent-red);">${escapeHtml(err.message)}</span></div>`;
  }
}

async function openReleasesModal(refresh = false) {
  document.getElementById("releases-overlay")?.classList.remove("hidden");
  const badge = document.getElementById("releases-version-badge");
  const listEl = document.getElementById("releases-list");
  if (!listEl) return;
  listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc">Loading release notes...</span></div>`;
  try {
    const r = await fetch(`/api/releases?refresh=${refresh ? "true" : "false"}`);
    const d = await r.json();
    if (badge) badge.textContent = `Installed: ${d.current_version || "v1.0.1"} · Source: ${d.source || "cache"}`;
    const rels = d.releases || [];
    listEl.innerHTML = rels.length
      ? rels.map((rel) => `
          <div class="parity-list-row" style="flex-direction:column;align-items:stretch;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
              <strong>${escapeHtml(rel.name || rel.tag || "Release")}</strong>
              <span class="cap-tag">${escapeHtml(rel.tag || "")} ${rel.published_at ? `· ${escapeHtml(String(rel.published_at).slice(0, 10))}` : ""}</span>
            </div>
            <div class="assistant-md" style="font-size:12.5px;margin-top:6px;">${formatMd(rel.body || "Release notes unavailable offline.")}</div>
          </div>
        `).join("")
      : `<div class="parity-list-row"><span class="ag-row-desc">No release history loaded yet.</span></div>`;
  } catch (err) {
    listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc" style="color:var(--accent-red);">${escapeHtml(err.message)}</span></div>`;
  }
}

function openUpdateModal() {
  document.getElementById("update-modal")?.classList.remove("hidden");
}

async function refreshShareTunnelModal() {
  const listEl = document.getElementById("share-tunnel-status");
  if (!listEl) return;
  try {
    const r = await fetch("/api/share/status");
    const d = await r.json();
    const active = d.active || [];
    const head = `<div class="parity-list-row">
      <span class="ag-row-desc">cloudflared: <strong>${d.cloudflared_installed ? "Installed" : "Missing"}</strong> · rust web host: <strong>${d.rust_web_ready ? "Ready" : "Missing"}</strong></span>
      <span class="cap-tag">${active.length} active</span>
    </div>`;
    const rows = active.map((a) => `
      <div class="parity-list-row">
        <span class="ag-row-title">/${escapeHtml(a.mode || "share")} · ${escapeHtml(a.title || "CMDAI CODE")}</span>
        ${a.pin ? `<span class="cap-tag">PIN: ${escapeHtml(a.pin)}</span>` : `<span class="cap-tag">RUNNING</span>`}
      </div>
    `).join("");
    listEl.innerHTML = head + rows;
  } catch (err) {
    listEl.innerHTML = `<div class="parity-list-row"><span class="ag-row-desc" style="color:var(--accent-red);">${escapeHtml(err.message)}</span></div>`;
  }
}

async function openShareTunnelModal(initialMode = null) {
  document.getElementById("share-tunnel-overlay")?.classList.remove("hidden");
  await refreshShareTunnelModal();
  if (initialMode) toast(`Choose Launch /${initialMode} or inspect active tunnels`);
}

async function stopShareTunnels() {
  const r = await fetch("/api/share/stop", { method: "POST" });
  const d = await r.json().catch(() => ({}));
  await refreshShareTunnelModal();
  toast(`Stopped ${d.stopped ?? 0} active tunnel/share process(es)`);
}

(function initCmdaiCliParity() {
  const $ = (id) => document.getElementById(id);

  async function refreshCliSettings() {
    try {
      const r = await fetch("/api/settings/cli");
      if (!r.ok) return;
      const d = await r.json();
      if ($("engine-flash-attn")) $("engine-flash-attn").checked = Boolean(d.flash_attn);
      if ($("engine-kv-cache") && d.kv_cache_type) $("engine-kv-cache").value = d.kv_cache_type;
      if ($("engine-keyring")) $("engine-keyring").checked = Boolean(d.use_system_keyring);
      if ($("set-cli-flash-attn")) $("set-cli-flash-attn").checked = Boolean(d.flash_attn);
      if ($("set-cli-kv-cache") && d.kv_cache_type) $("set-cli-kv-cache").value = d.kv_cache_type;
      if ($("set-cli-keyring")) $("set-cli-keyring").checked = Boolean(d.use_system_keyring);
    } catch (_) {}
  }

  async function saveCliPatch(patch) {
    try {
      const r = await fetch("/api/settings/cli", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.settings?.error) toast(d.settings?.error || "Couldn't save the setting");
      await refreshCliSettings();
    } catch (_) {}
  }

  $("btn-hf-search")?.addEventListener("click", runHfSearch);
  $("hf-search-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") runHfSearch();
  });

  // Parity Modals & Action Bindings
  $("btn-close-system-prompt")?.addEventListener("click", () => $("system-prompt-overlay")?.classList.add("hidden"));
  $("btn-sp-save")?.addEventListener("click", async () => {
    const name = ($("sp-new-name")?.value || "").trim();
    const text = ($("sp-new-text")?.value || "").trim();
    if (!name || !text) return toast("Prompt name and text are required");
    const r = await fetch("/api/prompts/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name, text }) });
    if (r.ok) {
      if ($("sp-new-name")) $("sp-new-name").value = "";
      if ($("sp-new-text")) $("sp-new-text").value = "";
      toast(`Saved & activated prompt: ${name}`);
      openSystemPromptModal();
    }
  });

  $("btn-close-memory")?.addEventListener("click", () => $("memory-overlay")?.classList.add("hidden"));
  const submitMemoryAdd = async () => {
    const inp = $("memory-add-input");
    const content = (inp?.value || "").trim();
    if (!content) return toast("Enter a memory note first");
    await fetch("/api/memory/add", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content }) });
    if (inp) inp.value = "";
    openMemoryModal();
  };
  $("btn-memory-add")?.addEventListener("click", submitMemoryAdd);
  $("memory-add-input")?.addEventListener("keydown", (e) => { if (e.key === "Enter") submitMemoryAdd(); });
  $("btn-memory-clear")?.addEventListener("click", async () => {
    await fetch("/api/memory/clear", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) });
    toast("Cleared project memory");
    openMemoryModal();
  });


  $("btn-close-plan")?.addEventListener("click", () => $("plan-overlay")?.classList.add("hidden"));
  const switchPlanExecMode = async (targetMode) => {
    state.mode = normalizeMode(targetMode);
    updateModeUI();
    await fetch("/api/settings/general", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode: state.mode }) }).catch(() => {});
    $("plan-overlay")?.classList.add("hidden");
    toast(`Switched to ${state.mode} mode`);
  };
  $("btn-plan-run-code")?.addEventListener("click", () => switchPlanExecMode("code"));
  $("btn-plan-run-auto")?.addEventListener("click", () => switchPlanExecMode("auto"));

  $("btn-close-custom-commands")?.addEventListener("click", () => $("custom-commands-overlay")?.classList.add("hidden"));
  $("btn-cc-save-cmd")?.addEventListener("click", async () => {
    const name = ($("cc-cmd-name")?.value || "").trim();
    const content = ($("cc-cmd-body")?.value || "").trim();
    if (!name || !content) return toast("Command name and template required");
    await fetch("/api/extensions/custom/command", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name, content }) });
    if ($("cc-cmd-name")) $("cc-cmd-name").value = "";
    if ($("cc-cmd-body")) $("cc-cmd-body").value = "";
    toast(`Saved custom command /${name.replace(/^\//, "")}`);
    openCustomCommandsModal();
  });
  $("btn-cc-save-hook")?.addEventListener("click", async () => {
    const event = ($("cc-hook-event")?.value || "PostToolUse").trim();
    const matcher = ($("cc-hook-matcher")?.value || "write|edit").trim();
    const command = ($("cc-hook-cmd")?.value || "").trim();
    if (!command) return toast("Hook shell command required");
    const r = await fetch("/api/extensions/custom/hook", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ event, matcher, command }) });
    if (!r.ok) {
      const err = await r.json().catch(() => ({}));
      return toast(err.detail || "Failed to add hook");
    }
    if ($("cc-hook-cmd")) $("cc-hook-cmd").value = "";
    toast(`Added ${event} hook`);
    openCustomCommandsModal();
  });
  const installHookPreset = async (preset, label) => {
    const r = await fetch("/api/extensions/custom/hook", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ preset }) });
    if (!r.ok) {
      const err = await r.json().catch(() => ({}));
      return toast(err.detail || "Failed to apply hook preset");
    }
    toast(`Enabled hook preset: ${label}`);
    openCustomCommandsModal();
  };
  $("btn-cc-preset-env")?.addEventListener("click", () => installHookPreset("protect_env", "Protect .env (PreToolUse)"));
  $("btn-cc-preset-safe")?.addEventListener("click", () => installHookPreset("block_destructive", "Block destructive commands (PreToolUse)"));

  $("btn-close-plugins")?.addEventListener("click", () => $("plugins-overlay")?.classList.add("hidden"));
  $("btn-plugin-create")?.addEventListener("click", async () => {
    const name = ($("plugin-new-name")?.value || "").trim();
    const description = ($("plugin-new-desc")?.value || "").trim();
    if (!name) return toast("Plugin name required");
    await fetch("/api/plugins/create", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name, description }) });
    if ($("plugin-new-name")) $("plugin-new-name").value = "";
    if ($("plugin-new-desc")) $("plugin-new-desc").value = "";
    toast(`Created plugin: ${name}`);
    openPluginsModal();
  });

  $("btn-close-releases")?.addEventListener("click", () => $("releases-overlay")?.classList.add("hidden"));
  $("btn-releases-refresh")?.addEventListener("click", () => openReleasesModal(true));

  $("btn-close-update-modal")?.addEventListener("click", () => $("update-modal")?.classList.add("hidden"));
  // First click shows the changes, the second one installs exactly those.
  let updateOffer = null;
  $("btn-run-update-now")?.addEventListener("click", async () => {
    const btn = $("btn-run-update-now");
    const sum = $("update-summary-text");
    const stepsEl = $("update-steps-list");
    const approve = updateOffer;
    updateOffer = null;
    if (btn) btn.disabled = true;
    if (sum) sum.textContent = approve ? "Installing the changes..." : "Checking for updates...";
    try {
      if (!approve) {
        const offer = await fetch("/api/update/check").then((r) => r.json());
        if (stepsEl) stepsEl.innerHTML = (offer.lines || []).map((l) => `<div class="parity-list-row"><span class="ag-row-desc">${escapeHtml(l)}</span></div>`).join("");
        if (offer.available) updateOffer = offer.approve;
        if (sum) sum.textContent = offer.available ? offer.title : offer.error || `Already up to date (${offer.version_before || "?"})`;
        return;
      }
      const r = await fetch("/api/update/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ approve }) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || "not confirmed");
      if (sum) sum.textContent = `${d.ok ? "Completed" : "Finished with warnings"}: ${d.version_before || "?"} -> ${d.version_after || "?"}`;
      if (stepsEl) {
        const rows = (d.steps || []).map((s) => `
          <div class="parity-list-row">
            <span class="ag-row-title">${escapeHtml(s.label || "")}</span>
            <span class="cap-tag">${escapeHtml(s.status || "")}</span>
          </div>
        `).join("");
        const msgs = (d.messages || []).map((m) => `<div class="parity-list-row"><span class="ag-row-desc">${escapeHtml(m)}</span></div>`).join("");
        stepsEl.innerHTML = rows + msgs;
      }
    } catch (err) {
      if (sum) sum.textContent = `Update failed: ${err.message}`;
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = updateOffer ? "Install these changes" : "Check for updates";
      }
    }
  });

  $("btn-close-share-tunnel")?.addEventListener("click", () => $("share-tunnel-overlay")?.classList.add("hidden"));
  [["btn-launch-tunnel", "tunnel"], ["btn-launch-share", "share"], ["btn-launch-live", "live"]].forEach(([bid, mode]) => {
    $(bid)?.addEventListener("click", async () => {
      const r = await fetch("/api/share/launch", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode, session_id: state.activeSessionId || "" }) });
      const d = await r.json().catch(() => ({}));
      if (!d.ok && d.error) toast(d.error);
      else toast(`Launched /${mode} window${d.pin ? ` (PIN ${d.pin})` : ""}`);
      refreshShareTunnelModal();
    });
  });
  $("btn-stop-tunnels")?.addEventListener("click", stopShareTunnels);

  // Sync Flash Attn / KV Cache / Keyring toggles in both Engine & Settings
  $("engine-flash-attn")?.addEventListener("change", (e) => saveCliPatch({ flash_attn: e.target.checked }));
  $("engine-kv-cache")?.addEventListener("change", (e) => saveCliPatch({ kv_cache_type: e.target.value }));
  $("engine-keyring")?.addEventListener("change", (e) => saveCliPatch({ use_system_keyring: e.target.checked }));
  $("set-cli-flash-attn")?.addEventListener("change", (e) => saveCliPatch({ flash_attn: e.target.checked }));
  $("set-cli-kv-cache")?.addEventListener("change", (e) => saveCliPatch({ kv_cache_type: e.target.value }));
  $("set-cli-keyring")?.addEventListener("change", (e) => saveCliPatch({ use_system_keyring: e.target.checked }));

  $("btn-nav-models")?.addEventListener("click", refreshCliSettings);
  $("btn-sidebar-settings")?.addEventListener("click", refreshCliSettings);
  refreshCliSettings();

  // 3. Voice dictation: record, then turn it into text
  let vRec = false, vCtx = null, vStream = null, vProc = null, vChunks = [], vTimer = null;
  let vPrefixText = "", vSilenceSec = 0.0;
  const VOICE_AT = {
    main: { btn: "btn-composer-voice", input: "composer-input" },
    side: { btn: "btn-side-voice", input: "side-input" },
  };
  // While recording, the wave and its two buttons stand where the text is typed.
  Object.values(VOICE_AT).forEach((at) => {
    const icon = (path) => `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg>`;
    at.bar = document.createElement("div");
    at.bar.className = "voice-bar";
    at.bar.innerHTML = `<canvas class="voice-wave-canvas" aria-hidden="true"></canvas>
      <span class="voice-time" role="timer">0:00</span>
      <button type="button" class="voice-cancel" title="Cancel (Esc)" aria-label="Cancel dictation">${icon('<path d="M18 6l-12 12"/><path d="M6 6l12 12"/>')}</button>
      <button type="button" class="voice-done" title="Use the text (Enter)" aria-label="Finish dictation">${icon('<path d="M5 12l5 5l10 -10"/>')}</button>`;
    at.row = $(at.input).parentElement;
    at.row.appendChild(at.bar);
    at.bar.querySelector(".voice-cancel").addEventListener("click", () => stopVoiceRecording(true));
    at.bar.querySelector(".voice-done").addEventListener("click", () => stopVoiceRecording());
  });
  let vStarting = false; // waiting for the microphone
  let vAt = VOICE_AT.main; // where the current recording types
  function encodeWav16k(chunks, sr) {
    const total = chunks.reduce((a, c) => a + c.length, 0);
    const merged = new Float32Array(total);
    let off = 0;
    for (const c of chunks) { merged.set(c, off); off += c.length; }
    const ratio = sr / 16000;
    const outLen = Math.max(1, Math.floor(merged.length / ratio));
    const pcm = new Int16Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const s = Math.max(-1, Math.min(1, merged[Math.floor(i * ratio)] || 0));
      pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    const buf = new ArrayBuffer(44 + pcm.length * 2);
    const v = new DataView(buf);
    const ws = (o, str) => { for (let i = 0; i < str.length; i++) v.setUint8(o + i, str.charCodeAt(i)); };
    ws(0, "RIFF"); v.setUint32(4, 36 + pcm.length * 2, true); ws(8, "WAVE"); ws(12, "fmt ");
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
    ws(36, "data"); v.setUint32(40, pcm.length * 2, true);
    for (let i = 0; i < pcm.length; i++) v.setInt16(44 + i * 2, pcm[i], true);
    const bytes = new Uint8Array(buf);
    let bin = "";
    for (let i = 0; i < bytes.length; i += 8192) bin += String.fromCharCode(...bytes.subarray(i, i + 8192));
    return btoa(bin);
  }

  function applyVoiceText(inp, text) {
    if (!inp || !text) return;
    const clean = text.trim();
    if (!clean) return;
    const sep = vPrefixText && !/\s$/.test(vPrefixText) ? " " : "";
    const combined = `${vPrefixText}${sep}${clean}`;
    inp.value = combined;
    inp.dispatchEvent(new Event("input"));
    try {
      inp.selectionStart = inp.selectionEnd = combined.length;
    } catch (_) {}
  }

  async function stopVoiceRecording(discard = false) {
    if (!vRec) return;
    const inp = $(vAt.input);
    vRec = false;
    clearInterval(vTimer);
    vAt.bar.classList.toggle("finishing", !discard);
    const sr = vCtx ? vCtx.sampleRate : 44100;
    const finalChunks = discard ? [] : vChunks.slice();
    try {
      vProc?.disconnect();
      await vCtx?.close();
      vStream?.getTracks().forEach((t) => t.stop());
    } catch (_) {}

    if (finalChunks.length >= 1) {
      try {
        const b64 = encodeWav16k(finalChunks, sr);
        const r = await fetch("/api/voice/transcribe", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ audio_wav_base64: b64 }),
        });
        const d = await r.json().catch(() => ({}));
        if (r.ok && d.ok && d.text) {
          vAt.row.classList.remove("voice-active"); // the box measures its text, so it has to show
          applyVoiceText(inp, d.text);
        } else if (!r.ok || d.error) {
          toast("Voice error: " + (d.error || `HTTP ${r.status}`));
        }
      } catch (err) {
        toast("Voice error: " + (err?.message || "network failed"));
      }
    }
    vAt.bar.classList.remove("finishing");
    vAt.row.classList.remove("voice-active");
    if (!mobileUI.isMobile) inp.focus();
  }

  // Enter takes the text, Esc drops the recording.
  document.addEventListener("keydown", (e) => {
    if (!vRec || (e.key !== "Escape" && (e.key !== "Enter" || e.shiftKey))) return;
    e.preventDefault();
    e.stopPropagation();
    stopVoiceRecording(e.key === "Escape");
  }, true);

  // Send takes the text first, so it can be read before it goes out.
  document.addEventListener("click", (e) => {
    if (!vRec || !e.target.closest?.(".send-glow-btn")?.closest(".composer-inner-card")?.contains(vAt.row)) return;
    if (vAt === VOICE_AT.main && state.isGenerating) return; // there it is the stop button
    e.preventDefault();
    e.stopPropagation();
    stopVoiceRecording();
  }, true);

  Object.values(VOICE_AT).forEach((at) => $(at.btn)?.addEventListener("click", async () => {
    if (vStarting || vAt.bar.classList.contains("finishing")) return; // one recording at a time
    if (vRec) {
      const same = vAt === at;
      await stopVoiceRecording();
      if (same) return;
    }
    vAt = at;
    const inp = $(vAt.input);
    if (!navigator.mediaDevices?.getUserMedia) {
      toast("Microphone requires localhost or HTTPS (Cloudflare Tunnel).");
      return;
    }
    if (state.voiceReady === false) {
      toast(state.voiceDetail || "Set up a voice model first");
      openModelsView("voice");
      return;
    }
    vStarting = true;
    try {
      vStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      const AC = window.AudioContext || window.webkitAudioContext;
      vCtx = new AC();
      if (vCtx.state === "suspended") {
        await vCtx.resume();
      }
      const src = vCtx.createMediaStreamSource(vStream);
      vProc = vCtx.createScriptProcessor(4096, 1, 1);
      const silentGain = vCtx.createGain();
      silentGain.gain.value = 0;

      vChunks = [];
      vPrefixText = inp?.value || "";
      vSilenceSec = 0.0;
      const levels = [];
      let hadAnySpeech = false;
      let drawnAt = Date.now();

      vProc.onaudioprocess = (ev) => {
        const ch = ev.inputBuffer.getChannelData(0);
        vChunks.push(new Float32Array(ch));
      };
      src.connect(vProc);
      vProc.connect(silentGain);
      silentGain.connect(vCtx.destination);
      vRec = true;
      const canvas = vAt.bar.querySelector("canvas");
      const time = vAt.bar.querySelector(".voice-time");
      time.textContent = "0:00";
      vAt.bar.style.minHeight = `${inp.offsetHeight}px`; // the box keeps its size
      vAt.row.classList.add("voice-active");
      const startedAt = Date.now();
      const ear = vCtx.createAnalyser();
      ear.fftSize = 2048;
      src.connect(ear);
      const heard = new Float32Array(ear.fftSize);

      // The newest sound enters on the right and slides left; silence is a row of dots.
      const STEP = 4;
      const drawWave = () => {
        if (!vRec) return;
        const sec = Math.floor((Date.now() - startedAt) / 1000);
        time.textContent = `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
        ear.getFloatTimeDomainData(heard);
        const loud = Math.sqrt(heard.reduce((sum, v) => sum + v * v, 0) / heard.length);
        levels.push(loud);
        // Speech stands out from the room: the quietest moment of the last 3 s.
        const room = Math.min(...levels.slice(-60));
        if (loud > Math.max(0.008, room * 2.5)) {
          hadAnySpeech = true;
          vSilenceSec = 0.0;
        } else if (hadAnySpeech) {
          vSilenceSec += (Date.now() - drawnAt) / 1000;
        }
        drawnAt = Date.now();
        if (vSilenceSec >= 3.0) return void stopVoiceRecording();
        const dpr = window.devicePixelRatio || 1;
        const W = canvas.clientWidth, H = canvas.clientHeight;
        if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
          canvas.width = Math.round(W * dpr);
          canvas.height = Math.round(H * dpr);
        }
        const count = Math.floor(W / STEP);
        if (levels.length > count) levels.splice(0, levels.length - count);
        const ctx = canvas.getContext("2d");
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, W, H);
        ctx.fillStyle = getComputedStyle(canvas).color;
        for (let i = 0; i < count; i++) {
          const v = levels[levels.length - count + i];
          // Loudness is felt by its root, so quiet speech still moves the bars.
          const h = v > 0.004 ? Math.max(4, Math.min(1, Math.sqrt(v) * 1.7) * H) : 2;
          ctx.globalAlpha = v === undefined ? 0.22 : h > 2 ? 1 : 0.45;
          ctx.beginPath();
          ctx.roundRect(W - (count - i) * STEP, (H - h) / 2, 2, h, 1);
          ctx.fill();
        }
      };
      drawWave();
      vTimer = setInterval(drawWave, 50);
    } catch (err) {
      vStream?.getTracks().forEach((t) => t.stop());
      toast("Mic error: " + (err?.message || "permission denied"));
    } finally {
      vStarting = false;
    }
  }));
})();


// ==========================================================================
// HEADLESS BROWSER CONTROL PANEL (1:1 Rounded Cursor + Frosted Whisper + Tap Burst)
// ==========================================================================
const _browserUiState = {
  lastFrameSeq: -1,
  lastClickSeq: 0,
  width: 1280,
  height: 800,
  takeControl: false,
  lastCursor: { x: 640, y: 400, state: "idle", label: "" },
};

function _positionBrowserCursor() {
  const imgEl = document.getElementById("browser-frame-img");
  const cursorEl = document.getElementById("browser-ai-cursor");
  const whisperEl = document.getElementById("browser-whisper-pill");
  if (!imgEl || !cursorEl) return;
  const rect = imgEl.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const cur = _browserUiState.lastCursor || {};
  const px = Math.round((Number(cur.x || 0) / _browserUiState.width) * rect.width);
  const py = Math.round((Number(cur.y || 0) / _browserUiState.height) * rect.height);
  cursorEl.style.transform = `translate3d(${px}px, ${py}px, 0)`;
  cursorEl.style.opacity = _browserUiState.takeControl ? "0.25" : "1";
  if (whisperEl) {
    const flipLim = Math.min(240, Math.round(rect.width * 0.48));
    whisperEl.classList.toggle("flip-left", px > rect.width - flipLim);
    whisperEl.classList.toggle("flip-top", py > rect.height - 64);
  }
}

async function refreshBrowserState() {
  try {
    const res = await fetch("/api/browser/state");
    if (!res.ok) return;
    const data = await res.json();
    applyBrowserState(data);
  } catch (_) {}
}

function applyBrowserState(st) {
  if (!st) return;
  _browserUiState.width = Number(st.width || 1280);
  _browserUiState.height = Number(st.height || 800);
  _browserUiState.takeControl = Boolean(st.take_control);

  const urlInp = document.getElementById("browser-url-input");
  const emptyEl = document.getElementById("browser-empty-state");
  const stageEl = document.getElementById("browser-frame-stage");
  const imgEl = document.getElementById("browser-frame-img");
  const cursorEl = document.getElementById("browser-ai-cursor");
  const whisperEl = document.getElementById("browser-whisper-pill");
  const whisperTxt = document.getElementById("browser-whisper-text");
  const tapEl = document.getElementById("browser-tap-burst");
  const takeBtn = document.getElementById("btn-browser-take-control");
  const consBadge = document.getElementById("browser-console-badge");
  const consList = document.getElementById("browser-console-list");

  if (urlInp && st.url && document.activeElement !== urlInp) {
    urlInp.value = st.url;
  }
  if (takeBtn) {
    takeBtn.textContent = _browserUiState.takeControl ? "Release Control" : "Take Control";
    takeBtn.style.borderColor = _browserUiState.takeControl ? "var(--accent-blue)" : "";
    takeBtn.style.color = _browserUiState.takeControl ? "var(--accent-blue)" : "";
  }
  if (stageEl) {
    const bw = _browserUiState.width;
    const bh = _browserUiState.height;
    const dev = st.device || (bw < bh ? (bw <= 480 ? "mobile" : "tablet") : "desktop");
    stageEl.style.aspectRatio = `${bw} / ${bh}`;
    stageEl.classList.toggle("device-mobile", dev === "mobile");
    stageEl.classList.toggle("device-tablet", dev === "tablet");
    stageEl.classList.toggle("user-control", _browserUiState.takeControl);
  }

  const isRunning = Boolean(st.running && st.has_frame);
  const sumObj = !isRunning && st.last_session && st.last_session.summary ? st.last_session : null;
  emptyEl?.classList.toggle("hidden", isRunning || Boolean(sumObj));
  stageEl?.classList.toggle("hidden", !isRunning);
  stageEl?.classList.toggle("agent-active", isRunning && !_browserUiState.takeControl);

  const favEl = document.getElementById("browser-omnibox-fav");
  const globeEl = document.getElementById("browser-omnibox-globe");
  const favUrl = String(st.favicon || (sumObj && sumObj.favicon) || "");
  if (favEl && globeEl && favUrl !== _browserUiState.lastFav) {
    _browserUiState.lastFav = favUrl;
    if (!favUrl) {
      favEl.classList.add("hidden");
      globeEl.classList.remove("hidden");
    } else {
      favEl.onload = () => { favEl.classList.remove("hidden"); globeEl.classList.add("hidden"); };
      favEl.onerror = () => { favEl.classList.add("hidden"); globeEl.classList.remove("hidden"); };
      favEl.src = favUrl;
    }
  }

  const sumCard = document.getElementById("browser-summary-card");
  if (sumCard) {
    sumCard.classList.toggle("hidden", !sumObj);
    if (sumObj) {
      const stepsHtml = (sumObj.steps || []).map((s) => `<li>${escapeHtml(s)}</li>`).join("");
      sumCard.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <strong style="font-size:14px;color:var(--text-primary);">${escapeHtml(sumObj.title || sumObj.url || "Browser Session Complete")}</strong>
          <button id="btn-browser-sum-reopen" class="ed-action-btn compact" type="button">Reopen URL</button>
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:6px;">
          <span class="cap-tag">${escapeHtml(sumObj.model || "Browser Agent")}</span>
          <span class="cap-tag">${Number(sumObj.steps_count || 0)} steps</span>
          <span class="cap-tag">${Number(sumObj.elapsed || 0)}s</span>
          <span class="cap-tag">${Number(sumObj.console_errors || 0)} errors</span>
        </div>
        <div style="font-size:13px;line-height:1.6;color:var(--text-primary);white-space:pre-wrap;">${escapeHtml(sumObj.summary || "")}</div>
        ${stepsHtml ? `<details style="border:1px solid var(--border-hairline);border-radius:8px;padding:6px 10px;background:var(--bg-app);"><summary style="cursor:pointer;font-size:12px;color:var(--text-secondary);">Steps Performed (${(sumObj.steps || []).length})</summary><ol style="margin:6px 0 2px 18px;font-family:var(--font-mono);font-size:11.3px;color:var(--text-secondary);">${stepsHtml}</ol></details>` : ""}
      `;
      document.getElementById("btn-browser-sum-reopen")?.addEventListener("click", () => {
        if (urlInp && sumObj.url) urlInp.value = sumObj.url;
        document.getElementById("btn-browser-go")?.click();
      });
    }
  }

  const stPill = document.getElementById("browser-status-pill");
  const stLbl = document.getElementById("browser-status-lbl");
  if (stPill && stLbl) {
    stPill.classList.toggle("live", isRunning && !_browserUiState.takeControl);
    stPill.classList.toggle("user", isRunning && _browserUiState.takeControl);
    stLbl.textContent = !isRunning ? "Idle" : (_browserUiState.takeControl ? "You" : "Agent");
  }

  if (isRunning && imgEl && Number(st.frame_seq || 0) !== _browserUiState.lastFrameSeq) {
    _browserUiState.lastFrameSeq = Number(st.frame_seq || 0);
    imgEl.src = `/api/browser/frame?seq=${_browserUiState.lastFrameSeq}&t=${Date.now()}`;
  }

  // Smooth virtual cursor positioning + Frosted Whisper pill + Tap Burst
  const cur = st.cursor || {};
  _browserUiState.lastCursor = cur;
  if (cursorEl && imgEl && isRunning) {
    _positionBrowserCursor();
    const rect = imgEl.getBoundingClientRect();
    const px = rect.width ? Math.round((Number(cur.x || 0) / _browserUiState.width) * rect.width) : 0;
    const py = rect.height ? Math.round((Number(cur.y || 0) / _browserUiState.height) * rect.height) : 0;

    const lbl = String(cur.label || "").trim();
    const cState = String(cur.state || "idle").toLowerCase();
    if (whisperEl && whisperTxt) {
      const showPill = Boolean(lbl) && cState !== "idle" && !_browserUiState.takeControl;
      whisperEl.classList.toggle("hidden", !showPill);
      if (showPill) whisperTxt.textContent = lbl;
    }

    const clickSeq = Number(cur.click_seq || 0);
    if (clickSeq > _browserUiState.lastClickSeq) {
      _browserUiState.lastClickSeq = clickSeq;
      cursorEl.classList.add("pressing");
      setTimeout(() => cursorEl.classList.remove("pressing"), 180);
      if (tapEl) {
        tapEl.style.left = `${px}px`;
        tapEl.style.top = `${py}px`;
        tapEl.classList.remove("active");
        void tapEl.offsetWidth;
        tapEl.classList.add("active");
      }
    }
  }

  if (consBadge) {
    const errs = Number(st.console_errors || 0);
    consBadge.textContent = errs === 1 ? "1 error" : `${errs} errors`;
    consBadge.style.color = errs > 0 ? "var(--accent-red)" : "";
  }
  if (consList && Array.isArray(st.console_logs)) {
    consList.innerHTML = st.console_logs.length
      ? st.console_logs.map((l) => {
          const isErr = l.level === "error" || l.level === "exception";
          const col = isErr ? "var(--accent-red)" : "var(--text-secondary)";
          return `<div style="color:${col};">[${escapeHtml(l.level || "log")}] ${escapeHtml(l.text || "")}</div>`;
        }).join("")
      : `<div style="color:var(--text-muted);">No console output yet.</div>`;
  }
}

(function initBrowserPanelEvents() {
  const urlInp = document.getElementById("browser-url-input");
  const goBtn = document.getElementById("btn-browser-go");
  const takeBtn = document.getElementById("btn-browser-take-control");
  const stopBtn = document.getElementById("btn-browser-stop");
  const imgEl = document.getElementById("browser-frame-img");

  const doOpen = async () => {
    const url = (urlInp?.value || "").trim();
    if (!url) return;
    if (goBtn) goBtn.textContent = "...";
    try {
      const res = await fetch("/api/browser/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await res.json();
      if (data.state) applyBrowserState(data.state);
      if (!data.ok && data.error) toast(data.error);
    } catch (e) {
      toast("Browser open failed");
    } finally {
      if (goBtn) goBtn.textContent = "Go";
    }
  };

  goBtn?.addEventListener("click", doOpen);
  document.getElementById("btn-browser-reload")?.addEventListener("click", doOpen);
  document.querySelectorAll(".browser-chip[data-quick-url]").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (urlInp) urlInp.value = chip.dataset.quickUrl || "";
      doOpen();
    });
  });
  urlInp?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      doOpen();
    }
  });

  takeBtn?.addEventListener("click", async () => {
    const next = !_browserUiState.takeControl;
    const res = await fetch("/api/browser/take-control", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: next }),
    });
    if (res.ok) applyBrowserState(await res.json());
  });

  stopBtn?.addEventListener("click", async () => {
    const res = await fetch("/api/browser/close", { method: "POST" });
    if (res.ok) {
      _browserUiState.lastFrameSeq = -1;
      applyBrowserState({ running: false, has_frame: false, console_logs: [], console_errors: 0 });
      toast("Headless browser closed");
    }
  });

  imgEl?.addEventListener("load", _positionBrowserCursor);
  window.addEventListener("resize", _positionBrowserCursor);

  imgEl?.addEventListener("click", async (e) => {
    if (!_browserUiState.takeControl) return;
    const rect = imgEl.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const bx = Math.round(((e.clientX - rect.left) / rect.width) * _browserUiState.width);
    const by = Math.round(((e.clientY - rect.top) / rect.height) * _browserUiState.height);
    const res = await fetch("/api/browser/interact", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "click", x: bx, y: by }),
    });
    if (res.ok) {
      const data = await res.json();
      if (data.state) applyBrowserState(data.state);
    }
  });

  let _browserWheelBusy = false;
  imgEl?.addEventListener("wheel", async (e) => {
    if (!_browserUiState.takeControl) return;
    e.preventDefault();
    if (_browserWheelBusy) return;
    _browserWheelBusy = true;
    try {
      const dir = e.deltaY < 0 ? "up" : "down";
      const amt = Math.min(800, Math.max(220, Math.abs(Math.round(e.deltaY * 2.5))));
      const res = await fetch("/api/browser/interact", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "scroll", direction: dir, amount: amt }),
      });
      if (res.ok) {
        const data = await res.json();
        if (data.state) applyBrowserState(data.state);
      }
    } finally {
      setTimeout(() => { _browserWheelBusy = false; }, 160);
    }
  }, { passive: false });
})();
