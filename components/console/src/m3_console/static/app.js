import { me, queues, workers, tasks, events, logs } from "./data.js";

const STATES = ["waiting", "queued", "leased", "finished", "delivered"];
const byId = Object.fromEntries(tasks.map((t) => [t.id, t]));
const view = document.getElementById("view");

// ---------- themes and preferences ----------

// The themes of the console. Their tokens live in style.css (studio) and themes.css.
export const THEMES = {
  clean:     { label: "Clean",     note: "Crisp white, electric blue, large type." },
  studio:    { label: "Studio",    note: "Neutral; follows the system's light or dark mode." },
  telemetry: { label: "Telemetry", note: "Deep navy, cyan signal, monospace labels." },
  ember:     { label: "Ember",     note: "Charcoal with a coral glow, warm and rounded." },
  neon:      { label: "Neon",      note: "Glass panels on near-black, violet and teal." },
  schematic: { label: "Schematic", note: "Paper and ink, square corners, hard shadows." },
  amber:     { label: "Amber",     note: "Cream paper, honey accents, soft cards." },
};
export const DEFAULT_THEME = "clean";

// A person's preferences. The real console stores them on the server, per user; the mock keeps
// them in this browser under the user's id. index.html reads the same key before the first paint.
const PREFS_KEY = `m3-prefs:${me.id}`;
function loadPrefs() {
  try { return JSON.parse(localStorage.getItem(PREFS_KEY)) || {}; } catch (e) { return {}; }
}
function savePrefs(p) {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(p)); } catch (e) {}
}
const themeId = () => document.documentElement.dataset.theme || DEFAULT_THEME;
function setTheme(id) {
  document.documentElement.dataset.theme = id;
  savePrefs({ ...loadPrefs(), theme: id });
}

// ---------- helpers ----------

const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function ago(iso) {
  if (!iso) return "—";
  const d = Math.round((Date.now() - Date.parse(iso)) / 1000);
  const a = Math.abs(d);
  const txt = a < 60 ? `${a}s` : a < 3600 ? `${Math.floor(a / 60)}m` : `${Math.floor(a / 3600)}h ${Math.floor((a % 3600) / 60)}m`;
  return d >= 0 ? `${txt} ago` : `in ${txt}`;
}

const clock = (iso) => (iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—");
const created = (t) => t.created ?? t.published;

function outcome(t) {
  if (!t.result) return "";
  return t.result.status === "success" ? "ok" : "err";
}

const badge = (t) =>
  `<span class="badge s-${t.state} ${outcome(t)}">${t.state}${t.result?.error ? " · error" : ""}</span>`;

const taskLink = (id) => `<a class="mono" href="#/tasks/${id}">${id}</a>`;
const queueLink = (q) => `<a href="#/tasks?queue=${encodeURIComponent(q)}">${esc(q)}</a>`;

function params() {
  const q = location.hash.split("?")[1] || "";
  return Object.fromEntries(new URLSearchParams(q));
}

function setParams(p) {
  const base = location.hash.split("?")[0] || "#/";
  const q = new URLSearchParams(Object.entries(p).filter(([, v]) => v)).toString();
  location.hash = q ? `${base}?${q}` : base;
}

// A sortable table. Each column has a key, a label, a value to sort by, and a cell. The sort
// lives in the route (?sort=<key>&dir=asc|desc), so a link opens the same order.
function sortable(rows, cols, p, def) {
  const col = cols.find((c) => c.k === p.sort) || cols.find((c) => c.k === def.sort);
  const dir = (p.sort ? p.dir : def.dir) === "desc" ? -1 : 1;
  const cmp = (a, b) => {
    const x = col.get(a), y = col.get(b);
    if (x == null && y == null) return 0;
    if (x == null) return 1; // empty values last, either way
    if (y == null) return -1;
    return (typeof x === "string" ? x.localeCompare(y) : x - y) * dir;
  };
  const sorted = [...rows].sort(cmp);
  const head = cols
    .map((c) => {
      const on = c === col;
      const next = on ? (dir === 1 ? "desc" : "asc") : c.num ? "desc" : "asc";
      return `<th class="${c.num ? "num" : ""}" aria-sort="${on ? (dir === 1 ? "ascending" : "descending") : "none"}">
        <button class="sort ${on ? "on" : ""}" data-sort="${c.k}" data-dir="${next}">${c.label}<span class="arrow">${on ? (dir === 1 ? "▲" : "▼") : "↕"}</span></button></th>`;
    })
    .join("");
  const body = sorted.map((r) => cols.map((c) => `<td class="${c.num ? "num" : ""} ${c.cls?.(r) ?? ""}">${c.cell(r)}</td>`).join(""));
  return { sorted, head, body };
}

function bindSort(p) {
  view.querySelectorAll(".sort").forEach((b) => (b.onclick = () => setParams({ ...p, sort: b.dataset.sort, dir: b.dataset.dir, page: "" })));
}

// A meter: the fill carries the severity, the track is a lighter step of the same colour.
function meter(frac, label) {
  const pct = Math.max(0, Math.min(1, frac)) * 100;
  const level = pct >= 90 ? "crit" : pct >= 70 ? "warn" : "ok";
  return `<span class="meter m-${level}" role="meter" aria-valuenow="${Math.round(pct)}" aria-valuemin="0" aria-valuemax="100">
    <i data-w="${pct}"></i></span><span class="mlabel">${label}</span>`;
}

// ---------- queues ----------

// The figures of one queue. Completed and errors count the results of the last hour: a
// completed task finished with success, an error finished with an error (the deadline included).
const HOUR = 3600 * 1000;
function queueStats(q) {
  const mine = tasks.filter((t) => t.queue === q.name);
  const recent = mine.filter((t) => t.finishedAt && Date.now() - Date.parse(t.finishedAt) <= HOUR);
  return {
    name: q.name,
    queued: mine.filter((t) => t.state === "queued").length,
    running: mine.filter((t) => t.state === "leased").length,
    completed: recent.filter((t) => t.result?.status === "success").length,
    errors: recent.filter((t) => t.result?.status === "error").length,
  };
}

// Clean axis ticks: 0 and steps of 1, 2 or 5 times a power of ten, about four of them.
function ticks(max) {
  if (max <= 0) return [0, 1];
  const raw = max / 4, pow = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * pow).find((v) => v >= raw);
  const out = [];
  for (let v = 0; v <= max + step * 0.001 || out.length < 2; v += step) out.push(v);
  if (out.at(-1) < max) out.push(out.at(-1) + step);
  return out;
}

