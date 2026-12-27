/* The Automations page of the CMDAI CODE web UI.
   The web UI loads this file from the installed automations and hands over its own helpers. */

const HELP = {
  prompt: "Say in your own words what the agent should do.",
  date: "The day it runs.",
  weekday: "It runs on this day every week.",
  day: "It runs on this day every month.",
  every: "The time between two runs.",
  time: "The time it starts.",
  workdir: "The folder with the project it works on.",
  branch: "Every run starts from its newest files.",
  model: "The AI that does the work.",
  notify: "Windows shows you a message when it finishes.",
};

const ICON_BACK = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 6l-6 6l6 6"/></svg>`;
const ICON_GITHUB = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 19c-4.3 1.4-4.3-2.5-6-3m12 5v-3.500c0-1 .1-1.4-.5-2c2.8-.3 5.5-1.4 5.5-6a4.6 4.6 0 0 0-1.3-3.200a4.2 4.2 0 0 0-.1-3.200s-1.1-.3-3.5 1.300a12.3 12.3 0 0 0-6.2 0C6.5 2.8 5.4 3.1 5.4 3.100a4.2 4.2 0 0 0-.1 3.200A4.6 4.6 0 0 0 4 9.500c0 4.6 2.7 5.7 5.5 6c-.6.6-.6 1.2-.5 2V21"/></svg>`;
const ICON_OUT = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 7h9v9M17 7L7 17"/></svg>`;
const ICON_NEXT = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6l-6 6"/></svg>`;

const ICONS = {
  edit: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20h4l10.5 -10.5a2.8 2.8 0 1 0 -4 -4l-10.5 10.5v4"/><path d="M13.5 6.5l4 4"/></svg>`,
  pause: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 6v12"/><path d="M15 6v12"/></svg>`,
  run: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 4v16l13 -8z"/></svg>`,
  stop: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 7h10v10h-10z"/></svg>`,
  improve: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 4l1.8 5.2l5.2 1.8l-5.2 1.8l-1.8 5.2l-1.8 -5.2l-5.2 -1.8l5.2 -1.8z"/><path d="M18 15l.8 2.2l2.2 .8l-2.2 .8l-.8 2.2l-.8 -2.2l-2.2 -.8l2.2 -.8z"/></svg>`,
  chat: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6a2 2 0 0 1 2 -2h12a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-7l-5 4v-4a2 2 0 0 1 -2 -2z"/><path d="M8 9h8"/><path d="M8 12h5"/></svg>`,
  calendar: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7a2 2 0 0 1 2 -2h12a2 2 0 0 1 2 2v11a2 2 0 0 1 -2 2h-12a2 2 0 0 1 -2 -2z"/><path d="M16 3v4"/><path d="M8 3v4"/><path d="M4 11h16"/></svg>`,
  clock: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 18 0a9 9 0 0 0 -18 0"/><path d="M12 7v5l3 3"/></svg>`,
};

