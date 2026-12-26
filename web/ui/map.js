/**
 * Project map on a 2D canvas.
 * Tree: folders open and close like in a file explorer, so labels stay readable in a large project.
 * Radial and Force: every file as a dot, for seeing how the project hangs together.
 */

const ROW = 34;
const PILL_H = 28;
const COL_GAP = 56;
const FONT = '"Inter", "Segoe UI", system-ui, sans-serif';

export class CustomMindMap {
  constructor(hooks) {
    this.hooks = hooks; // { onOpenFileAtLine, onPinContext }
    this.canvas = document.getElementById("map-canvas");
    this.ctx = this.canvas.getContext("2d");

    this.nodes = new Map(); // id -> { id, label, kind, path, parent, children, files, ... }
    this.imports = [];
    this.open = new Set();
    this.visible = []; // ids drawn now
    this.positions = new Map(); // id -> { x, y, tx, ty }, x is the left edge in tree mode
    this.velocities = new Map();

    this.layoutMode = "layered";
    this.showImports = false;
    this.filterText = "";
    this.selectedId = null;
    this.hoverId = null;

    this.camX = 0;
    this.camY = 0;
    this.zoom = 1;
    this.fitted = false;

    this.pointer = null; // { id, x, y, moved, nodeId }
    this.animFrame = null;
    this.loaded = false;
    this.heat = 0;

    this.elStats = document.getElementById("map-stats-label");
    this.elSearch = document.getElementById("map-search-input");
    this.elPanel = document.getElementById("map-inspector");
    this.elInspTitle = document.getElementById("insp-node-title");
    this.elInspPath = document.getElementById("insp-node-path");
    this.elInspBody = document.getElementById("insp-body");

    this._bindEvents();
  }

  get isTree() {
    return this.layoutMode === "layered";
  }