// A horizontal bar chart of the queued tasks, one bar per queue, in lexicographical order.
function queuedChart(stats) {
  const rows = [...stats].sort((a, b) => a.name.localeCompare(b.name));
  const tk = ticks(Math.max(...rows.map((r) => r.queued)));
  const top = tk.at(-1);
  // The chart takes the width of its card, so its text keeps its size on every screen.
  const cs = getComputedStyle(view);
  const inner = view.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  const W = Math.max(260, (inner || 800) - 34); // 34: the card's padding and border
  const BAR = 18, ROW = 30, PAD = 36;
  const LABEL = Math.min(120, 24 + 7.5 * Math.max(...rows.map((r) => r.name.length)));
  const plotW = W - LABEL - PAD;
  const H = rows.length * ROW + 28;
  const x = (v) => LABEL + (v / top) * plotW;

  const grid = tk
    .map((v) => `<line class="grid" x1="${x(v)}" x2="${x(v)}" y1="0" y2="${rows.length * ROW}"/>
                 <text class="tick" x="${x(v)}" y="${rows.length * ROW + 18}" text-anchor="middle">${v}</text>`)
    .join("");

  const bars = rows
    .map((r, i) => {
      const y = i * ROW + (ROW - BAR) / 2, w = x(r.queued) - LABEL, rr = Math.min(4, w);
      // Square at the baseline, a 4px round at the data end.
      const d = w > 0
        ? `M${LABEL},${y} H${LABEL + w - rr} Q${LABEL + w},${y} ${LABEL + w},${y + rr} V${y + BAR - rr} Q${LABEL + w},${y + BAR} ${LABEL + w - rr},${y + BAR} H${LABEL} Z`
        : "";
      return `<g class="brow" data-q="${esc(r.name)}" tabindex="0" role="link"
                 aria-label="${esc(r.name)}: ${r.queued} queued, ${r.running} running">
        <rect class="hit" x="0" y="${i * ROW}" width="${W}" height="${ROW}"/>
        <text class="blabel" x="${LABEL - 10}" y="${y + BAR / 2}" text-anchor="end" dominant-baseline="central">${esc(r.name)}</text>
        ${d ? `<path class="bar-mark" d="${d}"/>` : ""}
        <text class="bval" x="${LABEL + w + 6}" y="${y + BAR / 2}" dominant-baseline="central">${r.queued}</text>
      </g>`;
    })
    .join("");

  return `
    <section class="card chart">
      <h2>Queued tasks by queue</h2>
      <div class="chart-box">
        <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="Queued tasks per queue, in lexicographical order">
          ${grid}${bars}
        </svg>
        <div class="tip" hidden></div>
      </div>
    </section>`;
}

function queuesScreen() {
  const p = params();
  const stats = queues.map(queueStats);
  const cols = [
    { k: "name", label: "queue", get: (r) => r.name, cell: (r) => queueLink(r.name) },
    { k: "queued", label: "queued", num: true, get: (r) => r.queued, cell: (r) => r.queued },
    { k: "running", label: "running", num: true, get: (r) => r.running, cell: (r) => r.running },
    { k: "completed", label: "completed (1 h)", num: true, get: (r) => r.completed, cell: (r) => r.completed },
    { k: "errors", label: "errors (1 h)", num: true, get: (r) => r.errors, cell: (r) => r.errors, cls: (r) => (r.errors ? "st-bad" : "muted") },
  ];
  const { sorted, head, body } = sortable(stats, cols, p, { sort: "name", dir: "asc" });
  const total = (k) => stats.reduce((n, r) => n + r[k], 0);

  view.innerHTML = `
    <header class="page"><h1>Queues</h1></header>
    ${queuedChart(stats)}
    <section class="card scroll">
      <table class="tasks qtable">
        <thead><tr>${head}</tr></thead>
        <tbody>${body.map((cells, i) => `<tr data-href="#/tasks?queue=${encodeURIComponent(sorted[i].name)}">${cells}</tr>`).join("")}</tbody>
        <tfoot><tr><td>all queues</td><td class="num">${total("queued")}</td><td class="num">${total("running")}</td><td class="num">${total("completed")}</td><td class="num">${total("errors")}</td></tr></tfoot>
      </table>
    </section>`;
  bindSort(p);

  // The chart's hover layer: a tooltip per bar; a click or Enter opens the queue.
  const box = view.querySelector(".chart-box"), tip = box.querySelector(".tip");
  const byName = Object.fromEntries(stats.map((r) => [r.name, r]));
  box.querySelectorAll(".brow").forEach((g) => {
    const r = byName[g.dataset.q];
    const show = (ev) => {
      tip.innerHTML = `<b>${esc(r.name)}</b><div><i class="sw"></i>queued <span>${r.queued}</span></div>
        <div class="muted">running <span>${r.running}</span></div><div class="muted">completed (1 h) <span>${r.completed}</span></div>
        <div class="muted">errors (1 h) <span>${r.errors}</span></div>`;
      tip.hidden = false;
      const b = box.getBoundingClientRect(), m = g.querySelector(".hit").getBoundingClientRect();
      const left = Math.min((ev?.clientX ?? m.left + 160) - b.left + 14, b.width - tip.offsetWidth - 4);
      tip.style.left = `${Math.max(4, left)}px`;
      tip.style.top = `${m.top - b.top + m.height}px`;
      g.classList.add("on");
    };
    const hide = () => { tip.hidden = true; g.classList.remove("on"); };
    const open = () => (location.hash = `#/tasks?queue=${encodeURIComponent(r.name)}`);
    g.addEventListener("mousemove", show);
    g.addEventListener("mouseleave", hide);
    g.addEventListener("focus", () => show());
    g.addEventListener("blur", hide);
    g.addEventListener("click", open);
    g.addEventListener("keydown", (e) => e.key === "Enter" && open());
  });
}

