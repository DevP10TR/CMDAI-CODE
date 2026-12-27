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
  model: "The AI that does the work.",
  notify: "Windows shows you a message when it finishes.",
};

const ICON_BACK = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 6l-6 6l6 6"/></svg>`;
const ICON_NEXT = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6l-6 6"/></svg>`;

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
    const before = button.textContent;
    button.disabled = true;
    if (label) button.textContent = label;
    try {
      return await work();
    } catch (err) {
      toast(err.message, "error");
      return undefined;
    } finally {
      button.disabled = false;
      if (label && button.textContent === label) button.textContent = before;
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
      <div class="au-list"></div>
      <div class="au-background"></div>`);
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
      const box = host.querySelector(".au-background");
      if (data.background.supported && !box.childElementCount) {
        box.innerHTML = `<div class="ag-card-group"><label class="ag-card-row"><div><div class="ag-row-title">Start when CMDAI CODE is closed</div><div class="ag-row-desc">Windows looks once a minute whether something should start. The computer must be on.</div></div><input type="checkbox" class="toggle-check"${data.background.on ? " checked" : ""} /></label></div>`;
        const check = box.querySelector("input");
        check.addEventListener("change", async () => {
          check.disabled = true;
          try {
            check.checked = (await ask("background", { on: check.checked })).on;
          } catch (err) {
            check.checked = !check.checked;
            toast(err.message, "error");
          }
          check.disabled = false;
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
            <button type="button" class="ed-action-btn" data-au="edit">Edit</button>
            <button type="button" class="ed-action-btn" data-au="${a.enabled ? "pause" : "resume"}" title="${a.enabled ? "It stops starting by itself until you press Resume." : "It starts by itself again at its time."}">${a.enabled ? "Pause" : "Resume"}</button>
            ${a.running ? `<button type="button" class="ed-action-btn" data-au="stop" title="Stops after the step it is doing.">Stop</button>` : `<button type="button" class="ed-action-btn primary" data-au="run" title="Starts it right now, without waiting for its time.">Run now</button>`}
          </div>
        </div>
        <p class="au-when">${esc(a.when)} <span class="au-left"></span></p>
        ${a.running ? `<p class="mx-sub au-running"></p>` : a.note ? `<p class="mx-sub">${esc(a.note)}</p>` : ""}
        ${a.problem ? `<p class="au-problem">GitHub: ${esc(a.problem)}</p>` : ""}
        ${a.waiting ? `<h2 class="mx-h2 mx-h2-gap">Waiting for you</h2><div class="ag-card-group"><button type="button" class="au-row" data-au="view"><span><b>View changes</b><small>Look at them, then save or reject.</small></span><i>${plural(a.waiting.files, "file")}</i>${ICON_NEXT}</button></div>` : ""}
        ${r ? `<h2 class="mx-h2 mx-h2-gap">Last report</h2><div class="ag-card-group"><div class="au-report assistant-md">${formatMd(report)}</div><div class="au-report-foot">
          <button type="button" class="ed-action-btn" data-au="chat">Open chat</button>
          ${r.can_undo ? `<button type="button" class="ed-action-btn" data-au="undo" title="Takes these changes out of your project again.">Undo changes</button>` : ""}
          ${/^https:\/\//.test(r.web) ? `<a class="ed-action-btn" href="${esc(r.web)}" target="_blank" rel="noopener">Open on GitHub</a>` : ""}</div></div>` : ""}
        ${a.runs.length ? `<h2 class="mx-h2 mx-h2-gap">History</h2><div class="ag-card-group">${a.runs.map((x) => `<div class="au-row"><span><b>${esc(x.when)}</b><small>${esc(x.outcome)}</small></span><i>${esc(x.result)}</i></div>`).join("")}</div>` : ""}
        <button type="button" class="ed-action-btn danger-soft au-wide" data-au="delete">Delete</button>`;
      on("edit", () => app.openView("edit", id), box);
      on("run", act("run"), box);
      on("stop", act("stop", {}, "It stops after the step it is doing."), box);
      on("pause", act("pause"), box);
      on("resume", act("resume"), box);
      on("view", () => app.openView("changes", a.waiting.id), box);
      on("chat", () => app.openView("chat", r.id), box);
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
      name: "", prompt: "", ...now, model: now.provider === "orchestrator" ? "" : now.model, access: "full", apply: "ask", notify: true, where: "local", when: c.when,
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
        <textarea id="au-prompt" class="glass-input" rows="5" placeholder="For example: Update the packages, run the tests and fix what breaks" aria-describedby="au-prompt-help"></textarea>
        <div class="au-improve"><button type="button" class="ed-action-btn" data-au="improve">Improve with CMDAI CODE</button><button type="button" class="ed-action-btn hidden" data-au="original">Use my text again</button><small id="au-prompt-help">${HELP.prompt}</small></div>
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
      if (w.repeat === "once") rows.push(row("date", "Date", HELP.date, `<input type="date" class="glass-input" data-set="date" value="${esc(w.date)}" aria-label="Date" />`));
      if (w.repeat === "weekly") rows.push(row("weekday", "Day of the week", HELP.weekday, pick("weekday", c.week, w.days[0], "Day of the week")));
      if (w.repeat === "days") rows.push(row("days", "Days of the week", "It runs on these days every week.", `<span class="au-days">${Object.entries(c.week).map(([k, text]) => `<button type="button" class="ed-action-btn${w.days.includes(k) ? " primary" : ""}" data-day="${k}" aria-pressed="${w.days.includes(k)}">${esc(text.slice(0, 3))}</button>`).join("")}</span>`));
      if (w.repeat === "monthly") rows.push(row("day", "Day of the month", HELP.day, pick("day", days, w.day, "Day of the month")));
      if (w.repeat === "interval") rows.push(row("every", "Every", HELP.every, pick("every", { [w.every]: w.every, ...c.every }, w.every, "Every")));
      if (!["manual", "interval", "cron"].includes(w.repeat)) rows.push(row("time", "Time", HELP.time, `<input type="time" class="glass-input" data-set="time" value="${esc(w.time)}" aria-label="Time" />`));
      fill("when", rows);
    };

    const drawHow = () => {
      const models = app.models();
      const key = (m) => `${m.provider}\n${m.model}`;
      const options = Object.fromEntries(models.map((m) => [key(m), m.name]));
      if (!options[key(v)]) options[key(v)] = v.model ? v.model.split("/").pop() : "The one set in the app";
      const rows = [
        row("workdir", "Project folder", v.workdir || HELP.workdir, `<button type="button" class="ed-action-btn au-folder" data-au="folder" aria-label="Choose the project folder"><span>${esc(v.workdir.split(/[\\/]/).filter(Boolean).pop() || "Choose")}</span></button>`),
        row("where", "Where it runs", note("where", v.where), pick("where", c.where, v.where, "Where it runs")),
        row("model", "AI model", HELP.model, pick("model", options, key(v), "AI model")),
        row("access", "What it may do", note("access", v.access), pick("access", c.access, v.access, "What it may do")),
      ];
      if (v.access !== "read") rows.push(row("apply", "When it finishes", note("apply", v.apply), pick("apply", c.apply, v.apply, "When it finishes")));
      if (c.explorer) rows.push(row("notify", "Tell me when it is done", HELP.notify, `<input type="checkbox" class="toggle-check" data-set="notify"${v.notify ? " checked" : ""} aria-label="Tell me when it is done" />`));
      fill("how", rows);
      on("folder", async (button) => {
        const folder = await chooseFolder(button, v.workdir);
        if (folder) {
          v.workdir = folder;
          drawHow();
        }
      }, form);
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
        const wantsGithub = v.where === "github" && saved?.where !== "github";
        if (wantsGithub) await moveToGithub(done.id);
        if (mine === shown) app.openView("show", done.id);
      } catch (err) {
        complain(err.message);
        if (!prompt.value.trim()) prompt.focus();
      }
      button.disabled = false;
    });
  }

  /** The Windows folder window when the browser runs on this computer, else a list. */
  async function chooseFolder(button, current) {
    if (choices.explorer && ["127.0.0.1", "localhost"].includes(location.hostname)) {
      const answer = await busy(button, "", () => {
        toast("Choose the folder in the window that opens.");
        return ask("folder", { start: current });
      });
      if (!answer) return "";
      if (answer.folder !== null) return answer.folder;
    }
    let path = "";
    const picked = await dialog("Project folder", `<div class="pj-path au-path"></div><div class="np-dirs"></div>`, [{ key: "", label: "Cancel" }, { key: "yes", label: "Use this folder", look: "primary" }], async (overlay) => {
      const list = overlay.querySelector(".np-dirs");
      const open = async (target) => {
        const r = await fetch(`/api/fs/dirs?path=${encodeURIComponent(target)}`).catch(() => null);
        const d = await r?.json().catch(() => null);
        if (!r?.ok) return target ? open("") : (list.innerHTML = `<div class="mx-empty">Couldn't open this folder.</div>`);
        path = d.path === "/" && d.dirs.some((x) => /^[A-Z]:\/$/.test(x.path)) ? "" : d.path;
        overlay.querySelector(".au-path").textContent = path || "Choose a drive";
        overlay.querySelector("[data-key=yes]").disabled = !path;
        const rows = [...(d.parent ? [{ name: d.parent === "/" ? "All drives" : "Up one folder", path: d.parent }] : []), ...d.dirs];
        list.replaceChildren(...rows.map((x) => {
          const b = Object.assign(document.createElement("button"), { type: "button", className: "np-dir" });
          b.append(Object.assign(document.createElement("span"), { textContent: x.name }));
          b.addEventListener("click", () => open(x.path));
          return b;
        }));
        list.scrollTop = 0;
      };
      await open(current);
    });
    return picked === "yes" ? path : "";
  }

  /* -------------------------------------------------------------- GitHub */

  /** Connect if needed, show every file that would leave the computer, and send only after a yes. */
  async function moveToGithub(id) {
    const stays = () => toast("It stays on this computer. You can change that in Edit.");
    try {
      if (!choices.github && !(await connectGithub())) return stays();
      toast("Checking the files...");
      const plan = await ask("preview", { id });
      const list = (files) => `<div class="au-files">${files.map((f) => `<div>${esc(f)}</div>`).join("")}</div>`;
      const yes = await dialog("Send this project to GitHub?", `
        <p>${plural(plan.count, "file")}, ${(plan.bytes / 1048576).toFixed(1)} MB, go to ${esc(plan.repo)}, visible only to you. Your ${esc(plan.provider)} API key is stored there as an encrypted secret, and the agent can use it. A separate key only for this is safest.</p>
        <details><summary>Files that are sent</summary>${list(plan.files)}${plan.count > plan.files.length ? `<p>and ${plan.count - plan.files.length} more</p>` : ""}</details>
        ${plan.skipped.length ? `<details><summary>Stays here: keys, passwords or very large files</summary>${list(plan.skipped)}</details>` : ""}`,
        [{ key: "", label: "Cancel" }, { key: "send", label: "Send", look: "primary" }]);
      if (yes !== "send") return stays();
      toast("Sending files to GitHub...");
      await ask("send", { id, workdir: plan.workdir });
      toast("Ready. It now runs on GitHub, also when this computer is off.", "ok");
    } catch (err) {
      toast(err.message, "error");
      stays();
    }
  }

  async function connectGithub() {
    let token = "";
    const how = await dialog("Connect GitHub", `
      <p>CMDAI CODE will create one private repository, CMDAI-Code-Cloud, for all your automations.</p>
      <p>GitHub has no narrower permission for this, so the login could also reach your other repositories. CMDAI CODE does not use them, and the login is stored only on this computer.</p>
      <label class="np-field"><span>Access token, only if you do not want to use your Git login. A classic one with the permissions repo and workflow.</span><input type="password" class="glass-input" autocomplete="off" spellcheck="false" /></label>`,
      [{ key: "", label: "Cancel" }, { key: "yes", label: "Connect", look: "primary" }],
      (overlay) => overlay.querySelector("input").addEventListener("input", (e) => (token = e.target.value.trim())));
    if (how !== "yes") return false;
    toast(token ? "Connecting..." : "Waiting for the GitHub login. A browser window may open on the computer.");
    choices.github = (await ask("connect", { token })).repo;
    toast(`Connected. Automations will use ${choices.github}.`, "ok");
    return true;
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
      : `<button type="button" class="ed-action-btn danger-soft" data-au="reject">Reject</button><button type="button" class="ed-action-btn primary" data-au="save">Save to my project</button>`;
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
      const done = await busy(button, "", () => ask("apply", { id: runId, conflict }));
      if (!done || mine !== shown) return;
      if (done.conflicts.length) return showChanges(runId);
      toast("Saved to your project.", "ok");
      leave();
    };
    on("save", save(""));
    on("mine", save("mine"));
    on("theirs", save("theirs"));
    on("reject", async (button) => {
      const sure = await dialog("Reject these changes?", "<p>They are not saved to your project.</p>", [{ key: "", label: "Cancel" }, { key: "yes", label: "Reject", look: "danger-soft" }]);
      if (sure === "yes" && (await busy(button, "", () => ask("reject", { id: runId })))) leave();
    });
  }

  async function showChat(runId) {
    const mine = page(`${back("Back")}<div class="mx-empty">Loading...</div>`);
    on("back", () => app.openView());
    let run;
    try {
      run = await ask("chat", { id: runId });
    } catch (err) {
      if (mine === shown) host.querySelector(".mx-empty").textContent = err.message;
      return;
    }
    if (mine !== shown) return;
    host.innerHTML = `${back(run.role)}<div class="au-chat"></div><div class="au-task"><div><b>Task</b><span>${app.formatElapsed(Math.round(run.elapsed))}</span></div><p>${esc(run.goal)}</p></div>`;
    on("back", () => app.openView("show", run.automation));
    const card = app.createAssistantTurnCard("", "", false, false, host.querySelector(".au-chat"));
    card.el.querySelector(".turn-head").remove();
    run.events.forEach((ev, i) => {
      if (ev.type === "text") return card.appendToken(`${ev.content}\n\n`);
      const step = { id: `run_${i}`, name: ev.tool, args: ev.target, historical: true };
      const text = String(ev.result?.content || ev.result?.output || ev.result?.error || "");
      card.startTool(step);
      card.finishTool({ ...step, ok: ev.ok, preview: text, result: ev.result || {} });
    });
    card.setDone();
  }

  /* ----------------------------------------------- what happened meanwhile */

  async function showNews() {
    const { runs } = await ask("news");
    if (!runs.length) return;
    ask("seen", { ids: runs.map((r) => r.id) }).catch(() => {});
    const key = await dialog("While you were away", runs.map((r, i) => `
      <details class="au-news"${i ? "" : " open"}><summary><b>${esc(r.name)}</b><span>${esc(r.when)}, ${esc(r.took)}</span></summary>
        <div class="assistant-md">${formatMd([r.report || r.outcome, r.changes.length ? `**What changed**\n${r.changes.map((c) => `- ${c}`).join("\n")}` : ""].filter(Boolean).join("\n\n"))}</div>
        <p class="mx-sub">${esc(r.outcome)}.</p><button type="button" class="ed-action-btn" data-run="${esc(r.id)}">Open chat</button></details>`).join(""),
      [{ key: "", label: "Close" }, { key: "all", label: "Open automations", look: "primary" }],
      (overlay, close) => overlay.querySelectorAll("[data-run]").forEach((b) => b.addEventListener("click", () => close(`run:${b.dataset.run}`))));
    if (key === "all") app.openView();
    else if (key) app.openView("chat", key.slice(4));
  }

  // Esc goes back, like in the terminal. Forms stay open, so nothing typed is lost by accident.
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented || !host.offsetParent || host.querySelector("form")) return;
    if (document.querySelector(".modal-overlay:not(.hidden):not([style*='display:none']):not([style*='display: none']), .sel-menu")) return;
    host.querySelector("[data-au=back]")?.click();
  });

  return (name, id = "") =>
    ({ list: showList, new: () => showForm(""), edit: () => showForm(id), show: () => showOne(id), changes: () => showChanges(id), chat: () => showChat(id), news: showNews })[name]();
}