  _bindEvents() {
    const $ = (id) => document.getElementById(id);
    window.addEventListener("resize", () => this.resizeCanvas());

    this.elSearch.addEventListener("input", () => {
      this.filterText = this.elSearch.value.trim().toLowerCase();
      this.computeLayout();
      if (this.isTree) this.fitView();
    });

    const layoutBtns = document.querySelectorAll(".map-layout-btns .map-btn");
    layoutBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        layoutBtns.forEach((b) => b.classList.toggle("active", b === btn));
        this.layoutMode = btn.dataset.layout;
        this.heat = 1;
        this.computeLayout(true);
        this.fitView();
      });
    });

    const impBtn = $("btn-map-imports-only");
    impBtn.addEventListener("click", () => {
      this.showImports = !this.showImports;
      impBtn.classList.toggle("active", this.showImports);
      impBtn.setAttribute("aria-pressed", String(this.showImports));
    });

    $("btn-map-zoom-in").addEventListener("click", () => this.setZoom(this.zoom * 1.2));
    $("btn-map-zoom-out").addEventListener("click", () => this.setZoom(this.zoom / 1.2));
    $("btn-map-fit").addEventListener("click", () => this.fitView());
    $("btn-insp-close").addEventListener("click", () => this.clearSelection());

    $("btn-insp-open-editor").addEventListener("click", () => {
      const node = this.nodes.get(this.selectedId);
      if (node?.kind === "file") this.hooks.onOpenFileAtLine?.(node.path, 1);
    });
    $("btn-insp-pin-context").addEventListener("click", () => {
      const node = this.nodes.get(this.selectedId);
      if (node?.kind === "file") this.hooks.onPinContext?.(node.path);
    });

    // Pointer events cover mouse, pen and touch.
    this.canvas.addEventListener("pointerdown", (e) => {
      if (this.pointer || e.button) return;
      const hit = this._hitTest(e.offsetX, e.offsetY);
      this.pointer = { id: e.pointerId, x: e.clientX, y: e.clientY, moved: false, nodeId: hit?.id || null };
      this.canvas.setPointerCapture(e.pointerId);
    });

    this.canvas.addEventListener("pointermove", (e) => {
      const p = this.pointer;
      if (!p) {
        const hit = this._hitTest(e.offsetX, e.offsetY);
        this.hoverId = hit?.id || null;
        this.canvas.style.cursor = hit ? "pointer" : "grab";
        return;
      }
      if (p.id !== e.pointerId) return;
      const dx = e.clientX - p.x;
      const dy = e.clientY - p.y;
      if (!p.moved && Math.hypot(dx, dy) < 4) return;
      p.moved = true;
      p.x = e.clientX;
      p.y = e.clientY;
      const pos = !this.isTree && p.nodeId ? this.positions.get(p.nodeId) : null;
      if (pos) {
        pos.x = pos.tx = pos.x + dx / this.zoom;
        pos.y = pos.ty = pos.y + dy / this.zoom;
        this.heat = Math.max(this.heat, 0.3);
      } else {
        this.camX += dx;
        this.camY += dy;
        this.canvas.style.cursor = "grabbing";
      }
    });

    const release = (e) => {
      const p = this.pointer;
      if (!p || p.id !== e.pointerId) return;
      this.pointer = null;
      this.canvas.style.cursor = "grab";
      if (p.moved || e.type === "pointercancel") return;
      const node = this.nodes.get(p.nodeId);
      if (!node) this.clearSelection();
      else if (this.isTree && node.children.length) this.toggleFolder(node.id);
      else this.selectNode(node.id);
    };
    this.canvas.addEventListener("pointerup", release);
    this.canvas.addEventListener("pointercancel", release);
    this.canvas.addEventListener("pointerleave", () => {
      if (!this.pointer) this.hoverId = null;
    });

    this.canvas.addEventListener("dblclick", (e) => {
      const hit = this._hitTest(e.offsetX, e.offsetY);
      if (hit?.kind === "file") this.hooks.onOpenFileAtLine?.(hit.path, 1);
    });

    this.canvas.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        this._zoomAt(e.offsetX, e.offsetY, this.zoom * (e.deltaY < 0 ? 1.12 : 0.89));
      },
      { passive: false }
    );
  }

  async ensureLoaded() {
    this.resizeCanvas();
    if (!this.loaded) await this.loadGraph();
    if (!this.fitted) this.fitView();
    this.startLoop();
  }

  async loadGraph() {
    try {
      const resp = await fetch("/api/map/graph?max_files=500");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      this._buildTree(await resp.json());
      const files = Array.from(this.nodes.values()).filter((n) => n.kind === "file").length;
      this.elStats.textContent = `${files} file${files === 1 ? "" : "s"} · ${this.imports.length} imports`;
      this.loaded = true;
      this.computeLayout(true);
    } catch (err) {
      this.elStats.textContent = `Couldn't load the map: ${err.message}`;
    }
  }

  /* The server sends top folders only, so the folder levels come from the file paths. */
  _buildTree(data) {
    this.nodes.clear();
    this.open.clear();
    const add = (id, kind, label, path, parent, extra = {}) => {
      const node = { id, kind, label, path, parent, children: [], files: 0, links: 0, ...extra };
      this.nodes.set(id, node);
      if (parent) this.nodes.get(parent).children.push(id);
      return node;
    };
    const src = data.nodes || [];
    add("root", "root", src.find((n) => n.kind === "root")?.label || "Project", ".", null);
    src.filter((n) => n.kind === "file").forEach((f) => {
      const parts = f.path.split("/");
      let parent = "root";
      for (let i = 1; i < parts.length; i++) {
        const id = `dir:${parts.slice(0, i).join("/")}`;
        if (!this.nodes.has(id)) add(id, "dir", parts[i - 1], parts.slice(0, i).join("/"), parent);
        parent = id;
      }
      add(f.id, "file", f.label, f.path, parent, { symbols: f.ast_symbols || [], lines: f.line_count || 0 });
      for (let p = parent; p; p = this.nodes.get(p).parent) this.nodes.get(p).files += 1;
    });

    // A folder that only holds one folder is shown as "src/cmdai".
    Array.from(this.nodes.values()).forEach((n) => {
      if (n.kind !== "dir" || !this.nodes.has(n.id)) return;
      while (n.children.length === 1 && this.nodes.get(n.children[0]).kind === "dir") {
        const only = this.nodes.get(n.children[0]);
        n.label += `/${only.label}`;
        n.path = only.path;
        n.children = only.children;
        n.children.forEach((c) => (this.nodes.get(c).parent = n.id));
        this.nodes.delete(only.id);
      }
    });
    this.nodes.forEach((n) =>
      n.children.sort((a, b) => {
        const x = this.nodes.get(a);
        const y = this.nodes.get(b);
        return (x.kind === "file") - (y.kind === "file") || x.label.localeCompare(y.label);
      })
    );

    this.imports = (data.edges || []).filter((e) => e.kind === "import" && e.source !== e.target && this.nodes.has(e.source) && this.nodes.has(e.target));
    this.imports.forEach((e) => {
      this.nodes.get(e.source).links += 1;
      this.nodes.get(e.target).links += 1;
    });
    this.open.add("root");
  }

  _matches(node) {
    return !this.filterText || node.path.toLowerCase().includes(this.filterText);
  }

  toggleFolder(id) {
    const before = this.positions.get(id)?.ty;
    if (this.open.has(id)) this.open.delete(id);
    else this.open.add(id);
    this.computeLayout();
    // Keep the clicked folder under the pointer while the rest moves.
    const after = this.positions.get(id)?.ty;
    if (before !== undefined && after !== undefined) {
      const shift = after - before;
      this.positions.forEach((p) => (p.y += shift));
      this.camY -= shift * this.zoom;
    }
  }

  computeLayout(snap = false) {
    if (!this.nodes.size) return;
    const targets = this.isTree ? this._treeTargets() : this._graphTargets();
    this.visible = Array.from(targets.keys());
    targets.forEach((t, id) => {
      const cur = this.positions.get(id);
      if (snap) this.positions.set(id, { x: t.x, y: t.y, tx: t.x, ty: t.y });
      else if (cur) Object.assign(cur, { tx: t.x, ty: t.y });
      else {
        const from = this.positions.get(this.nodes.get(id).parent) || t;
        this.positions.set(id, { x: from.x, y: from.y, tx: t.x, ty: t.y });
      }
      this.velocities.set(id, { vx: 0, vy: 0 });
    });
    Array.from(this.positions.keys()).forEach((id) => {
      if (!targets.has(id)) this.positions.delete(id);
    });
  }

  _treeTargets() {
    const targets = new Map();
    const shown = new Map(); // id -> visible children
    const colW = [];
    const visit = (id, depth) => {
      const n = this.nodes.get(id);
      const kids = this.filterText || this.open.has(id) ? n.children.filter((c) => this._hasMatch(c)) : [];
      shown.set(id, kids);
      colW[depth] = Math.max(colW[depth] || 0, this._pillWidth(n));
      kids.forEach((c) => visit(c, depth + 1));
    };
    visit("root", 0);

    const colX = [0];
    colW.forEach((w, i) => (colX[i + 1] = colX[i] + w + COL_GAP));
    let y = 0;
    const place = (id, depth) => {
      const kids = shown.get(id);
      let cy;
      if (!kids.length) {
        cy = y;
        y += ROW;
      } else {
        const ys = kids.map((c) => place(c, depth + 1));
        cy = (ys[0] + ys[ys.length - 1]) / 2;
        y += 8;
      }
      targets.set(id, { x: colX[depth], y: cy });
      return cy;
    };
    place("root", 0);
    return targets;
  }

  _hasMatch(id) {
    const n = this.nodes.get(id);
    if (!this.filterText) return true;
    return n.kind === "file" ? this._matches(n) : n.children.some((c) => this._hasMatch(c));
  }

  /* Each folder gets a slice of the circle as wide as its share of the files. */
  _graphTargets() {
    const targets = new Map([["root", { x: 0, y: 0 }]]);
    const walk = (id, from, to, depth) => {
      const n = this.nodes.get(id);
      const weight = (c) => Math.max(1, this.nodes.get(c).files);
      const total = n.children.reduce((s, c) => s + weight(c), 0);
      let a = from;
      n.children.forEach((c, i) => {
        const span = ((to - from) * weight(c)) / total;
        const mid = a + span / 2;
        const isFile = this.nodes.get(c).kind === "file";
        const r = depth * 170 + (isFile ? (i % 3) * 42 : 0);
        targets.set(c, { x: Math.cos(mid) * r, y: Math.sin(mid) * r });
        walk(c, a, a + span, depth + 1);
        a += span;
      });
    };
    walk("root", -Math.PI / 2, Math.PI * 1.5, 1);
    return targets;
  }

  fitView() {
    const w = this.canvas.clientWidth;
    const h = this.canvas.clientHeight;
    if (!w || !h || !this.visible.length) return;
    let [minX, maxX, minY, maxY] = [Infinity, -Infinity, Infinity, -Infinity];
    this.visible.forEach((id) => {
      const p = this.positions.get(id);
      minX = Math.min(minX, p.tx);
      maxX = Math.max(maxX, p.tx + (this.isTree ? this._pillWidth(this.nodes.get(id)) : 0));
      minY = Math.min(minY, p.ty);
      maxY = Math.max(maxY, p.ty);
    });
    const scale = Math.min((w - 56) / Math.max(1, maxX - minX), (h - 72) / Math.max(1, maxY - minY + PILL_H));
    // A tree never shrinks below a readable size; a taller one is panned instead.
    this.zoom = this.isTree ? Math.max(0.75, Math.min(1.1, scale)) : Math.max(0.15, Math.min(1.2, scale));
    const fits = (maxX - minX) * this.zoom <= w - 56;
    this.camX = this.isTree && !fits ? 28 - minX * this.zoom : w / 2 - ((minX + maxX) / 2) * this.zoom;
    this.camY = h / 2 - ((minY + maxY) / 2) * this.zoom;
    this.fitted = true;
  }

  setZoom(val) {
    this._zoomAt(this.canvas.clientWidth / 2, this.canvas.clientHeight / 2, val);
  }

  _zoomAt(px, py, val) {
    const next = Math.max(0.15, Math.min(2.6, val));
    this.camX = px - ((px - this.camX) / this.zoom) * next;
    this.camY = py - ((py - this.camY) / this.zoom) * next;
    this.zoom = next;
  }

  centerOnNode(id) {
    const p = this.positions.get(id);
    if (!p) return;
    const off = this.isTree ? this._pillWidth(this.nodes.get(id)) / 2 : 0;
    this.camX = this.canvas.clientWidth / 2 - (p.tx + off) * this.zoom;
    this.camY = this.canvas.clientHeight / 2 - p.ty * this.zoom;
  }

  clearSelection() {
    this.selectedId = null;
    this.elPanel.classList.add("hidden");
    this.resizeCanvas();
  }

  selectNode(id, center = false) {
    const node = this.nodes.get(id);
    if (!node) return;
    this.selectedId = id;
    if (center && this.isTree) {
      for (let p = node.parent; p; p = this.nodes.get(p).parent) this.open.add(p);
      if (!this._matches(node)) {
        this.filterText = "";
        this.elSearch.value = "";
      }
      this.computeLayout();
    }

    const isFile = node.kind === "file";
    this.elInspTitle.textContent = node.label;
    this.elInspPath.textContent = isFile ? `${node.path} · ${node.lines} lines` : `${node.files} file${node.files === 1 ? "" : "s"}`;
    this.elPanel.querySelector(".inspector-actions").classList.toggle("hidden", !isFile);

    const jump = (ids) =>
      ids
        .map((i) => this.nodes.get(i))
        .map((n) => `<button type="button" class="insp-chip-btn" data-jump-node="${this._esc(n.id)}" title="${this._esc(n.path)}"><span>${this._esc(n.label)}</span></button>`);
    const sections = [
      ["Imports", jump(this.imports.filter((e) => e.source === id).map((e) => e.target))],
      ["Imported by", jump(this.imports.filter((e) => e.target === id).map((e) => e.source))],
      ["Symbols", (node.symbols || []).map((s) => `<button type="button" class="insp-chip-btn" data-open-line="${Number(s.start_line) || 1}"><span>${this._esc(s.name)}</span><i>${Number(s.start_line) || 1}</i></button>`)],
    ].filter(([, rows]) => rows.length);
    this.elInspBody.innerHTML = sections.length
      ? sections.map(([title, rows]) => `<section><h4>${title} <i>${rows.length}</i></h4>${rows.join("")}</section>`).join("")
      : isFile
        ? `<p>No imports or symbols found in this file.</p>`
        : "";
    this.elInspBody.querySelectorAll("[data-jump-node]").forEach((b) => b.addEventListener("click", () => this.selectNode(b.dataset.jumpNode, true)));
    this.elInspBody.querySelectorAll("[data-open-line]").forEach((b) => b.addEventListener("click", () => this.hooks.onOpenFileAtLine?.(node.path, Number(b.dataset.openLine))));

    this.elPanel.classList.remove("hidden");
    this.resizeCanvas();
    // The panel takes the lower part of the pane, so bring the node back if it is now covered.
    const p = this.positions.get(id);
    const sy = p ? p.ty * this.zoom + this.camY : 0;
    if (center) this.centerOnNode(id);
    else if (sy > this.canvas.clientHeight - 30) this.camY -= sy - this.canvas.clientHeight + 60;
  }

  resizeCanvas() {
    const box = this.canvas.parentElement?.getBoundingClientRect();
    if (!box?.width || !box.height) return;
    const dpr = window.devicePixelRatio || 1;
    this.canvas.width = Math.floor(box.width * dpr);
    this.canvas.height = Math.floor(box.height * dpr);
    if (this.loaded) this.draw();
  }

  startLoop() {
    if (this.animFrame) return;
    const tick = () => {
      if (!this.canvas.offsetParent) {
        this.animFrame = null; // pane closed; ensureLoaded starts it again
        return;
      }
      this._step();
      this.draw();
      this.animFrame = requestAnimationFrame(tick);
    };
    this.animFrame = requestAnimationFrame(tick);
  }

  _step() {
    if (this.layoutMode !== "force" || this.heat < 0.01) {
      this.positions.forEach((p, id) => {
        if (this.pointer?.moved && id === this.pointer.nodeId && !this.isTree) return;
        p.x += (p.tx - p.x) * 0.2;
        p.y += (p.ty - p.y) * 0.2;
      });
      return;
    }
    const ids = this.visible;
    for (let i = 0; i < ids.length; i++) {
      const a = this.positions.get(ids[i]);
      const va = this.velocities.get(ids[i]);
      for (let j = i + 1; j < ids.length; j++) {
        const b = this.positions.get(ids[j]);
        const dx = b.x - a.x || 0.1;
        const dy = b.y - a.y || 0.1;
        const d2 = Math.max(200, dx * dx + dy * dy);
        if (d2 > 160000) continue;
        const f = 900 / d2;
        const vb = this.velocities.get(ids[j]);
        va.vx -= dx * f * 0.05;
        va.vy -= dy * f * 0.05;
        vb.vx += dx * f * 0.05;
        vb.vy += dy * f * 0.05;
      }
    }
    const pull = (s, t, ideal, k) => {
      const a = this.positions.get(s);
      const b = this.positions.get(t);
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d = Math.hypot(dx, dy) || 1;
      const f = ((d - ideal) / d) * k;
      const va = this.velocities.get(s);
      const vb = this.velocities.get(t);
      va.vx += dx * f;
      va.vy += dy * f;
      vb.vx -= dx * f;
      vb.vy -= dy * f;
    };
    ids.forEach((id) => {
      const parent = this.nodes.get(id).parent;
      if (parent) pull(parent, id, 70, 0.03);
    });
    this.imports.forEach((e) => pull(e.source, e.target, 140, 0.002));
    ids.forEach((id) => {
      const p = this.positions.get(id);
      const v = this.velocities.get(id);
      v.vx *= 0.82;
      v.vy *= 0.82;
      if (id !== "root" && !(this.pointer?.moved && id === this.pointer.nodeId)) {
        p.x += v.vx * this.heat;
        p.y += v.vy * this.heat;
      }
      p.tx = p.x;
      p.ty = p.y;
    });
    this.heat *= 0.994; // settles instead of drifting forever
  }

  _palette() {
    const theme = document.documentElement.dataset.theme;
    if (this._colors?.theme === theme) return this._colors;
    const css = getComputedStyle(document.documentElement);
    const v = (name) => css.getPropertyValue(name).trim();
    this._colors = {
      theme,
      bg: v("--bg-stage"),
      card: v("--bg-card"),
      hover: v("--bg-hover"),
      line: v("--border-strong"),
      text: v("--text-primary"),
      dim: v("--text-secondary"),
      muted: v("--text-muted"),
      accent: v("--accent-blue"),
      soft: v("--accent-blue-soft"),
    };
    return this._colors;
  }

  draw() {
    const ctx = this.ctx;
    const dpr = window.devicePixelRatio || 1;
    const c = this._palette();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    ctx.setTransform(dpr * this.zoom, 0, 0, dpr * this.zoom, dpr * this.camX, dpr * this.camY);
    ctx.textBaseline = "middle";
    if (this.isTree) this._drawTree(ctx, c);
    else this._drawGraph(ctx, c);
  }

  /* An import whose file sits in a closed folder is drawn to that folder. */
  _shownAs(id) {
    let cur = id;
    while (cur && !this.positions.has(cur)) cur = this.nodes.get(cur).parent;
    return cur;
  }

  _focusId() {
    const hover = this.nodes.get(this.hoverId);
    return hover?.kind === "file" ? this.hoverId : this.selectedId;
  }

  _drawTree(ctx, c) {
    ctx.lineWidth = 1.2;
    ctx.strokeStyle = c.line;
    this.visible.forEach((id) => {
      const n = this.nodes.get(id);
      const from = this.positions.get(n.parent);
      if (!from) return;
      const to = this.positions.get(id);
      const x1 = from.x + this._pillWidth(this.nodes.get(n.parent));
      const x2 = to.x;
      const mid = (x1 + x2) / 2;
      ctx.beginPath();
      ctx.moveTo(x1, from.y);
      ctx.bezierCurveTo(mid, from.y, mid, to.y, x2, to.y);
      ctx.stroke();
    });

    const focus = this._focusId();
    const drawn = new Set();
    this.imports.forEach((e) => {
      const active = focus && (e.source === focus || e.target === focus);
      if (!active && !this.showImports) return;
      const s = this._shownAs(e.source);
      const t = this._shownAs(e.target);
      const key = `${s}>${t}`;
      if (!s || !t || s === t || (!active && drawn.has(key))) return;
      drawn.add(key);
      const a = this.positions.get(s);
      const b = this.positions.get(t);
      const x1 = a.x + this._pillWidth(this.nodes.get(s)) + 4;
      const x2 = b.x + this._pillWidth(this.nodes.get(t)) + 4;
      const bend = Math.max(x1, x2) + 28 + Math.min(110, Math.abs(a.y - b.y) * 0.22);
      ctx.strokeStyle = active ? c.accent : c.muted;
      ctx.globalAlpha = active ? 0.9 : 0.25;
      ctx.lineWidth = active ? 1.6 : 1;
      ctx.beginPath();
      ctx.moveTo(x1, a.y);
      ctx.bezierCurveTo(bend, a.y, bend, b.y, x2, b.y);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(x2, b.y);
      ctx.lineTo(x2 + 6, b.y - 3.5);
      ctx.lineTo(x2 + 6, b.y + 3.5);
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fill();
      ctx.globalAlpha = 1;
    });
    this.visible.forEach((id) => this._drawPill(ctx, c, id)); // last, so no line crosses a label
  }

  _drawPill(ctx, c, id) {
    const n = this.nodes.get(id);
    const p = this.positions.get(id);
    const w = this._pillWidth(n);
    const isFile = n.kind === "file";
    const selected = id === this.selectedId;
    const hovered = id === this.hoverId;

    ctx.beginPath();
    ctx.roundRect(p.x, p.y - PILL_H / 2, w, PILL_H, 8);
    ctx.fillStyle = c.bg; // hides the connector behind translucent fills
    ctx.fill();
    if (selected || hovered || !isFile) {
      ctx.fillStyle = selected ? c.soft : hovered ? c.hover : c.card;
      ctx.fill();
    }
    if (selected || !isFile) {
      ctx.strokeStyle = selected ? c.accent : c.line;
      ctx.lineWidth = 1;
      ctx.stroke();
    }

    ctx.font = this._font(n);
    ctx.fillStyle = selected || !isFile || hovered ? c.text : c.dim;
    ctx.fillText(this._label(n), p.x + 10, p.y + 0.5);
    if (!isFile) {
      ctx.font = `400 11.5px ${FONT}`;
      ctx.fillStyle = c.muted;
      ctx.textAlign = "right";
      ctx.fillText(String(n.files), p.x + w - 10, p.y + 0.5);
      ctx.textAlign = "left";
    }
  }

  _drawGraph(ctx, c) {
    const focus = this._focusId();
    const near = new Set(focus ? [focus] : []);
    this.imports.forEach((e) => {
      if (e.source === focus) near.add(e.target);
      if (e.target === focus) near.add(e.source);
    });
    const line = (s, t, color, alpha, width) => {
      const a = this.positions.get(s);
      const b = this.positions.get(t);
      ctx.strokeStyle = color;
      ctx.globalAlpha = alpha;
      ctx.lineWidth = width / this.zoom;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
    };
    this.visible.forEach((id) => {
      const parent = this.nodes.get(id).parent;
      if (parent) line(parent, id, c.line, 0.9, 1);
    });
    this.imports.forEach((e) => {
      const active = focus && (e.source === focus || e.target === focus);
      if (active) line(e.source, e.target, c.accent, 0.9, 1.5);
      else if (this.showImports) line(e.source, e.target, c.accent, 0.16, 1);
    });

    this.visible.forEach((id) => {
      const n = this.nodes.get(id);
      const p = this.positions.get(id);
      const isFile = n.kind === "file";
      const lit = near.has(id);
      ctx.globalAlpha = (isFile && !this._matches(n)) || (focus && isFile && !lit) ? 0.25 : 1;
      ctx.beginPath();
      ctx.arc(p.x, p.y, this._radius(n), 0, Math.PI * 2);
      ctx.fillStyle = id === this.selectedId || (lit && isFile) ? c.accent : isFile ? c.muted : c.text;
      ctx.fill();
      // Labels keep their size on screen; files get one only when there is room or a reason.
      const asked = lit || id === this.hoverId || (this.filterText && isFile && this._matches(n));
      if (isFile && !asked && this.zoom < 1.15) return;
      const size = (isFile ? 11.5 : 12.5) / this.zoom;
      ctx.font = `${isFile ? 400 : 600} ${size}px ${FONT}`;
      ctx.textAlign = "center";
      ctx.lineWidth = 4 / this.zoom;
      ctx.lineJoin = "round";
      ctx.strokeStyle = c.bg;
      const ly = p.y + this._radius(n) + size * 0.95;
      ctx.strokeText(n.label, p.x, ly);
      ctx.fillStyle = isFile && !asked ? c.dim : c.text;
      ctx.fillText(n.label, p.x, ly);
      ctx.textAlign = "left";
    });
    ctx.globalAlpha = 1;
  }

  _radius(n) {
    if (n.kind === "root") return 13;
    if (n.kind === "dir") return 9;
    return 4 + Math.min(6, Math.sqrt(n.links));
  }

  _label(n) {
    return n.label.length > 34 ? `${n.label.slice(0, 33)}…` : n.label;
  }

  _font(n) {
    return `${n.kind === "file" ? 400 : 600} 13px ${FONT}`;
  }

  _pillWidth(n) {
    if (!n.width) {
      this.ctx.font = this._font(n);
      n.width = Math.ceil(this.ctx.measureText(this._label(n)).width) + 20;
      if (n.kind !== "file") {
        this.ctx.font = `400 11.5px ${FONT}`;
        n.width += Math.ceil(this.ctx.measureText(String(n.files)).width) + 10;
      }
    }
    return n.width;
  }

  _hitTest(sx, sy) {
    const x = (sx - this.camX) / this.zoom;
    const y = (sy - this.camY) / this.zoom;
    for (let i = this.visible.length - 1; i >= 0; i--) {
      const n = this.nodes.get(this.visible[i]);
      const p = this.positions.get(n.id);
      if (this.isTree) {
        if (x >= p.x && x <= p.x + this._pillWidth(n) && Math.abs(y - p.y) <= PILL_H / 2) return n;
      } else if (Math.hypot(x - p.x, y - p.y) <= Math.max(this._radius(n), 9 / this.zoom)) return n;
    }
    return null;
  }

  _esc(str) {
    return String(str).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
}