// ---------- tasks ----------

const PAGE = 25;

function tasksScreen() {
  const p = params();
  const list = tasks
    .filter((t) => !p.queue || t.queue === p.queue)
    .filter((t) => !p.state || t.state === p.state)
    .filter((t) => !p.q || `${t.id} ${t.repository ?? ""} ${t.prompt ?? ""} ${t.worker ?? ""} ${t.inputsText ?? ""}`.toLowerCase().includes(p.q.toLowerCase()));
  const cols = [
    { k: "id", label: "task", get: (t) => t.id, cell: (t) => taskLink(t.id) },
    { k: "created", label: "created at", get: (t) => (created(t) ? Date.parse(created(t)) : null), cell: (t) => `<span class="nowrap">${clock(created(t))}</span> <span class="muted small">${ago(created(t))}</span>` },
    { k: "queue", label: "queue", get: (t) => t.queue, cell: (t) => (t.queue ? queueLink(t.queue) : '<span class="muted">—</span>') },
    { k: "worker", label: "worker", get: (t) => t.worker ?? null, cell: (t) => (t.worker ? `<span class="mono">${esc(t.worker)}</span>` : '<span class="muted">—</span>') },
    { k: "state", label: "status", get: (t) => STATES.indexOf(t.state) * 2 + (t.result?.error ? 1 : 0), cell: badge },
    { k: "repository", label: "repository", get: (t) => t.repository ?? null, cell: (t) => (t.repository ? `<span class="mono">${esc(t.repository)}</span>` : '<span class="muted">—</span>') },
  ];
  const { sorted, head, body } = sortable(list, cols, p, { sort: "created", dir: "desc" });
  const pages = Math.max(1, Math.ceil(sorted.length / PAGE));
  const page = Math.min(pages, Math.max(1, Number(p.page) || 1));
  const from = (page - 1) * PAGE;
  const rows = body.slice(from, from + PAGE).map((cells, i) => `<tr data-href="#/tasks/${sorted[from + i].id}">${cells}</tr>`).join("");

  view.innerHTML = `
    <header class="page"><h1>Tasks</h1><a class="btn" href="#/submit">Submit a task</a></header>
    <section class="card">
      <div class="filters">
        <input id="q" type="search" placeholder="Search id, repository, prompt, worker" value="${esc(p.q)}">
        <select id="queue" aria-label="Queue">
          <option value="">all queues</option>
          ${[...queues].sort((a, b) => a.name.localeCompare(b.name)).map((q) => `<option ${p.queue === q.name ? "selected" : ""}>${esc(q.name)}</option>`).join("")}
        </select>
        <div class="chips">
          <button class="chip ${!p.state ? "on" : ""}" data-state="">all</button>
          ${STATES.map((s) => `<button class="chip ${p.state === s ? "on" : ""}" data-state="${s}">${s}</button>`).join("")}
        </div>
      </div>
      <div class="scroll">
      <table class="tasks">
        <thead><tr>${head}</tr></thead>
        <tbody>${rows || `<tr><td colspan="${cols.length}" class="muted center">No task matches.</td></tr>`}</tbody>
      </table>
      </div>
      <div class="pager">
        <span class="muted small">${sorted.length ? `${from + 1}–${Math.min(from + PAGE, sorted.length)} of ${sorted.length}` : "0 tasks"}</span>
        <span class="spacer"></span>
        <button class="btn ghost" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>Previous</button>
        <span class="small">Page ${page} of ${pages}</span>
        <button class="btn ghost" data-page="${page + 1}" ${page >= pages ? "disabled" : ""}>Next</button>
      </div>
    </section>`;

  bindSort(p);
  view.querySelectorAll(".chip").forEach((b) => (b.onclick = () => setParams({ ...p, state: b.dataset.state, page: "" })));
  view.querySelectorAll("[data-page]").forEach((b) => (b.onclick = () => setParams({ ...p, page: b.dataset.page })));
  view.querySelector("#queue").onchange = (e) => setParams({ ...p, queue: e.target.value, page: "" });
  const qi = view.querySelector("#q");
  qi.onchange = () => setParams({ ...p, q: qi.value, page: "" });
}