export function start(app) {
  const { host, toast, formatMd } = app;
  const esc = (text) => app.escapeHtml(text).replace(/"/g, "&quot;");
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

  let shown = 0; // grows with every page, so late answers of an old page are dropped
  let timer = 0;
  let choices = null;
  let unfinished = null; // a new automation left before it was created

  async function ask(action, data = {}) {
    const r = await fetch(`/api/automations/do/${action}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    }).catch(() => null);
    const answer = await r?.json().catch(() => null);
    if (!r?.ok) {
      const detail = answer?.detail;
      throw new Error(typeof detail === "string" ? detail : r ? "Something went wrong. Try again." : "CMDAI CODE does not answer. Is it still running?");
    }
    return answer;
  }

  /** Do one thing for a button: no second click meanwhile, and a message when it fails. */
  async function busy(button, label, work) {
    const before = button?.innerHTML;
    if (button) button.disabled = true;
    if (label) button.textContent = label;
    try {
      return await work();
    } catch (err) {
      toast(err.message, "error");
      return undefined;
    } finally {
      if (button) button.disabled = false;
      if (label && button.textContent === label) button.innerHTML = before;
    }
  }

  function page(html) {
    clearInterval(timer);
    host.innerHTML = html;
    host.closest(".mx-scroll").scrollTo(0, 0);
    return ++shown;
  }

  /** Run now and then again while this page is open and visible. */
  function every(seconds, work) {
    const mine = shown;
    timer = setInterval(() => {
      if (mine !== shown || !host.isConnected) return clearInterval(timer);
      if (!document.hidden && host.offsetParent) work();
    }, seconds * 1000);
  }

  const on = (name, handler, root = host) => root.querySelector(`[data-au="${name}"]`)?.addEventListener("click", (e) => handler(e.currentTarget));
  const back = (label) => `<button type="button" class="pj-back" data-au="back">${ICON_BACK}${esc(label)}</button>`;

  /** A question in a window. Resolves with the pressed key, or "" when closed. */
  function dialog(title, body, buttons, ready) {
    return new Promise((resolve) => {
      const before = document.activeElement;
      const overlay = document.createElement("div");
      overlay.className = "modal-overlay";
      overlay.innerHTML = `
        <div class="np-dialog au-dialog animate-pop" role="dialog" aria-modal="true" aria-label="${esc(title)}">
          <div class="np-head"><h2>${esc(title)}</h2></div>
          <div class="au-dialog-body">${body}</div>
          <div class="au-dialog-foot">${buttons.map((b) => `<button type="button" class="ed-action-btn ${b.look || ""}" data-key="${b.key}">${esc(b.label)}</button>`).join("")}</div>
        </div>`;
      const close = (key) => {
        document.removeEventListener("keydown", keys, true);
        overlay.remove();
        before?.focus?.();
        resolve(key);
      };
      const keys = (e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          close("");
        } else if (e.key === "Tab") {
          const all = [...overlay.querySelectorAll("button, input, summary")].filter((el) => el.offsetParent);
          const edge = e.shiftKey ? all[0] : all[all.length - 1];
          if (document.activeElement === edge || !overlay.contains(document.activeElement)) {
            e.preventDefault();
            (e.shiftKey ? all[all.length - 1] : all[0])?.focus();
          }
        }
      };
      overlay.addEventListener("pointerdown", (e) => e.target === overlay && close(""));
      overlay.querySelectorAll("[data-key]").forEach((b) => b.addEventListener("click", () => close(b.dataset.key)));
      document.addEventListener("keydown", keys, true);
      document.body.appendChild(overlay);
      ready?.(overlay, close);
      (overlay.querySelector("[autofocus]") || overlay.querySelector("[data-key]"))?.focus();
    });
  }

  function span(total) {
    const d = Math.floor(total / 86400);
    const h = Math.floor(total / 3600) % 24;
    const m = Math.floor(total / 60) % 60;
    const s = Math.floor(total) % 60;
    if (d) return `${plural(d, "day")} ${h} h ${m} min`;
    if (h) return `${h} h ${m} min ${s} s`;
    return m ? `${m} min ${s} s` : `${s} s`;
  }

  /** The time left until the next start, or how long ago the only one was. */
  function countdown(a, now) {
    if (a.next_run_at) return a.next_run_at > now ? `in ${span(a.next_run_at - now)}` : "starts in a moment";
    return a.once_at && now > a.once_at ? `${span(now - a.once_at)} ago` : "";
  }

  // The page may be open on a phone whose clock differs.
  const clock = (serverNow) => {
    const ahead = serverNow - Date.now() / 1000;
    return () => Date.now() / 1000 + ahead;
  };

  /* ---------------------------------------------------------------- list */

  async function showList() {
    const mine = page(`
      <div class="pj-top"><h1 class="mx-title">Automations</h1><button type="button" class="ed-action-btn primary" data-au="new">New automation</button></div>
      <p class="mx-sub">Tasks the agent does for you on schedule.</p>
      <div class="au-list"></div>`);
    on("new", () => app.openView("new"));
    const list = host.querySelector(".au-list");
    let last = "";
    const draw = async () => {
      let data;
      try {
        data = await ask("list");
      } catch (err) {
        if (mine === shown && !last) list.innerHTML = `<div class="mx-empty">${esc(err.message)}</div>`;
        return;
      }
      if (mine !== shown) return;
      const now = clock(data.now);
      const rows = data.items.map((a) => {
        const state = { running: `Running ${app.formatElapsed(Math.max(0, Math.floor(now() - a.started_at)))}`, review: "Changes to review" }[a.state] || a.outlook;
        return `<button type="button" class="au-row" data-id="${esc(a.id)}"><span><b>${esc(a.name)}</b><small>${esc([a.when, a.last].filter(Boolean).join(" · "))}</small></span><i>${esc(state)}</i>${ICON_NEXT}</button>`;
      }).join("");
      const html = rows ? `<div class="ag-card-group">${rows}</div>` : `<div class="ag-card-group"><div class="mx-empty">No automations yet. Create one, for example: update the packages every week and run the tests.</div></div>`;
      if (html !== last) {
        const focused = document.activeElement?.dataset?.id;
        list.innerHTML = last = html;
        list.querySelectorAll("[data-id]").forEach((row) => {
          row.addEventListener("click", () => app.openView("show", row.dataset.id));
          if (row.dataset.id === focused) row.focus();
        });
      }
    };
    await draw();
    if (mine === shown) every(3, draw);
  }

  /* -------------------------------------------------------- one automation */

  async function showOne(id) {
    const mine = page(`${back("Automations")}<div class="au-one"></div>`);
    on("back", () => app.openView());
    const box = host.querySelector(".au-one");
    let data = null;
    let now = null;
    let last = "";

    const tick = () => {
      const left = box.querySelector(".au-left");
      if (left) left.textContent = countdown(data, now());
      const run = box.querySelector(".au-running");
      if (run && data.running) run.textContent = `Running ${app.formatElapsed(Math.max(0, Math.floor(now() - data.running.started_at)))}`;
    };

    const act = (name, body, message) => async (button) => {
      const done = await busy(button, "", () => ask(name, { id, ...body }));
      if (done && message) toast(message, "ok");
      await load();
    };

    const draw = () => {
      const a = data;
      const { now: _now, ...rest } = a;
      const text = JSON.stringify(rest);
      if (text === last) return;
      last = text;
      const focused = document.activeElement?.closest?.(".au-one") ? document.activeElement.dataset.au : "";
      const r = a.last;
      const report = r && [r.report || r.outcome, r.changes.length ? `**What changed**\n${r.changes.map((c) => `- ${c}`).join("\n")}` : "", r.tests ? `**Tests**\n${r.tests.split("\n")[0]}` : ""].filter(Boolean).join("\n\n");
      box.innerHTML = `
        <div class="pj-top">
          <h1 class="mx-title">${esc(a.values.name)}</h1>
          <div class="pj-actions">
            <button type="button" class="ed-action-btn" data-au="edit">${ICONS.edit}Edit</button>
            <button type="button" class="ed-action-btn" data-au="${a.enabled ? "pause" : "resume"}" title="${a.enabled ? "It stops starting by itself until you press Resume." : "It starts by itself again at its time."}">${a.enabled ? `${ICONS.pause}Pause` : `${ICONS.run}Resume`}</button>
            ${a.running ? `<button type="button" class="ed-action-btn" data-au="stop" title="Stops after the step it is doing.">${ICONS.stop}Stop</button>` : `<button type="button" class="ed-action-btn primary" data-au="run" title="Starts it right now, without waiting for its time.">${ICONS.run}Run now</button>`}
          </div>
        </div>
        <p class="au-when">${esc(a.when)} <span class="au-left"></span></p>
        ${a.running ? `<p class="mx-sub au-running"></p>` : a.note ? `<p class="mx-sub">${esc(a.note)}${a.note.startsWith("Starts only if") ? ` <button type="button" class="au-link" data-au="settings">Change in Settings</button>` : ""}</p>` : ""}
        ${a.problem ? `<p class="au-problem">${esc(a.problem)}</p>` : ""}
        ${a.waiting ? `<h2 class="mx-h2 mx-h2-gap">Waiting for you</h2><div class="ag-card-group"><button type="button" class="au-row" data-au="view"><span><b>View changes</b><small>Look at them, then decide.</small></span><i>${plural(a.waiting.files, "file")}</i>${ICON_NEXT}</button></div>` : ""}
        ${r ? `<h2 class="mx-h2 mx-h2-gap">Last report</h2><div class="ag-card-group"><div class="au-report assistant-md">${formatMd(report)}</div>${r.pull ? `<a class="au-row au-open" href="${esc(r.pull)}" target="_blank" rel="noopener">${ICON_GITHUB}<span><b>See the pull request</b><small>Look at it and merge it on github.com.</small></span>${ICON_OUT}</a>` : ""}<button type="button" class="au-row au-open" data-au="chat">${ICONS.chat}<span><b>Open chat</b><small>See step by step what the agent did.</small></span>${ICON_NEXT}</button>${/^https:\/\//.test(r.web) ? `<a class="au-row au-open" href="${esc(r.web)}" target="_blank" rel="noopener">${ICON_GITHUB}<span><b>Open on GitHub</b><small>See this run on github.com.</small></span>${ICON_OUT}</a>` : ""}${r.can_undo ? `<div class="au-report-foot">
          <button type="button" class="ed-action-btn" data-au="undo" title="Takes these changes out of your project again.">Undo changes</button></div>` : ""}</div>` : ""}
        ${a.runs.length ? `<h2 class="mx-h2 mx-h2-gap">History</h2><div class="ag-card-group">${a.runs.map((x) => `<div class="au-row"><span><b>${esc(x.when)}</b><small>${esc(x.outcome)}</small></span><i>${esc(x.result)}</i></div>`).join("")}</div>` : ""}
        <button type="button" class="ed-action-btn danger-soft au-wide" data-au="delete">Delete</button>`;
      on("edit", () => app.openView("edit", id), box);
      on("run", act("run"), box);
      on("stop", act("stop", {}, "It stops after the step it is doing."), box);
      on("pause", act("pause"), box);
      on("resume", act("resume"), box);
      on("view", () => app.openView("changes", a.waiting.id), box);
      on("chat", (button) => openChat(r.id, button), box);
      on("settings", () => app.openSettings(), box);
      on("undo", act("undo", { id: r?.id }, "Undone. Your project is as it was before."), box);
      on("delete", async (button) => {
        const sure = await dialog("Delete this automation?", `<p>${esc(a.values.name)} and its results will be deleted. Your project stays as it is.${a.waiting ? " The changes still waiting for you are lost." : ""}</p>`,
          [{ key: "", label: "Cancel" }, { key: "yes", label: "Delete", look: "danger-soft" }]);
        if (sure !== "yes") return;
        if (await busy(button, "Deleting...", () => ask("delete", { id }))) app.openView();
      }, box);
      if (focused) box.querySelector(`[data-au="${focused}"]`)?.focus();
    };

    const load = async () => {
      try {
        const fresh = await ask("show", { id });
        if (mine !== shown) return;
        data = fresh;
        now = clock(data.now);
        draw();
        tick();
      } catch (err) {
        if (mine === shown && !data) box.innerHTML = `<div class="mx-empty">${esc(err.message)}</div>`;
      }
    };
    await load();
    if (mine !== shown || !data) return;
    let count = 0;
    every(1, () => {
      tick();
      if (++count % 3 === 0) load();
    });
  }

  /* ------------------------------------------------------------- the form */

  async function showForm(id) {
    const isNew = !id;
    const mine = page(`${back(isNew ? "Automations" : "Back")}<div class="mx-empty">Loading...</div>`);
    const leave = () => (isNew ? app.openView() : app.openView("show", id));
    on("back", leave);
    let saved = null;
    try {
      choices = await ask("choices");
      if (!isNew) saved = (await ask("show", { id })).values;
    } catch (err) {
      if (mine === shown) host.querySelector(".mx-empty").textContent = err.message;
      return;
    }
    if (mine !== shown) return;
    const c = choices;
    const now = app.current();
    const v = structuredClone(saved || unfinished || {
      name: "", prompt: "", ...now, workdir: same(now.workdir, c.home) ? "" : now.workdir, model: now.provider === "orchestrator" ? "" : now.model, access: "full", apply: "ask", notify: true, where: "local", when: c.when,
    });
    if (isNew) unfinished = v; // still here after a look at another page

    const row = (key, title, help, control) => `<div class="ag-card-row" data-row="${key}"><div><div class="ag-row-title">${title}</div><div class="ag-row-desc">${esc(help)}</div></div>${control}</div>`;
    const pick = (key, options, value, label) => `<select data-set="${key}" aria-label="${esc(label)}">${Object.entries(options).map(([k, text]) => `<option value="${esc(k)}"${String(value) === k ? " selected" : ""}>${esc(text)}</option>`).join("")}</select>`;
    const note = (key, value) => c.notes[key]?.[value] || "";

    host.innerHTML = `
      ${back(isNew ? "Automations" : saved.name)}
      <h1 class="mx-title">${isNew ? "New automation" : "Edit automation"}</h1>
      <form class="au-form" novalidate>
        <label class="mx-h2" for="au-name">Name</label>
        <input id="au-name" class="glass-input" maxlength="60" autocomplete="off" placeholder="For example: Weekly app update" />
        <label class="mx-h2" for="au-prompt">What should it do</label>
        <div class="au-prompt"><textarea id="au-prompt" rows="5" placeholder="For example: Update the packages, run the tests and fix what breaks" aria-describedby="au-prompt-help"></textarea>
          <div class="au-improve"><small id="au-prompt-help">${HELP.prompt}</small><button type="button" class="ed-action-btn hidden" data-au="original">Use my text again</button><button type="button" class="ed-action-btn" data-au="improve" title="Makes the text and the name clearer for the agent.">${ICONS.improve}Improve with CMDAI CODE</button></div></div>
        <h2 class="mx-h2">When should it run</h2>
        <div class="ag-card-group" data-part="when"></div>
        <h2 class="mx-h2">Settings</h2>
        <div class="ag-card-group" data-part="how"></div>
        <p class="au-problem hidden" role="alert"></p>
        <button type="submit" class="ed-action-btn primary au-wide">${isNew ? "Create automation" : "Save"}</button>
      </form>`;
    on("back", leave);
    const form = host.querySelector("form");
    const name = form.querySelector("#au-name");
    const prompt = form.querySelector("#au-prompt");
    const complain = (text = "") => {
      const p = form.querySelector(".au-problem");
      p.textContent = text;
      p.classList.toggle("hidden", !text);
    };
    name.value = v.name;
    prompt.value = v.prompt;
    name.addEventListener("input", () => (v.name = name.value));
    prompt.addEventListener("input", () => {
      v.prompt = prompt.value;
      complain();
    });

    const drawWhen = () => {
      const w = v.when;
      const repeats = { ...c.repeat, ...(c.old_repeat[w.repeat] ? { [w.repeat]: c.old_repeat[w.repeat] } : {}) };
      const days = Object.fromEntries(Array.from({ length: 31 }, (_, i) => [i + 1, String(i + 1)]));
      const rows = [row("repeat", "How often", note("repeat", w.repeat), pick("repeat", repeats, w.repeat, "How often"))];
      if (w.repeat === "once") rows.push(row("date", "Date", HELP.date, `<button type="button" class="sel-btn" data-pick="date" aria-haspopup="dialog"><span>${esc(dayName(w.date))}</span>${ICONS.calendar}</button>`));
      if (w.repeat === "weekly") rows.push(row("weekday", "Day of the week", HELP.weekday, pick("weekday", c.week, w.days[0], "Day of the week")));
      if (w.repeat === "days") rows.push(row("days", "Days of the week", "It runs on these days every week.", `<span class="au-days">${Object.entries(c.week).map(([k, text]) => `<button type="button" class="ed-action-btn${w.days.includes(k) ? " primary" : ""}" data-day="${k}" aria-pressed="${w.days.includes(k)}">${esc(text.slice(0, 3))}</button>`).join("")}</span>`));
      if (w.repeat === "monthly") rows.push(row("day", "Day of the month", HELP.day, pick("day", days, w.day, "Day of the month")));
      if (w.repeat === "interval") rows.push(row("every", "Every", HELP.every, pick("every", { [w.every]: w.every, ...c.every }, w.every, "Every")));
      if (!["manual", "interval", "cron"].includes(w.repeat)) rows.push(row("time", "Time", HELP.time, `<button type="button" class="sel-btn" data-pick="time" aria-haspopup="dialog"><span>${esc(w.time)}</span>${ICONS.clock}</button>`));
      fill("when", rows);
      const part = form.querySelector('[data-part="when"]');
      part.querySelector("[data-pick=date]")?.addEventListener("click", (e) => pickDate(e.currentTarget, w.date, (day) => set("date", day)));
      part.querySelector("[data-pick=time]")?.addEventListener("click", (e) => pickTime(e.currentTarget, w.time, (time) => set("time", time)));
    };

    const drawHow = () => {
      const models = app.models();
      const key = (m) => `${m.provider}\n${m.model}`;
      const options = Object.fromEntries(models.map((m) => [key(m), m.name]));
      if (!options[key(v)]) options[key(v)] = v.model ? v.model.split("/").pop() : "The one set in the app";
      const folders = app.projects().filter((p) => p.path && !same(p.path, c.home)).map((p) => ({ name: p.name, path: same(p.path, v.workdir) ? v.workdir : p.path }));
      const repo = repoOf(v.workdir);
      const kind = repo ? "repo" : v.where.startsWith("github") ? "cloud" : "folder";
      if (!repo && !folders.some((p) => p.path === v.workdir)) folders.unshift({ name: v.workdir ? folderName(v.workdir) : "Choose a folder", path: v.workdir });
      const copied = (path) => c.in_cloud.some((p) => same(p, path));
      const there = kind === "cloud" && copied(v.workdir);
      if (kind === "cloud") {
        folders.splice(0, folders.length, ...c.in_cloud.map((path) => ({ name: folderName(path), path: same(path, v.workdir) ? v.workdir : path })));
      }
      const places = repo ? Object.fromEntries(Object.entries(c.where).filter(([k]) => k.startsWith("github:") || k === v.where)) : c.where;
      const rows = [
        row("project", "Project", note("project", kind), `<select data-kind aria-label="Project">${Object.entries(c.project).map(([k, text]) => `<option value="${k}"${k === kind ? " selected" : ""}>${esc(text)}</option>`).join("")}</select>`),
        ...(kind === "cloud" ? [row("from", "Which one", there ? "It is already in your private repository." : c.in_cloud.length ? "A folder from this computer is sent there." : "Nothing is in the cloud yet, so a folder from this computer is sent there.",
          `<select data-from aria-label="Which one"><option value="there"${there ? " selected" : ""}>Already in the cloud</option><option value="new"${there ? "" : " selected"}>New project</option></select>`)] : []),
        repo ? row("workdir", "Repository", "The project it works on.", `<button type="button" class="sel-btn" data-repo-pick aria-haspopup="dialog"><span>${esc(repo.name)}</span></button>`)
          : kind === "cloud" && !there ? row("workdir", "Folder", shownPath(v.workdir) || HELP.workdir, `<button type="button" class="sel-btn" data-new-folder aria-haspopup="dialog"><span>${esc(v.workdir ? folderName(v.workdir) : "Choose a folder")}</span></button>`)
          : row("workdir", "Folder", shownPath(v.workdir) || HELP.workdir, `<select data-folder aria-label="Folder">${folders.map((p) => `<option value="${esc(p.path)}"${p.path === v.workdir ? " selected" : ""}>${esc(p.name)}</option>`).join("")}${there ? "" : `<option value="?">Another folder...</option>`}</select>`),
        ...(repo ? [row("branch", "Branch", HELP.branch, `<select data-branch aria-label="Branch">${[...new Set([repo.branch, ...(branches[repo.name] || [])])].map((b) => `<option${b === repo.branch ? " selected" : ""}>${esc(b)}</option>`).join("")}</select>`)] : []),
        row("where", "Where it runs", repo && v.where !== "local" ? "Also works with this computer off." : note("where", v.where.split(":")[0]), pick("where", places, v.where, "Where it runs")),
        row("model", "AI model", HELP.model, pick("model", options, key(v), "AI model")),
        row("access", "What it may do", note("access", v.access), pick("access", c.access, v.access, "What it may do")),
      ];
      if (v.access !== "read" && !repo) rows.push(row("apply", "When it finishes", note("apply", v.apply), pick("apply", c.apply, v.apply, "When it finishes")));
      if (c.explorer) rows.push(row("notify", "Tell me when it is done", HELP.notify, `<input type="checkbox" class="toggle-check" data-set="notify"${v.notify ? " checked" : ""} aria-label="Tell me when it is done" />`));
      fill("how", rows);
      if (repo && !branches[repo.name]) {
        branches[repo.name] = [repo.branch];
        ask("branches", { project: v.workdir, account: v.where.split(":")[1] || "" }).then((found) => {
          branches[repo.name] = found.branches;
          if (mine === shown && repoOf(v.workdir)?.name === repo.name) drawHow();
        }, (err) => {
          delete branches[repo.name];
          if (mine === shown) complain(err.message);
        });
      }
      form.querySelector("[data-branch]")?.addEventListener("change", (e) => {
        complain();
        v.workdir = repoUrl(repo.name, e.target.value);
        drawHow();
      });
      const take = (project) => {
        v.workdir = project;
        if (mine === shown) drawHow();
      };
      const pickRepo = () => chooseRepo().then((found) => {
        if (!found || mine !== shown) return;
        c.where[`github:${found.account}`] ||= `GitHub (${found.account})`;
        v.where = `github:${found.account}`;
        take(repoUrl(found.name, found.branch));
      }, (err) => mine === shown && complain(err.message));
      form.querySelector("[data-repo-pick]")?.addEventListener("click", () => {
        complain();
        pickRepo();
      });
      form.querySelector("[data-kind]").addEventListener("change", (e) => {
        complain();
        const picked = e.target.value;
        if (picked === "repo") {
          drawHow(); // shows the project that is still set
          return pickRepo();
        }
        if (repo) v.workdir = folders[0]?.path || "";
        if (picked === "cloud") v.where = v.where.startsWith("github") ? v.where : Object.keys(c.where).find((k) => k.startsWith("github:")) || "github";
        else if (v.where.startsWith("github")) v.where = "local";
        drawHow();
      });
      form.querySelector("[data-new-folder]")?.addEventListener("click", () => {
        complain();
        pickFolder(v.workdir, take);
      });
      form.querySelector("[data-from]")?.addEventListener("change", (e) => {
        complain();
        if (e.target.value === "new") {
          drawHow(); // stays as it is until a folder is chosen
          return pickFolder("", take);
        }
        if (c.in_cloud.length) return take(c.in_cloud[0]);
        drawHow();
        complain("There is no project in the cloud yet. Choose New project.");
      });
      form.querySelector("[data-folder]")?.addEventListener("change", (e) => {
        complain();
        if (e.target.value !== "?") return take(e.target.value);
        drawHow(); // shows the folder that is still set
        pickFolder(v.workdir, take);
      });
    };

    const fill = (part, rows) => {
      const box = form.querySelector(`[data-part="${part}"]`);
      const focused = box.contains(document.activeElement) ? document.activeElement.closest("[data-row]")?.dataset.row : "";
      box.innerHTML = rows.join("");
      box.querySelectorAll("select").forEach(app.enhanceSelect);
      box.querySelectorAll("[data-set]").forEach((el) => el.addEventListener("change", () => set(el.dataset.set, el.type === "checkbox" ? el.checked : el.value)));
      box.querySelectorAll("[data-day]").forEach((b) => b.addEventListener("click", () => {
        const days = v.when.days.includes(b.dataset.day) ? v.when.days.filter((d) => d !== b.dataset.day) : [...v.when.days, b.dataset.day];
        if (!days.length) return complain("Choose at least one day.");
        complain();
        v.when.days = days;
        drawWhen();
      }));
      if (focused) box.querySelector(`[data-row="${focused}"]`)?.querySelector("button, input")?.focus();
    };

    const set = (key, value) => {
      complain();
      if (key === "weekday") v.when.days = [value];
      else if (key === "day") v.when.day = Number(value);
      else if (key in v.when) {
        if (!value) return; // a date or time not typed to the end
        v.when[key] = value;
        if (key === "repeat" && value === "weekly") v.when.days = v.when.days.slice(0, 1);
      } else if (key === "model") [v.provider, v.model] = value.split("\n");
      else v[key] = value;
      // Not the field being typed in: redrawing it would lose the cursor.
      if (key === "repeat") drawWhen();
      else if (["where", "access", "apply"].includes(key)) drawHow();
    };
    drawWhen();
    drawHow();
    if (isNew && !v.name) name.focus();

    let mineBefore = null;
    const putTexts = (texts) => {
      name.value = v.name = texts.name;
      prompt.value = v.prompt = texts.prompt;
    };
    on("improve", async (button) => {
      complain();
      const before = { name: name.value, prompt: prompt.value };
      if (!before.prompt.trim()) {
        prompt.focus();
        return complain("First write what it should do, in your own words.");
      }
      const better = await busy(button, "Improving...", () => ask("improve", { ...before, workdir: v.workdir, provider: v.provider, model: v.model }));
      if (!better || mine !== shown) return;
      if (name.value !== before.name || prompt.value !== before.prompt) return toast("You changed the text meanwhile, so it stayed as you wrote it.");
      mineBefore = before;
      putTexts(better);
      form.querySelector("[data-au=original]").classList.remove("hidden");
    }, form);
    on("original", (button) => {
      putTexts(mineBefore);
      button.classList.add("hidden");
      form.querySelector("[data-au=improve]").focus();
    }, form);

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      complain();
      const button = form.querySelector("[type=submit]");
      if (button.disabled) return;
      button.disabled = true;
      try {
        const done = await ask(isNew ? "create" : "save", { ...v, id });
        if (isNew) unfinished = null;
        if (v.where !== "local" && (v.where !== saved?.where || v.workdir !== saved?.workdir)) await moveTo(done.id, v.where);
        if (mine === shown) app.openView("show", done.id);
      } catch (err) {
        complain(err.message);
        if (!prompt.value.trim()) prompt.focus();
      }
      button.disabled = false;
    });
  }

  /** The File Explorer. From another device, or where there is none, the folder window of the page. */
  async function pickFolder(start, take) {
    const here = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
    if (!choices.explorer || !here) return app.pickFolder(start, take);
    toast("Choose the folder in the Explorer window.");
    const reply = await fetch("/api/fs/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ start }) }).catch(() => null);
    if (!reply?.ok) return app.pickFolder(start, take);
    const { folder } = await reply.json();
    if (folder) take(folder);
  }

  const branches = {}; // of the repositories looked at, by name
  const repoUrl = (name, branch) => `https://github.com/${name}/tree/${branch}`;
  /** The repository and its branch, when the project is not a folder. */
  const repoOf = (path) => {
    const found = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/tree\/(.+)$/.exec(path || "");
    return found && { name: found[1], branch: found[2] };
  };
  const folderName = (path) => path.split(/[\\/]/).filter(Boolean).pop() || path;
  const shownPath = (path) => (/^[a-z]:/i.test(path) ? path.replace(/\//g, "\\") : path);
  const same = (a, b) => [a, b].map((p) => shownPath(p || "").replace(/[\\/]+$/, "").toLowerCase()).reduce((x, y) => x === y);

  /* ----------------------------------------------------- calendar and clock */

  const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  const two = (n) => String(n).padStart(2, "0");
  const iso = (d) => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
  const day = (text) => new Date(`${text}T12:00:00`);
  const dayName = (text) => {
    const d = day(text);
    return isNaN(d) ? "Choose a date" : `${DAYS[(d.getDay() + 6) % 7]}, ${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
  };

  /** A small window under a button. Closes with Esc or a click elsewhere. */
  function popover(button, look, label, build) {
    const box = document.createElement("div");
    box.className = `sel-menu ${look}`;
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", label);
    const close = () => {
      if (!box.isConnected) return;
      const inside = box.contains(document.activeElement);
      box.remove();
      button.setAttribute("aria-expanded", "false");
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("keydown", keys, true);
      document.removeEventListener("scroll", scrolled, true);
      window.removeEventListener("resize", close);
      if (inside) button.focus();
    };
    const outside = (e) => {
      if (box.contains(e.target)) return;
      close();
      // The click on the button itself would open it again.
      if (button.contains(e.target)) button.addEventListener("click", (c) => c.stopImmediatePropagation(), { once: true, capture: true });
    };
    const scrolled = (e) => box.contains(e.target) || close();
    const keys = (e) => {
      if (e.key !== "Escape" && e.key !== "Tab") return;
      if (e.key === "Tab" && box.contains(document.activeElement)) {
        const all = [...box.querySelectorAll("button:not(:disabled):not([tabindex='-1']), input")];
        const next = all[all.indexOf(document.activeElement) + (e.shiftKey ? -1 : 1)];
        if (next) return;
      }
      e.preventDefault();
      e.stopPropagation();
      close();
    };
    document.body.appendChild(box);
    build(box, close);
    const r = button.getBoundingClientRect();
    const up = window.innerHeight - r.bottom - 14 < box.offsetHeight && r.top > window.innerHeight - r.bottom;
    box.style.left = `${Math.max(8, Math.min(r.right - box.offsetWidth, window.innerWidth - box.offsetWidth - 8))}px`;
    if (up) box.style.bottom = `${window.innerHeight - r.top + 5}px`;
    else box.style.top = `${r.bottom + 5}px`;
    box.style.maxHeight = `${(up ? r.top : window.innerHeight - r.bottom) - 14}px`;
    button.setAttribute("aria-expanded", "true");
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", keys, true);
    document.addEventListener("scroll", scrolled, true);
    window.addEventListener("resize", close);
  }

  function pickDate(button, value, change) {
    popover(button, "au-calendar", "Choose a date", (box, close) => {
      const today = iso(new Date());
      let at = day(value < today || isNaN(day(value)) ? today : value);
      const move = (date, focus) => {
        at = iso(date) < today ? day(today) : date;
        draw(focus);
      };
      const month = (step) => {
        const last = new Date(at.getFullYear(), at.getMonth() + step + 1, 0, 12);
        return new Date(last.getFullYear(), last.getMonth(), Math.min(at.getDate(), last.getDate()), 12);
      };
      const draw = (focus) => {
        const y = at.getFullYear();
        const m = at.getMonth();
        const blank = (new Date(y, m, 1).getDay() + 6) % 7;
        const cells = Array.from({ length: new Date(y, m + 1, 0).getDate() }, (_, i) => {
          const text = `${y}-${two(m + 1)}-${two(i + 1)}`;
          const look = [text === value && "on", text === today && "today"].filter(Boolean).join(" ");
          return `<button type="button" class="${look}" data-day="${text}" aria-label="${dayName(text)}"${text === value ? ` aria-current="date"` : ""} tabindex="${text === iso(at) ? 0 : -1}"${text < today ? " disabled" : ""}>${i + 1}</button>`;
        }).join("");
        const first = iso(at).slice(0, 7) <= today.slice(0, 7);
        box.innerHTML = `
          <div class="au-month"><button type="button" data-step="-1" aria-label="Previous month"${first ? " disabled" : ""}>${ICON_BACK}</button><b aria-live="polite">${MONTHS[m]} ${y}</b><button type="button" data-step="1" aria-label="Next month">${ICON_NEXT}</button></div>
          <div class="au-week">${DAYS.map((d) => `<span>${d.slice(0, 2)}</span>`).join("")}</div>
          <div class="au-month-days">${"<i></i>".repeat(blank)}${cells}</div>`;
        box.querySelectorAll("[data-step]").forEach((b) => b.addEventListener("click", () => {
          move(month(Number(b.dataset.step)));
          (box.querySelector(`[data-step="${b.dataset.step}"]:not(:disabled)`) || box.querySelector("[tabindex='0']")).focus();
        }));
        if (focus) box.querySelector("[tabindex='0']").focus();
      };
      box.addEventListener("click", (e) => {
        const picked = e.target.closest("[data-day]")?.dataset.day;
        if (!picked) return;
        button.firstElementChild.textContent = dayName(picked);
        change(picked);
        value = picked;
        close();
      });
      box.addEventListener("keydown", (e) => {
        const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
        const page = { PageUp: -1, PageDown: 1 }[e.key];
        if (!page && (!step || !e.target.dataset.day)) return;
        e.preventDefault();
        move(page ? month(page) : new Date(at.getFullYear(), at.getMonth(), at.getDate() + step, 12), true);
      });
      draw();
      requestAnimationFrame(() => box.querySelector("[tabindex='0']")?.focus({ preventScroll: true }));
    });
  }

  function pickTime(button, value, change) {
    popover(button, "au-clock", "Choose the time", (box, close) => {
      const list = (part, count, step) => `<div class="au-hours" data-part="${part}" role="group" aria-label="${part === "h" ? "Hour" : "Minute"}">${Array.from({ length: count }, (_, i) => `<button type="button" tabindex="-1" data-n="${two(i * step)}">${two(i * step)}</button>`).join("")}</div>`;
      box.innerHTML = `<input class="glass-input" value="${esc(value)}" maxlength="5" inputmode="numeric" autocomplete="off" aria-label="Time, for example 09:30" /><div class="au-clock-heads"><span>Hour</span><span>Minute</span></div><div class="au-clock-lists">${list("h", 24, 1)}${list("m", 12, 5)}</div>`;
      const input = box.querySelector("input");
      const show = (scroll) => {
        const now = value.split(":");
        box.querySelectorAll(".au-hours").forEach((l, i) => l.querySelectorAll("button").forEach((b) => {
          b.classList.toggle("on", b.dataset.n === now[i]);
          if (scroll && b.dataset.n === now[i]) l.scrollTop = b.offsetTop - l.offsetTop - 66;
        }));
      };
      const set = (time) => {
        value = time;
        button.firstElementChild.textContent = time;
        change(time);
      };
      input.addEventListener("input", () => {
        const typed = /^(\d{1,2}):?(\d{2})$/.exec(input.value.trim());
        const fine = typed && typed[1] < 24 && typed[2] < 60;
        input.classList.toggle("bad", !fine && input.value.length > 4);
        if (!fine) return;
        set(`${two(Number(typed[1]))}:${typed[2]}`);
        show(true);
      });
      input.addEventListener("keydown", (e) => {
        if (e.key !== "Enter") return;
        e.preventDefault();
        close();
      });
      box.addEventListener("click", (e) => {
        const picked = e.target.closest("[data-n]");
        if (!picked) return;
        const part = picked.parentElement.dataset.part;
        const [h, m] = value.split(":");
        set(part === "h" ? `${picked.dataset.n}:${m}` : `${h}:${picked.dataset.n}`);
        input.value = value;
        input.classList.remove("bad");
        show();
        if (part === "m") close();
      });
      requestAnimationFrame(() => {
        show(true);
        input.focus({ preventScroll: true });
        input.select();
      });
    });
  }

  /* -------------------------------------------------------------- GitHub */

  /** The project folder with its files inside, folders first. */
  function fileTree(name, files) {
    const root = { dirs: new Map(), files: [] };
    for (const path of files) {
      const parts = path.split("/");
      const file = parts.pop();
      let at = root;
      for (const part of parts) {
        if (!at.dirs.has(part)) at.dirs.set(part, { dirs: new Map(), files: [] });
        at = at.dirs.get(part);
      }
      at.files.push(file);
    }
    const folder = (title, node) => `<div class="au-folder"><b>${FOLDER}${esc(title)}</b><div>${
      [...node.dirs].map(([n, d]) => folder(n, d)).join("")}${node.files.map((f) => `<div>${esc(f)}</div>`).join("")}</div></div>`;
    return folder(name, root);
  }

  const FOLDER = `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M3 6a1 1 0 0 1 1-1h5l2 3h9a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1Z"/></svg>`;

  /** Connect if needed, show every file that would leave the computer, and send only after a yes. */
  async function moveTo(id, place) {
    const own = place.startsWith("server");
    const stays = () => toast("It stays where it was. You can change that in Edit.");
    try {
      if (!place.includes(":")) {
        const account = own ? await connectServer() : await connectGithub(choices.new_token);
        if (!account) return stays();
        place = `${place}:${account}`;
      }
      const { values } = await ask("show", { id });
      toast(repoOf(values.workdir) ? "Checking the repository..." : "Checking the files...");
      const plan = await ask("preview", { id, place });
      if (plan.project) {
        const agreed = await dialog("Work on this repository?", `
          <p><b>${esc(plan.project)}</b></p>
          <p>Every run takes the newest files from there${plan.private ? ", with a key that can only read this one repository" : ""}. The agent works on a copy. Its changes go there as a pull request, and only when you say so.</p>
          <p>Your ${esc(plan.provider)} API key is stored in ${esc(plan.repo)} as an encrypted secret, and the agent can use it. A separate key only for this is safest.</p>`,
          [{ key: "", label: "Cancel" }, { key: "send", label: "Yes, work on it", look: "primary" }]);
        if (agreed !== "send") return toast("It cannot start yet. Open Edit to choose again.");
        toast("Setting it up on GitHub...");
        await ask("send", { id, place, workdir: plan.workdir });
        return toast("Ready. It now runs there, also when this computer is off.", "ok");
      }
      const list = (files) => `<div class="au-files">${fileTree(plan.folder, files)}</div>`;
      const yes = await dialog(`Send this project to ${own ? "your server" : "GitHub"}?`, `
        <p>The folder <b>${esc(plan.folder)}</b> (${plural(plan.count, "file")}, ${plan.bytes < 104858 ? `${Math.ceil(plan.bytes / 1024)} KB` : `${(plan.bytes / 1048576).toFixed(1)} MB`}) goes to ${esc(plan.repo)}${own ? "" : ", visible only to you"}. Your ${esc(plan.provider)} API key is stored there ${own ? "in a file only that user can read" : "as an encrypted secret"}, and the agent can use it. A separate key only for this is safest.</p>
        <details open><summary>Files that are sent <span>${plan.count}</span></summary>${list(plan.files)}${plan.count > plan.files.length ? `<p>and ${plan.count - plan.files.length} more</p>` : ""}</details>
        ${plan.skipped.length ? `<details><summary>Files that stay here <span>keys, passwords, very large files</span></summary>${list(plan.skipped)}</details>` : ""}`,
        [{ key: "", label: "Cancel" }, { key: "send", label: "Send", look: "primary" }]);
      if (yes !== "send") return stays();
      toast("Sending the files...");
      await ask("send", { id, place, workdir: plan.workdir });
      toast("Ready. It now runs there, also when this computer is off.", "ok");
    } catch (err) {
      toast(err.message, "error");
      stays();
    }
  }

  /** One of the user's repositories, or null. Without an account it connects one first. */
  async function chooseRepo() {
    toast("Looking up your repositories...");
    let { accounts, repos } = await ask("repos");
    if (!accounts) {
      if (!(await connectGithub(choices.new_token))) return null;
      ({ repos } = await ask("repos"));
    }
    if (!repos.length) throw new Error("This account has no repository that an automation could work on.");
    let picked = null;
    await dialog("Choose a repository", `<input type="search" class="glass-input" placeholder="Search" aria-label="Search" autocomplete="off" spellcheck="false" autofocus />
      <div class="au-repos" role="group" aria-label="Repositories"></div>`, [{ key: "", label: "Cancel" }], (overlay, close) => {
      const input = overlay.querySelector("input");
      const list = overlay.querySelector(".au-repos");
      const draw = () => {
        const found = repos.filter((r) => r.name.toLowerCase().includes(input.value.trim().toLowerCase()));
        list.innerHTML = found.map((r) => `<button type="button" class="au-row" data-repo="${esc(r.name)}"><span><b>${esc(r.name)}</b></span><i>${r.private ? "Private" : "Public"}</i></button>`).join("") || `<div class="mx-empty">Nothing found</div>`;
      };
      const take = (button) => {
        if (!button) return;
        picked = repos.find((r) => r.name === button.dataset.repo);
        close("yes");
      };
      input.addEventListener("input", draw);
      input.addEventListener("keydown", (e) => {
        if (e.key !== "Enter") return;
        e.preventDefault();
        take(list.querySelector("[data-repo]"));
      });
      list.addEventListener("click", (e) => take(e.target.closest("[data-repo]")));
      draw();
    });
    return picked;
  }

  const ABOUT_GITHUB = `<details><summary>What happens then</summary><p>CMDAI CODE creates one private repository on your account, cmdai-code-cloud, for all your automations. GitHub has no narrower permission for this, so the login could also reach your other repositories. CMDAI CODE does not use them, and the login is stored only on this computer.</p></details>`;

  /** Let this computer in to the user's server. Gives its address, or "" when nothing was connected. */
  async function connectServer() {
    const { line } = await ask("server-key");
    let address = "";
    const key = await dialog("Connect your server", `
      <ol class="au-steps">
        <li>Open the terminal of your server or other computer. It needs Linux or macOS, with SSH, Python 3.10, Git and cron.</li>
        <li>Paste this line there and press <b>Enter</b>. It lets this computer in without a password.</li>
        <li>Write below the user name you have there and the address of the server.</li>
      </ol>
      <div class="au-line"><code>${esc(line)}</code><button type="button" class="ed-action-btn" data-copy>Copy</button></div>
      <div class="au-two"><label class="np-field"><span>User name on the server</span><input type="text" class="glass-input" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="ubuntu" /></label>
      <label class="np-field"><span>Server address</span><input type="text" class="glass-input" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="192.168.1.20" /></label></div>
      <details><summary>What happens then</summary><p>CMDAI CODE puts everything in one folder there, ~/.cmdai-automations, and adds one line to cron that looks every minute whether something should start. The agent works there with the rights of that user, so a separate user only for this is safest. If the server does not use port 22, add the port to the address: 192.168.1.20:2222.</p></details>`,
      [{ key: "", label: "Cancel" }, { key: "yes", label: "Connect", look: "primary" }],
      (overlay, close) => {
        const go = overlay.querySelector("[data-key=yes]");
        const [user, server] = overlay.querySelectorAll("input");
        const copy = overlay.querySelector("[data-copy]");
        copy.addEventListener("click", () => navigator.clipboard.writeText(line).then(() => (copy.textContent = "Copied"), () => toast("Select the line and copy it yourself.", "error")));
        go.disabled = true;
        for (const input of [user, server]) {
          input.addEventListener("input", () => {
            address = `${user.value.trim()}@${server.value.trim()}`;
            go.disabled = !user.value.trim() || !server.value.trim();
          });
          input.addEventListener("keydown", (e) => e.key === "Enter" && !go.disabled && close("yes"));
        }
      });
    if (key !== "yes") return "";
    toast("Preparing the server. This can take a minute...");
    const done = await ask("server-connect", { address });
    toast(`Connected to ${done.address}.`, "ok");
    return done.address;
  }

  async function removeServer({ address, automations }) {
    const move = automations.length > 0;
    const yes = await dialog(`Disconnect ${address}?`, `<p>${move ? `${plural(automations.length, "automation")} will come back to this computer: ${esc(automations.join(", "))}. ` : ""}The folder ~/.cmdai-automations and the line in cron are removed from the server.</p>`,
      [{ key: "", label: "Cancel" }, { key: "yes", label: "Disconnect", look: "danger-soft" }]);
    if (yes !== "yes") return;
    try {
      await ask("server-disconnect", { address, move });
    } catch (err) {
      const force = await dialog("The server could not be told", `<p>${esc(err.message)}</p><p>You can disconnect anyway. Automations that are there then keep running until you delete the folder ~/.cmdai-automations on the server.</p>`,
        [{ key: "", label: "Cancel" }, { key: "yes", label: "Disconnect anyway", look: "danger-soft" }]);
      if (force !== "yes") return;
      await ask("server-disconnect", { address, move, force: true });
    }
    toast("Disconnected.", "ok");
  }

  /** Everyone signs in to their own account. Gives its name, or "" when nothing was connected. */
  async function connectGithub(newToken) {
    let token = "";
    const key = await dialog("Connect your GitHub account", `
      <ol class="au-steps">
        <li><a href="${esc(newToken)}" target="_blank" rel="noopener">Open GitHub</a> and sign in to your account.</li>
        <li>The permissions are already selected. Under <b>Expiration</b> choose how long it should work.</li>
        <li>Press <b>Generate token</b> at the bottom, copy the token and paste it here.</li>
      </ol>
      <label class="np-field"><span>Access token</span><input type="password" class="glass-input" autocomplete="off" spellcheck="false" placeholder="ghp_..." /></label>${ABOUT_GITHUB}`,
      [{ key: "", label: "Cancel" }, { key: "yes", label: "Connect", look: "primary" }],
      (overlay, close) => {
        const go = overlay.querySelector("[data-key=yes]");
        const input = overlay.querySelector("input");
        go.disabled = true;
        input.addEventListener("input", () => {
          token = input.value.trim();
          go.disabled = !token;
        });
        input.addEventListener("keydown", (e) => e.key === "Enter" && token && close("yes"));
      });
    if (key !== "yes") return "";
    toast("Connecting...");
    const { repo } = await ask("connect", { token });
    toast(`Connected. Automations will use ${repo}.`, "ok");
    return repo.split("/")[0];
  }

  /** Its automations come back to this computer first. */
  async function signOut(account) {
    const { login, repo, automations } = account;
    if (automations.length) {
      const yes = await dialog(`Sign out of ${login}?`, `<p>${plural(automations.length, "automation")} will come back to this computer: ${esc(automations.join(", "))}.</p>`,
        [{ key: "", label: "Cancel" }, { key: "yes", label: "Sign out", look: "primary" }]);
      if (!yes) return;
    }
    try {
      await ask("disconnect", { login, move: true });
    } catch (err) {
      const yes = await dialog("GitHub could not be told", `<p>${esc(err.message)}</p><p>You can sign out anyway. The automations then keep running on GitHub until you delete the repository ${esc(repo)} there.</p>`,
        [{ key: "", label: "Cancel" }, { key: "yes", label: "Sign out anyway", look: "danger-soft" }]);
      if (!yes) return;
      await ask("disconnect", { login, move: true, force: true });
    }
    toast(`Signed out of ${login}.`, "ok");
  }

  /* ------------------------------------------------------ changes and chat */

  async function showChanges(runId) {
    const mine = page(`${back("Back")}<div class="mx-empty">Loading...</div>`);
    on("back", () => app.openView());
    let run;
    try {
      run = await ask("changes", { id: runId });
    } catch (err) {
      if (mine === shown) host.querySelector(".mx-empty").textContent = err.message;
      return;
    }
    if (mine !== shown) return;
    const leave = () => app.openView("show", run.automation);
    const buttons = !run.waiting ? "" : run.conflicts.length
      ? `<button type="button" class="ed-action-btn danger-soft" data-au="reject">Reject</button><button type="button" class="ed-action-btn" data-au="theirs">Save, use the agent's lines</button><button type="button" class="ed-action-btn primary" data-au="mine">Save, keep my lines</button>`
      : `<button type="button" class="ed-action-btn danger-soft" data-au="reject">Reject</button><button type="button" class="ed-action-btn primary" data-au="save">${run.repo ? "Open pull request" : "Save to my project"}</button>`;
    const words = { A: "New", D: "Deleted" };
    host.innerHTML = `
      ${back(run.name)}
      <div class="pj-top au-sticky"><h1 class="mx-title">Changes</h1><div class="pj-actions">${buttons}</div></div>
      ${run.conflicts.length && run.waiting ? `<p class="au-problem">You also changed the same lines in ${esc(run.conflicts.slice(0, 3).join(", "))}. Choose whose lines to keep.</p>` : run.waiting ? "" : `<p class="mx-sub">${esc(run.outcome)}.</p>`}
      ${run.files.map((f, i) => {
        const cut = f.path.lastIndexOf("/");
        return `<div class="review-file${i < 5 ? " open" : ""}"><div class="review-file-head"><button type="button" class="review-file-toggle" aria-expanded="${i < 5}" title="${esc(f.path)}">${ICON_NEXT}<span class="review-file-name">${esc(f.path.slice(cut + 1))} <i>${esc(cut > 0 ? f.path.slice(0, cut) : "")}</i></span><span class="review-file-stat">${esc(words[f.status] || "")} <b>+${f.added}</b><s>-${f.removed}</s></span></button></div>
          <div class="review-file-diff">${f.message ? `<div class="mx-empty">${esc(f.message)}</div>` : ""}${f.diff ? app.formatDiffHtml(f.diff) : ""}</div></div>`;
      }).join("") || `<div class="mx-empty">This run changed no files.</div>`}`;
    on("back", leave);
    host.querySelectorAll(".review-file-toggle").forEach((b) => b.addEventListener("click", () => {
      b.setAttribute("aria-expanded", String(b.closest(".review-file").classList.toggle("open")));
    }));
    const save = (conflict) => async (button) => {
      const done = await busy(button, run.repo ? "Opening..." : "", () => ask("apply", { id: runId, conflict }));
      if (!done || mine !== shown) return;
      if (done.conflicts.length) return showChanges(runId);
      toast(run.repo ? "The pull request is open on GitHub." : "Saved to your project.", "ok");
      leave();
    };
    on("save", save(""));
    on("mine", save("mine"));
    on("theirs", save("theirs"));
    on("reject", async (button) => {
      const sure = await dialog("Reject these changes?", "<p>Your project stays as it is.</p>", [{ key: "", label: "Cancel" }, { key: "yes", label: "Reject", look: "danger-soft" }]);
      if (sure === "yes" && (await busy(button, "", () => ask("reject", { id: runId })))) leave();
    });
  }

  /** The whole run in a panel beside the page, like a subagent beside a chat. */
  async function openChat(runId, button) {
    const run = await busy(button, "", () => ask("chat", { id: runId }));
    if (!run) return;
    app.openRunPanel(runId, run.role, app.formatElapsed(Math.round(run.elapsed)), run.goal, run.events);
  }

  /* ------------------------------------------------------------ settings */

  /** The Automations part of the Settings window. */
  async function showSettings(box) {
    let data;
    try {
      data = await ask("part");
    } catch (err) {
      box.innerHTML = `<div class="mx-empty">${esc(err.message)}</div>`;
      return;
    }
    const row = (title, help, control) => `<div class="ag-card-row"><div><div class="ag-row-title">${title}</div><div class="ag-row-desc">${esc(help)}</div></div>${control}</div>`;
    const button = (key, text, look = "") => `<button type="button" class="ed-action-btn ${look}" data-au="${key}">${text}</button>`;
    box.innerHTML = `<div class="au-settings">
      <div class="ag-card-group">
        ${row("Installed", "Open them in the menu on the left.", button("update", "Check for updates"))}
        ${data.background.supported ? row("Start when CMDAI CODE is closed", "Windows looks once a minute whether something should start. The computer must be on.", `<input type="checkbox" class="toggle-check" aria-label="Start when CMDAI CODE is closed"${data.background.on ? " checked" : ""} />`) : ""}
        ${row("Where they are saved", data.folder, data.explorer && ["127.0.0.1", "localhost"].includes(location.hostname) ? button("folder", "Open folder") : "")}
        ${row("Remove", "Takes the automations out of CMDAI CODE. You choose whether to keep the ones you made.", button("remove", "Remove", "danger-soft"))}
      </div>
      <h2 class="mx-h2 mx-h2-gap">GitHub accounts</h2>
      <div class="ag-card-group">
        ${data.accounts.map((a, i) => row(esc(a.login), a.problem || `${a.automations.length ? plural(a.automations.length, "automation") : "No automations"} in ${a.repo}`, `<button type="button" class="ed-action-btn" data-account="${i}">Sign out</button>`)).join("")}
        ${row(data.accounts.length ? "Another account" : "No account yet", "For automations that should run when this computer is off.", button("connect", "Connect"))}
      </div>
      <h2 class="mx-h2 mx-h2-gap">Your servers</h2>
      <div class="ag-card-group">
        ${data.servers.map((s, i) => row(esc(s.address), s.problem || (s.automations.length ? plural(s.automations.length, "automation") : "No automations"), `<button type="button" class="ed-action-btn" data-server="${i}">Disconnect</button>`)).join("")}
        ${row(data.servers.length ? "Another server" : "No server yet", "A rented server or your other computer that stays on.", button("server", "Connect"))}
      </div></div>`;
    const again = () => showSettings(box);
    const call = async (path, body) => {
      const r = await fetch(`/api/automations/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => null);
      const answer = await r?.json().catch(() => null);
      if (!r?.ok) throw new Error(typeof answer?.detail === "string" ? answer.detail : "Something went wrong. Try again.");
      return answer;
    };
    const check = box.querySelector(".toggle-check");
    check?.addEventListener("change", async () => {
      const done = await busy(check, "", () => ask("background", { on: check.checked }));
      check.checked = done ? done.on : !check.checked;
    });
    on("connect", async (b) => {
      await busy(b, "", () => connectGithub(data.new_token));
      again();
    }, box);
    on("server", async (b) => {
      await busy(b, "", connectServer);
      again();
    }, box);
    box.querySelectorAll("[data-server]").forEach((b) => b.addEventListener("click", async () => {
      await busy(b, "", () => removeServer(data.servers[b.dataset.server]));
      again();
    }));
    on("folder", (b) => busy(b, "", () => ask("folder")), box);
    box.querySelectorAll("[data-account]").forEach((b) => b.addEventListener("click", async () => {
      await busy(b, "", () => signOut(data.accounts[b.dataset.account]));
      again();
    }));
    on("update", async (b) => {
      const found = await busy(b, "Checking...", () => call("update", {}));
      if (!found) return;
      if (!found.rev) return toast("You have the newest version.", "ok");
      const yes = await dialog("Install the new version?", "<p>There is a newer version of the automations. The ones you made stay as they are.</p>", [{ key: "", label: "Not now" }, { key: "yes", label: "Install", look: "primary" }]);
      if (yes && (await busy(b, "Installing...", () => call("update", { rev: found.rev })))) toast("Updated. Reload this page to see the new version.", "ok");
    }, box);
    on("remove", async (b) => {
      const how = await dialog("Remove automations?", "<p>This removes them and their start in the background. If you keep the ones you made, they come back when you install automations again. Those on GitHub or a server then keep running there.</p>",
        [{ key: "", label: "Cancel" }, { key: "all", label: "Remove and delete mine", look: "danger-soft" }, { key: "keep", label: "Remove, keep mine", look: "primary" }]);
      if (!how || !(await busy(b, "Removing...", () => call("remove", { everything: how === "all" })))) return;
      toast("Automations were removed.", "ok");
      app.removed();
    }, box);
  }

  /* ----------------------------------------------- what happened meanwhile */

  async function showNews() {
    const { runs } = await ask("news");
    if (!runs.length) return;
    ask("seen", { ids: runs.map((r) => r.id) }).catch(() => {});
    const key = await dialog("While you were away", runs.map((r, i) => `
      <details class="au-news"${i ? "" : " open"}><summary><b>${esc(r.name)}</b><span>${esc(r.when)}, ${esc(r.took)}</span></summary>
        <div class="assistant-md">${formatMd([r.report || r.outcome, r.changes.length ? `**What changed**\n${r.changes.map((c) => `- ${c}`).join("\n")}` : ""].filter(Boolean).join("\n\n"))}</div>
        <p class="mx-sub">${esc(r.outcome)}.</p><button type="button" class="au-row au-open" data-run="${esc(r.id)}">${ICONS.chat}<span><b>Open chat</b><small>See step by step what the agent did.</small></span>${ICON_NEXT}</button></details>`).join(""),
      [{ key: "", label: "Close" }, { key: "all", label: "Open automations", look: "primary" }],
      (overlay, close) => overlay.querySelectorAll("[data-run]").forEach((b) => b.addEventListener("click", () => close(b.dataset.run))));
    if (key === "all") app.openView();
    else if (key) {
      await app.openView("show", runs.find((r) => r.id === key).automation);
      openChat(key);
    }
  }

  // Esc goes back, like in the terminal. Forms stay open, so nothing typed is lost by accident.
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented) return;
    if (document.querySelector(".modal-overlay:not(.hidden):not([style*='display:none']):not([style*='display: none']), .sel-menu")) return;
    if (app.closeRunPanel() || !host.offsetParent || host.querySelector("form")) return;
    host.querySelector("[data-au=back]")?.click();
  });

  return (name, id = "") =>
    ({ list: showList, new: () => showForm(""), edit: () => showForm(id), show: () => showOne(id), changes: () => showChanges(id), settings: () => showSettings(id), news: showNews })[name]();
}