function taskScreen(id) {
  // A task's id from the task queue is a UUID; the mock's ids are not.
  if (TASK_ID.test(id)) return realTaskScreen(id);
  const t = byId[id];
  if (!t) {
    view.innerHTML = `<header class="page"><h1>Task not found</h1></header><p><a href="#/tasks">Back to the tasks</a></p>`;
    return;
  }
  const tab = params().log || "worker";
  const lg = logs(t);
  const dependents = tasks.filter((x) => x.after.includes(t.id));

  const logBody = {
    worker: lg.worker.map(([at, lvl, msg]) => `<div class="ln"><span class="ts">${at}</span><span class="lvl l-${lvl}">${lvl}</span>${esc(msg)}</div>`).join(""),
    sandbox: lg.sandbox.map(([at, who, msg]) => `<div class="ln"><span class="ts">${at}</span><span class="lvl l-${who}">${who}</span>${esc(msg)}</div>`).join(""),
    proxy: `<table class="proxy"><thead><tr><th>time</th><th>route</th><th>method</th><th>path</th><th>status</th></tr></thead><tbody>${lg.proxy
      .map(([at, r, m, path, st]) => `<tr><td class="ts">${at}</td><td>${r}</td><td>${m}</td><td>${esc(path)}</td><td class="${st >= 400 ? "st-bad" : "st-ok"}">${st}</td></tr>`)
      .join("")}</tbody></table>`,
  }[tab];

  view.innerHTML = `
    <nav class="crumbs"><a href="#/tasks">Tasks</a> / <span class="mono">${t.id}</span></nav>
    <header class="page">
      <h1><span class="mono">${t.id}</span> ${badge(t)}</h1>
      <div class="actions">
        <a class="btn ghost" href="#/submit?from=${t.id}">Run again</a>
      </div>
    </header>

    <div class="grid2">
      <section class="card">
        <h2>Inputs</h2>
        <dl>
          <dt>queue</dt><dd>${t.queue ? queueLink(t.queue) : "—"}</dd>
          ${t.inputsText ? "" : `<dt>repository</dt><dd class="mono">${esc(t.repository)}</dd>
          <dt>base branch</dt><dd class="mono">${esc(t.baseBranch)}</dd>`}
          <dt>created at</dt><dd>${clock(created(t))}</dd>
          <dt>deadline</dt><dd>${t.deadline ? `${clock(t.deadline)} <span class="muted" data-ago="${t.deadline}">(${ago(t.deadline)})</span>` : "—"}</dd>
          ${t.after.length ? `<dt>after</dt><dd>${t.after.map(taskLink).join(" ")}</dd>` : ""}
          ${dependents.length ? `<dt>before</dt><dd>${dependents.map((d) => taskLink(d.id)).join(" ")}</dd>` : ""}
        </dl>
        ${t.inputsText
          ? `<h3>Inputs</h3><pre class="prompt-box">${esc(formatJson(t.inputsText))}</pre>`
          : `<h3>Prompt</h3><pre class="prompt-box">${esc(t.prompt)}</pre>`}
      </section>

      <section class="card">
        ${
          t.state === "leased"
            ? `<h2>Lease</h2>
               <dl><dt>worker</dt><dd class="mono"><a href="#/workers">${t.worker}</a></dd>
               <dt>attempt</dt><dd>${t.attempts}</dd>
               <dt>lease ends</dt><dd data-ago="${t.leaseEnd}">${ago(t.leaseEnd)}</dd></dl>
               <div class="lease"><i id="leasebar"></i></div>`
            : `<h2>Result</h2>
               ${
                 t.result
                   ? `<dl><dt>status</dt><dd class="${t.result.error ? "st-bad" : "st-ok"}">${t.result.status}</dd>
                      <dt>branch</dt><dd class="mono">${esc(t.result.branch ?? "—")}</dd>
                      <dt>worker</dt><dd class="mono">${esc(t.worker)}</dd>
                      <dt>attempts</dt><dd>${t.attempts}</dd></dl>
                      ${t.result.error ? `<pre class="err-box">${esc(t.result.error)}</pre>` : `<pre class="prompt-box">${esc(t.result.output)}</pre>`}`
                   : `<p class="muted">No result yet.</p>`
               }`
        }
        <h3>Timeline</h3>
        <ol class="timeline">
          ${events(t).map((e) => `<li class="ev-${e.kind}"><span>${esc(e.text)}</span><span class="muted small">${e.at ? new Date(e.at).toLocaleTimeString() : ""}</span></li>`).join("")}
        </ol>
      </section>
    </div>

    <section class="card">
      <div class="tabs">
        ${[["worker", "Worker"], ["sandbox", "Sandbox"], ["proxy", "cred-proxy requests"]]
          .map(([k, l]) => `<button class="tab ${tab === k ? "on" : ""}" data-tab="${k}">${l}</button>`)
          .join("")}
        <span class="spacer"></span>
        ${t.state === "leased" ? '<span class="live">live</span>' : ""}
      </div>
      <div class="log">${logBody || '<p class="muted">No log: the task has not run.</p>'}</div>
    </section>`;

  view.querySelectorAll(".tab").forEach((b) => (b.onclick = () => setParams({ log: b.dataset.tab })));
}

// ---------- a task from the task queue ----------

// A task's id, as the task queue makes it: a UUID in lower case. The console's API takes no other.
const TASK_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const POLL_MS = 1500; // how often the Task screen reads a task that has not finished
const RETRY_MAX_MS = 30000; // the longest wait before another read, after reads that failed
let shown = 0; // counts the screens shown, so the polls of a screen left behind stop
const seen = {}; // the real tasks read in this visit, by id: "Run again" takes their inputs

// The members of a JSON object's text, each value as its own text. Like formatJson, it reads
// no number: the inputs and the result keep every digit as the task queue sent them.
function members(text) {
  const out = {};
  let depth = 0, inString = false, escaped = false, key = null;
  let start = text.indexOf("{") + 1;
  for (let i = start; i < text.length; i++) {
    const c = text[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (c === "\\") escaped = true;
      else if (c === '"') inString = false;
      continue;
    }
    if (c === '"') inString = true;
    else if (c === "{" || c === "[") depth++;
    else if ((c === "}" || c === "]") && depth > 0) depth--;
    else if (depth === 0 && c === ":" && key === null) { key = JSON.parse(text.slice(start, i)); start = i + 1; }
    else if (depth === 0 && (c === "," || c === "}")) {
      if (key !== null) out[key] = text.slice(start, i).trim();
      key = null;
      start = i + 1;
      if (c === "}") break;
    }
  }
  return out;
}

// The answer of GET /api/tasks/<id>: {"task": {"id", "inputs", "deadline"}, "state", "outcome"},
// with the outcome null until the task's run has ended. The inputs and the result stay text.
function readTask(text) {
  const top = members(text);
  const task = members(top.task);
  const outcome = top.outcome && top.outcome !== "null" ? members(top.outcome) : null;
  const error = outcome ? JSON.parse(outcome.error ?? "null") : null;
  return {
    id: JSON.parse(task.id), deadline: JSON.parse(task.deadline), inputsText: task.inputs,
    state: JSON.parse(top.state), ended: outcome !== null, error,
    resultText: outcome && error === null ? outcome.result : null,
  };
}

// The hooks of a browser test: #task-state carries data-state, and #task-result carries
// data-outcome: "pending" until the run has ended, then "result" or "error".
function realTaskView(r) {
  const verdict = !r.ended ? "" : r.error !== null ? "err" : "ok";
  const result = !r.ended
    ? `<p class="muted" id="task-result" data-testid="task-result" data-outcome="pending">No result yet: the task is ${esc(r.state)}.</p>`
    : r.error !== null
      ? `<pre class="err-box" id="task-result" data-testid="task-result" data-outcome="error">${esc(r.error)}</pre>`
      : `<pre class="prompt-box" id="task-result" data-testid="task-result" data-outcome="result">${esc(formatJson(r.resultText))}</pre>`;
  return `
    <nav class="crumbs"><a href="#/tasks">Tasks</a> / <span class="mono">${esc(r.id)}</span></nav>
    <header class="page">
      <h1><span class="mono">${esc(r.id)}</span>
        <span class="badge s-${esc(r.state)} ${verdict}" id="task-state" data-testid="task-state" data-state="${esc(r.state)}">${esc(r.state)}${r.error !== null ? " · error" : ""}</span></h1>
      <div class="actions">
        <a class="btn ghost" href="#/submit?from=${esc(r.id)}">Run again</a>
      </div>
    </header>
    <p class="conn muted small" id="task-problem" data-testid="task-problem" role="status"></p>
    <div class="grid2">
      <section class="card">
        <h2>Inputs</h2>
        <dl>
          <dt>deadline</dt><dd>${clock(r.deadline)} <span class="muted" data-ago="${esc(r.deadline)}">(${ago(r.deadline)})</span></dd>
        </dl>
        <h3>Inputs</h3><pre class="prompt-box">${esc(formatJson(r.inputsText))}</pre>
      </section>
      <section class="card">
        <h2>Result</h2>
        ${result}
        <p class="muted small">${r.ended ? "From the task queue." : "From the task queue. The page reads the task again until it finishes."}</p>
      </section>
    </div>`;
}

// A task the task queue holds. The screen reads it again every POLL_MS until its run has ended,
// or until another screen is shown. A hidden page reads nothing, and a read that fails is tried
// again after twice as long each time, up to RETRY_MAX_MS.
function realTaskScreen(id) {
  const mine = shown;
  let last = null;
  let failures = 0; // the reads that failed in a row
  view.innerHTML = `
    <nav class="crumbs"><a href="#/tasks">Tasks</a> / <span class="mono">${esc(id)}</span></nav>
    <header class="page"><h1><span class="mono">${esc(id)}</span></h1></header>
    <p class="conn muted small" id="task-problem" data-testid="task-problem" role="status">Reading the task from the task queue…</p>`;
  // Reads again after `ms`. A hidden page waits until it shows, and reads then.
  const later = (ms) => setTimeout(() => {
    if (mine !== shown) return;
    if (document.hidden) document.addEventListener("visibilitychange", () => poll(), { once: true });
    else poll();
  }, ms);
  const poll = async () => {
    if (mine !== shown) return;
    let text, r;
    try {
      // The answer is read anew each time: no cache keeps a task's result.
      text = await apiText(`tasks/${id}`, { cache: "no-store" });
      try { r = readTask(text); } catch (e) { throw new Error("The console's answer holds no task."); }
    } catch (e) {
      if (mine !== shown) return;
      if (e.status === 404) {
        view.innerHTML = `<header class="page"><h1>Task not found</h1></header>
          <p class="muted" data-testid="task-missing">${esc(e.message)}</p><p><a href="#/tasks">Back to the tasks</a></p>`;
        return;
      }
      const el = view.querySelector("#task-problem");
      if (el) { el.textContent = e.message; el.classList.add("st-warn"); }
      failures++;
      if (e.status !== 503) later(Math.min(POLL_MS * 2 ** failures, RETRY_MAX_MS));
      return;
    }
    if (mine !== shown) return;
    failures = 0;
    if (text !== last) {
      last = text;
      seen[r.id] = { id: r.id, inputsText: r.inputsText };
      view.innerHTML = realTaskView(r);
    } else {
      // The task is as it was, so the page stays. The line of a read that failed goes.
      const el = view.querySelector("#task-problem");
      if (el) { el.textContent = ""; el.classList.remove("st-warn"); }
    }
    if (!r.ended) later(POLL_MS);
  };
  poll();
}

// ---------- submit a task ----------

// The console's own API, next to the UI: /ui/ serves the page, ../api/ resolves to /api/, and both
// keep working under a path prefix.
const API = new URL("../api/", location.href);

async function api(path, init) {
  const text = await apiText(path, { headers: { "content-type": "application/json" }, ...init });
  try { return JSON.parse(text); } catch (e) { return {}; }
}

// The text of an answer, unread: JSON.parse would round its big integers. A refusal throws an
// error with its detail, and with the answer's status, 0 when the API did not answer.
async function apiText(path, init) {
  let res;
  try {
    res = await fetch(new URL(path, API), init);
  } catch (e) {
    throw Object.assign(new Error("The console's API is not reachable."), { status: 0 });
  }
  const text = await res.text().catch(() => "");
  if (!res.ok) {
    let body = {};
    try { body = JSON.parse(text); } catch (e) {}
    throw Object.assign(new Error(problem(body?.detail) || `The console answered ${res.status}.`), { status: res.status });
  }
  return text;
}

// A refusal's detail: a sentence, or FastAPI's list of fields and what is wrong with each.
function problem(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((e) => `${(e.loc ?? []).join(".") || "task"}: ${e.msg}`).join("; ");
  return "";
}

// A task's inputs are any JSON object: the kinds of task are not settled yet. The task queue
// stores them unread, and the code that runs the task reads them.
const EXAMPLE = { kind: "example", repository: "acme/web", prompt: "Add a health endpoint at /healthz, with a test." };
const DEADLINES = [["30", "30 minutes"], ["60", "1 hour"], ["120", "2 hours"], ["240", "4 hours"], ["1440", "1 day"]];
// Re-indents JSON text without reading its values, so a number keeps every digit as typed:
// JSON.parse rounds integers past 2^53, and JSON.stringify writes 1.0 as 1. The text must be
// valid JSON already.
function formatJson(text, indent = "  ") {
  let out = "";
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (inString) {
      out += c;
      if (escaped) escaped = false;
      else if (c === "\\") escaped = true;
      else if (c === '"') inString = false;
      continue;
    }
    if (c === '"') { inString = true; out += c; continue; }
    if (c === " " || c === "\n" || c === "\r" || c === "\t") continue;
    if (c === "{" || c === "[") {
      const close = c === "{" ? "}" : "]";
      let j = i + 1;
      while (j < text.length && " \n\r\t".includes(text[j])) j++;
      if (text[j] === close) { out += c + close; i = j; continue; }
      depth++;
      out += c + "\n" + indent.repeat(depth);
      continue;
    }
    if (c === "}" || c === "]") { depth--; out += "\n" + indent.repeat(depth) + c; continue; }
    if (c === ",") { out += ",\n" + indent.repeat(depth); continue; }
    if (c === ":") { out += ": "; continue; }
    out += c;
  }
  return out;
}

const deadlineIn = (minutes) => new Date(Date.now() + Number(minutes) * 60000).toISOString().replace(/\.\d{3}Z$/, "Z");

function submitScreen() {
  const p = params();
  const from = byId[p.from] ?? seen[p.from];
  const start = from?.inputsText
    ? formatJson(from.inputsText)
    : JSON.stringify(from ? { repository: from.repository, base_branch: from.baseBranch, prompt: from.prompt } : EXAMPLE, null, 2);

  view.innerHTML = `
    <header class="page"><h1>Submit a task</h1></header>
    ${from ? `<p class="muted">The inputs of ${taskLink(from.id)}, ready to run again.</p>` : ""}
    <p class="conn muted small" id="conn">Checking the task queue…</p>
    <div class="grid2 submit">
      <form class="card form" novalidate>
        <label for="task-json">Inputs, as JSON</label>
        <div class="editor">
          <textarea id="task-json" name="task" rows="16" spellcheck="false" autocomplete="off"
            aria-describedby="task-hint task-error">${esc(start)}</textarea>
        </div>
        <span class="hint" id="task-hint">Any JSON object. The task queue stores it unread, and the code that runs the task reads it.</span>
        <span class="error" id="task-error" role="alert"></span>
        <label>Deadline
          <select name="deadline">${DEADLINES.map(([m, l]) => `<option value="${m}" ${m === "60" ? "selected" : ""}>${l}</option>`).join("")}</select>
          <span class="hint">A task past its deadline finishes with the error <span class="mono">deadline</span>.</span>
        </label>
        <div class="formbar">
          <button class="btn ghost" type="button" id="format">Format</button>
          <span class="spacer"></span>
          <a class="btn ghost" href="#/tasks">Cancel</a>
          <button class="btn" type="submit" id="send">Submit task</button>
        </div>
      </form>
      <section class="card">
        <h2>Request</h2>
        <p class="muted small">The console's server sends this to the task queue, with the console's admin key.</p>
        <pre class="prompt-box" id="req"></pre>
      </section>
    </div>`;

  const form = view.querySelector("form");
  const ta = form.elements.task;
  const err = view.querySelector("#task-error");
  const parse = () => {
    let v;
    try {
      v = JSON.parse(ta.value);
    } catch (e) {
      return { error: `Not valid JSON: ${e.message}` };
    }
    if (v === null || typeof v !== "object" || Array.isArray(v)) return { error: "The inputs are a JSON object, between { and }." };
    return { value: v };
  };
  // The body holds the inputs as they were typed: parsing them only checks them.
  const deadline = () => deadlineIn(form.elements.deadline.value);
  const bodyText = () => `{"inputs": ${ta.value.trim()}, "deadline": "${deadline()}"}`;
  const show = () => {
    const { value, error } = parse();
    view.querySelector("#req").textContent = `POST /tasks\n\n${value ? formatJson(bodyText()) : "…"}`;
    if (!error) { err.textContent = ""; ta.setAttribute("aria-invalid", "false"); }
    return { value, error };
  };
  form.addEventListener("input", show);
  show();

  view.querySelector("#format").onclick = () => {
    const { value, error } = parse();
    if (error) { err.textContent = error; ta.setAttribute("aria-invalid", "true"); return; }
    ta.value = formatJson(ta.value);
    show();
  };

  api("config").then(
    (c) => {
      const el = view.querySelector("#conn");
      if (!el) return;
      el.textContent = c.queue_configured ? "Connected to the task queue." : "No task queue is configured: Submit task fails until M3_FACTORY_CONSOLE_QUEUE_URL is set.";
      el.classList.toggle("st-warn", !c.queue_configured);
    },
    (e) => {
      const el = view.querySelector("#conn");
      if (el) { el.textContent = e.message; el.classList.add("st-warn"); }
    }
  );

  form.onsubmit = async (e) => {
    e.preventDefault();
    const { value, error } = parse();
    if (error) { err.textContent = error; ta.setAttribute("aria-invalid", "true"); ta.focus(); return; }
    const send = view.querySelector("#send");
    send.disabled = true;
    send.textContent = "Submitting…";
    try {
      const inputsText = ta.value.trim();
      const due = deadline();
      const { id } = await api("tasks", { method: "POST", body: `{"inputs": ${inputsText}, "deadline": "${due}"}` });
      // The task queue has no endpoint that lists tasks yet, so the mock's list holds the new
      // task itself. Its page reads the task from the task queue.
      const t = {
        id, queue: typeof value.queue === "string" ? value.queue : null, flow: null, after: [], inputsText,
        repository: value.repository, baseBranch: value.base_branch, prompt: value.prompt,
        state: "queued", published: new Date().toISOString(), deadline: due, attempts: 0, result: null,
      };
      tasks.unshift(t);
      byId[t.id] = t;
      toast(`Task ${id} submitted.`);
      location.hash = `#/tasks/${id}`;
    } catch (x) {
      err.textContent = x.message;
      send.disabled = false;
      send.textContent = "Submit task";
    }
  };
}

function toast(msg) {
  const el = document.createElement("div");
  el.className = "toast";
  el.setAttribute("role", "status");
  el.textContent = msg;
  document.body.append(el);
  setTimeout(() => el.remove(), 3500);
}

// ---------- workers ----------

const LATE = 25; // seconds without a heartbeat before a worker shows as late

function workersScreen() {
  const p = params();
  const running = (w) => tasks.filter((t) => t.state === "leased" && t.worker === w.id);
  const since = (w) => (Date.now() - Date.parse(w.lastBeat)) / 1000;
  const status = (w) => (since(w) > LATE ? "late" : running(w).length ? "busy" : "idle");
  const mib = (m) => (m >= 1024 ? `${(m / 1024).toFixed(1)} GiB` : `${m} MiB`);
  const cols = [
    { k: "id", label: "worker", get: (w) => w.id, cell: (w) => `<span class="mono">${esc(w.id)}</span>` },
    { k: "queue", label: "queue", get: (w) => w.queue, cell: (w) => queueLink(w.queue) },
    { k: "status", label: "status", get: (w) => ["late", "busy", "idle"].indexOf(status(w)), cell: (w) => `<span class="wstat w-${status(w)}">${status(w)}</span>` },
    { k: "beat", label: "last heartbeat", get: (w) => -since(w), cell: (w) => `<span data-ago="${w.lastBeat}">${ago(w.lastBeat)}</span>`, cls: (w) => (status(w) === "late" ? "st-warn" : "") },
    { k: "cpu", label: "cpu", num: true, get: (w) => w.cpu, cell: (w) => meter(w.cpu / 100, `${w.cpu}%`) },
    { k: "mem", label: "memory", num: true, get: (w) => w.mem / w.memLimit, cell: (w) => meter(w.mem / w.memLimit, `${mib(w.mem)} / ${mib(w.memLimit)}`) },
    { k: "running", label: "running tasks", num: true, get: (w) => running(w).length,
      cell: (w) => { const r = running(w); return r.length ? `${r.length} <span class="small">${r.map((t) => taskLink(t.id)).join(" ")}</span>` : '<span class="muted">0</span>'; } },
  ];
  const { head, body } = sortable(workers, cols, p, { sort: "id", dir: "asc" });
  const count = (s) => workers.filter((w) => status(w) === s).length;

  view.innerHTML = `
    <header class="page"><h1>Workers</h1></header>
    <section class="stats">
      <div class="card stat"><span class="lbl">Workers</span><span class="val">${workers.length}</span></div>
      <div class="card stat"><span class="lbl">Busy</span><span class="val">${count("busy")}</span></div>
      <div class="card stat"><span class="lbl">Idle</span><span class="val">${count("idle")}</span></div>
      <div class="card stat"><span class="lbl">Late heartbeat</span><span class="val ${count("late") ? "st-warn" : ""}">${count("late")}</span></div>
    </section>
    <section class="card scroll">
      <table class="tasks wtable">
        <thead><tr>${head}</tr></thead>
        <tbody>${body.map((cells) => `<tr>${cells}</tr>`).join("")}</tbody>
      </table>
    </section>
    <p class="muted small">A worker without a heartbeat for more than ${LATE} s shows as late. CPU and memory meters turn amber at 70% and red at 90%.</p>`;
  bindSort(p);
}

// ---------- preferences ----------

function preferencesScreen() {
  const cur = themeId();
  const cards = Object.entries(THEMES)
    .map(
      ([id, t]) => `
      <label class="tchoice ${id === cur ? "sel" : ""}">
        <input type="radio" name="theme" value="${id}" ${id === cur ? "checked" : ""}>
        <div class="tpreview" data-theme="${id}" aria-hidden="true">
          <div class="tp-rail"><i></i><i></i><i></i></div>
          <div class="tp-main">
            <div class="tp-card">
              <b></b><b></b><b></b><b></b>
            </div>
            <div class="tp-row"><span class="tp-btn"></span>${["queued", "leased", "finished", "error"].map((s) => `<span class="tp-dot d-${s}"></span>`).join("")}</div>
          </div>
        </div>
        <span class="tname">${t.label}${id === DEFAULT_THEME ? ' <span class="muted small">default</span>' : ""}</span>
        <span class="muted small">${t.note}</span>
      </label>`
    )
    .join("");

  view.innerHTML = `
    <header class="page"><h1>Preferences</h1></header>
    <section class="card profile-card">
      <span class="avatar lg">${initials(me.name)}</span>
      <div><div class="pname">${esc(me.name)}</div><div class="muted">${esc(me.email)} · ${esc(me.role)}</div></div>
    </section>
    <section class="card">
      <h2>Theme</h2>
      <p class="muted small">Your theme applies to you alone, on every device you sign in from.</p>
      <div class="tchoices" role="radiogroup" aria-label="Theme">${cards}</div>
    </section>`;

  view.querySelectorAll('input[name="theme"]').forEach((r) =>
    r.addEventListener("change", () => {
      setTheme(r.value);
      view.querySelectorAll(".tchoice").forEach((c) => c.classList.toggle("sel", c.contains(r)));
      toast(`Theme set to ${THEMES[r.value].label}.`);
    })
  );
}

// ---------- profile menu ----------

const initials = (name) => name.split(/\s+/).map((w) => w[0]).slice(0, 2).join("").toUpperCase();

function profileMenu() {
  const box = document.getElementById("profile");
  box.innerHTML = `
    <button class="profile" aria-haspopup="menu" aria-expanded="false">
      <span class="avatar">${initials(me.name)}</span>
      <span class="who"><span class="pname">${esc(me.name)}</span><span class="muted small">${esc(me.role)}</span></span>
      <span class="chev" aria-hidden="true">▴</span>
    </button>
    <div class="menu" role="menu" hidden>
      <div class="menu-head"><span class="pname">${esc(me.name)}</span><span class="muted small">${esc(me.email)}</span></div>
      <a role="menuitem" href="#/preferences">Preferences</a>
      <button role="menuitem" class="linkish" data-signout>Sign out</button>
    </div>`;
  const btn = box.querySelector(".profile"), menu = box.querySelector(".menu");
  const set = (open) => { menu.hidden = !open; btn.setAttribute("aria-expanded", String(open)); };
  btn.onclick = (e) => { e.stopPropagation(); set(menu.hidden); if (!menu.hidden) menu.querySelector("a").focus(); };
  menu.onclick = (e) => e.stopPropagation();
  menu.querySelector("a").onclick = () => set(false);
  menu.querySelector("[data-signout]").onclick = () => { set(false); toast("Mock: signs out."); };
  document.addEventListener("click", () => set(false));
  document.addEventListener("keydown", (e) => e.key === "Escape" && !menu.hidden && (set(false), btn.focus()));
}

// ---------- router ----------

function route() {
  shown++;
  const path = location.hash.slice(1).split("?")[0] || "/";
  const [, top = "", id] = path.split("/");
  const section = top || "queues";
  document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("on", a.dataset.top === section));
  document.querySelector(".profile")?.classList.toggle("on", section === "preferences");
  if (top === "tasks" && id) taskScreen(id);
  else if (top === "tasks") tasksScreen();
  else if (top === "submit") submitScreen();
  else if (top === "workers") workersScreen();
  else if (top === "preferences") preferencesScreen();
  else queuesScreen();
  view.querySelectorAll("[data-w]").forEach((el) => (el.style.width = `${el.dataset.w}%`));
  view.focus({ preventScroll: true });
}

// Live bits: relative times and the lease bar tick without a re-render.
setInterval(() => {
  // The mock's heartbeats: every 20 s a leased task's lease goes back to 60 s.
  tasks.forEach((t) => {
    if (t.state === "leased" && Date.parse(t.leaseEnd) - Date.now() < 40000) {
      t.leaseEnd = new Date(Date.now() + 60000).toISOString();
      const dd = document.querySelector(`dd[data-ago]`);
      if (dd && location.hash.includes(t.id) && dd.previousElementSibling?.textContent === "lease ends") dd.dataset.ago = t.leaseEnd;
    }
  });
  document.querySelectorAll("[data-ago]").forEach((el) => {
    const iso = el.dataset.ago;
    if (!iso) return;
    const txt = ago(iso);
    el.textContent = el.classList.contains("muted") ? `(${txt})` : txt;
  });
  const bar = document.getElementById("leasebar");
  if (bar) {
    const t = byId[location.hash.split("/")[2]?.split("?")[0]];
    const left = Math.max(0, (Date.parse(t.leaseEnd) - Date.now()) / 1000);
    bar.style.width = `${(left / 60) * 100}%`;
  }
}, 1000);

// A row with data-href opens it, unless the click was on a link or a button inside the row.
view.addEventListener("click", (e) => {
  const row = e.target.closest("tr[data-href]");
  if (row && !e.target.closest("a, button")) location.hash = row.dataset.href;
});

profileMenu();
window.addEventListener("hashchange", route);
let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => document.querySelector(".chart") && route(), 150);
});
route();
