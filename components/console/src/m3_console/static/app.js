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
    <header class="page"><h1>Tasks</h1><a class="btn" href="#/code-task">+ Code Task</a></header>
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
        <a class="btn ghost" href="#/code-task?from=${t.id}">Run again</a>
      </div>
    </header>

    <div class="grid2">
      <section class="card">
        <h2>Inputs</h2>
        <dl>
          <dt>queue</dt><dd>${t.queue ? queueLink(t.queue) : "—"}</dd>
          <dt>repository</dt><dd class="mono">${esc(t.repository)}</dd>
          <dt>base branch</dt><dd class="mono">${esc(t.baseBranch)}</dd>
          <dt>created at</dt><dd>${clock(created(t))}</dd>
          <dt>deadline</dt><dd>${t.deadline ? `${clock(t.deadline)} <span class="muted" data-ago="${t.deadline}">(${ago(t.deadline)})</span>` : "—"}</dd>
          ${t.after.length ? `<dt>after</dt><dd>${t.after.map(taskLink).join(" ")}</dd>` : ""}
          ${dependents.length ? `<dt>before</dt><dd>${dependents.map((d) => taskLink(d.id)).join(" ")}</dd>` : ""}
        </dl>
        <h3>Prompt</h3><pre class="prompt-box">${esc(t.prompt)}</pre>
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

// ---------- + Code Task ----------

// The console's own API, next to the UI: /ui/ serves the page, ../api/ resolves to /api/, and both
// keep working under a path prefix.
const API = new URL("../api/", location.href);

// The answer's JSON. A refusal throws an error with its detail, and with the answer's status, 0
// when the API did not answer.
async function api(path, init) {
  let res;
  try {
    res = await fetch(new URL(path, API), { headers: { "content-type": "application/json" }, ...init });
  } catch (e) {
    throw Object.assign(new Error("The console's API is not reachable."), { status: 0 });
  }
  const text = await res.text().catch(() => "");
  let body = {};
  try { body = JSON.parse(text); } catch (e) {}
  if (!res.ok) {
    throw Object.assign(new Error(problem(body?.detail) || `The console answered ${res.status}.`), { status: res.status, detail: body?.detail });
  }
  return body;
}

// A refusal's detail: a sentence, or FastAPI's list of fields and what is wrong with each.
function problem(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((e) => `${(e.loc ?? []).filter((l) => l !== "body").join(".") || "task"}: ${e.msg}`).join("; ");
  return "";
}

let shown = 0; // counts the screens shown, so an answer for a screen left behind changes nothing
const FLOW = "m3_code_task"; // the neorc flow that the console's server starts a run of
const minutesLabel = (m) => (m % 60 === 0 ? `${m / 60} hour${m === 60 ? "" : "s"}` : `${m} minutes`);
const agentLabel = (a) => a.label || a.harness;
const modelLabel = (m) => m.label || `${m.model} (${m.provider})`;
const options = (items, value, label, selected) =>
  items.map((it, i) => `<option value="${esc(value(it, i))}" ${value(it, i) === selected ? "selected" : ""}>${esc(label(it))}</option>`).join("");

// The lists come from the console's catalog, or the repositories from GitHub: the repositories with their branches, the agents
// with their efforts and models, and the time limits. The form offers nothing else, and the
// console's server checks each value again.
function codeTaskScreen() {
  const mine = shown;
  const from = byId[params().from];
  view.innerHTML = `
    <header class="page"><h1>+ Code Task</h1></header>
    <p class="muted">An agent changes a repository from a branch, and the worker opens its work as a draft pull request.</p>
    <p class="conn muted small" id="conn" role="status">Reading the lists…</p>
    <div id="code-task"></div>`;
  Promise.all([api("config"), api("code-task/options")]).then(
    ([config, lists]) => mine === shown && codeTaskForm(config, lists, from),
    (e) => {
      if (mine !== shown) return;
      const el = view.querySelector("#conn");
      el.textContent = e.message;
      el.classList.add("st-warn");
    }
  );
}

function codeTaskForm(config, lists, from) {
  const conn = view.querySelector("#conn");
  const notes = [];
  if (!config.neorc_configured) notes.push("No neorc manager is configured: a code task fails until M3_FACTORY_CONSOLE_NEORC_URL is set.");
  if (!config.catalog_configured) notes.push("The console lists no repository or no agent: set M3_FACTORY_CONSOLE_CATALOG_FILE.");
  conn.textContent = notes.join(" ") || "Runs start on neorc's manager.";
  conn.classList.toggle("st-warn", notes.length > 0);

  const repos = lists.repositories;
  const agents = lists.agents;
  const startRepo = repos.find((r) => r.name === from?.repository) ?? repos[0];
  view.querySelector("#code-task").innerHTML = `
    ${from ? `<p class="muted">The repository and the prompt of ${taskLink(from.id)}, ready to run again.</p>` : ""}
    <div class="grid2 submit">
      <form class="card form" novalidate>
        <div class="row2">
          <div class="field">
            <label for="ct-repository">Repository</label>
            <select name="repository" id="ct-repository" ${repos.length ? "" : "disabled"}>${options(repos, (r) => r.name, (r) => r.name, startRepo?.name)}</select>
          </div>
          <div class="field">
            <label for="ct-branch">Starting branch</label>
            <select name="base_branch" id="ct-branch"></select>
          </div>
        </div>
        <div class="field">
          <label for="ct-prompt">Task description</label>
          <textarea id="ct-prompt" name="prompt" rows="8" aria-describedby="ct-prompt-hint"
            placeholder="What should the agent change, and how will it know the change works?">${esc(from?.prompt ?? "")}</textarea>
          <span class="hint" id="ct-prompt-hint">The agent reads it as its task, and commits its work on the task's branch.</span>
        </div>
        <div class="row2">
          <div class="field">
            <label for="ct-agent">Agent</label>
            <select name="harness" id="ct-agent" ${agents.length ? "" : "disabled"}>${options(agents, (a) => a.harness, agentLabel, agents[0]?.harness)}</select>
          </div>
          <div class="field">
            <label for="ct-model">Model</label>
            <select name="model" id="ct-model"></select>
          </div>
        </div>
        <div class="row2">
          <div class="field">
            <label for="ct-effort">Reasoning effort</label>
            <select name="reasoning_effort" id="ct-effort" aria-describedby="ct-effort-hint"></select>
            <span class="hint" id="ct-effort-hint"></span>
          </div>
          <div class="field">
            <label for="ct-time">Time limit</label>
            <select name="time_limit_minutes" id="ct-time" aria-describedby="ct-time-hint">${options(lists.time_limits, (m) => String(m), minutesLabel, String(lists.time_limits.includes(60) ? 60 : lists.time_limits[0]))}</select>
            <span class="hint" id="ct-time-hint">The run ends then, whatever the agent has done. The drafts take its last minute.</span>
          </div>
        </div>
        <span class="error" id="ct-error" role="alert"></span>
        <div class="formbar">
          <a class="btn ghost" href="#/tasks">Cancel</a>
          <button class="btn" type="submit" id="ct-start" ${config.catalog_configured ? "" : "disabled"}>Start code task</button>
        </div>
      </form>
      <section class="card" id="ct-side">
        <h2>Run</h2>
        <p class="muted small">The console's server starts a run of the neorc flow <span class="mono">${FLOW}</span> with these inputs, with its own secret. A neorc worker takes the run's one task.</p>
        <pre class="prompt-box" id="ct-preview"></pre>
        <div id="ct-started"></div>
      </section>
    </div>`;

  const form = view.querySelector("form");
  const el = form.elements;
  const err = view.querySelector("#ct-error");
  const repo = () => repos.find((r) => r.name === el.repository.value);
  const agent = () => agents.find((a) => a.harness === el.harness.value);
  // With GitHub's list, a repository comes with its default branch alone: the rest load when a
  // person picks it, once per repository.
  const fetched = {};
  const putBranches = (branches, wanted) => {
    el.base_branch.innerHTML = options(branches, (b) => b, (b) => b, branches.includes(wanted) ? wanted : branches[0]);
  };
  const fillBranches = (wanted) => {
    const name = el.repository.value;
    putBranches(fetched[name] ?? repo()?.branches ?? [], wanted);
    if (config.repositories_from !== "github" || fetched[name] || !name) return;
    api(`code-task/branches?repository=${encodeURIComponent(name)}`).then(
      (answer) => {
        fetched[name] = answer.branches;
        if (el.repository.value !== name) return;
        putBranches(answer.branches, el.base_branch.value);
        show();
      },
      (e) => { err.textContent = `The branches of ${name}: ${e.message}`; }
    );
  };
  const fillAgent = () => {
    const a = agent();
    el.model.innerHTML = options(a?.models ?? [], (m, i) => String(i), modelLabel, "0");
    const efforts = a?.efforts ?? [];
    el.reasoning_effort.innerHTML = `<option value="">The agent's default</option>` + options(efforts, (x) => x, (x) => x, "");
    el.reasoning_effort.disabled = efforts.length === 0;
    view.querySelector("#ct-effort-hint").textContent = efforts.length ? "" : "This agent takes no effort.";
  };
  // The body of POST /api/code-tasks. The console's server adds the deadline.
  const body = () => {
    const model = agent()?.models[Number(el.model.value)];
    return {
      repository: el.repository.value,
      base_branch: el.base_branch.value,
      prompt: el.prompt.value.trim(),
      harness: el.harness.value,
      model_provider: model?.provider ?? "",
      model: model?.model ?? "",
      reasoning_effort: el.reasoning_effort.value,
      time_limit_minutes: Number(el.time_limit_minutes.value),
    };
  };
  const show = () => {
    const { time_limit_minutes, ...inputs } = body();
    const deadline = new Date(Date.now() + time_limit_minutes * 60000).toISOString().replace(/\.\d{3}Z$/, "Z");
    const sent = { inputs: { ...inputs, deadline: { $datetime: deadline } } };
    view.querySelector("#ct-preview").textContent = `POST /neorc/flows/${FLOW}/runs\n\n${JSON.stringify(sent, null, 2)}`;
  };

  fillBranches(from?.baseBranch);
  fillAgent();
  show();
  el.repository.onchange = () => { fillBranches(el.base_branch.value); show(); };
  el.harness.onchange = () => { fillAgent(); show(); };
  form.addEventListener("input", show);
  form.addEventListener("change", show);

  form.onsubmit = async (e) => {
    e.preventDefault();
    const sent = body();
    if (!sent.prompt) {
      err.textContent = "Describe the task: the agent reads it as its task.";
      el.prompt.setAttribute("aria-invalid", "true");
      el.prompt.focus();
      return;
    }
    el.prompt.setAttribute("aria-invalid", "false");
    err.textContent = "";
    const start = view.querySelector("#ct-start");
    start.disabled = true;
    start.textContent = "Starting…";
    try {
      const run = await api("code-tasks", { method: "POST", body: JSON.stringify(sent) });
      view.querySelector("#ct-started").innerHTML = startedRun(run, sent);
      toast(`Run ${run.run_id} started.`);
    } catch (x) {
      err.textContent = x.message;
    } finally {
      start.disabled = false;
      start.textContent = "Start code task";
    }
  };
}

// The hook of a browser test: #run-started carries data-run-id.
function startedRun(run, sent) {
  return `
    <section class="started" id="run-started" data-testid="run-started" data-run-id="${esc(run.run_id)}" role="status">
      <h3>Run started</h3>
      <dl>
        <dt>run</dt><dd class="mono">${esc(run.run_id)}</dd>
        <dt>status</dt><dd>${esc(run.status || "—")}</dd>
        <dt>repository</dt><dd class="mono">${esc(sent.repository)}, from ${esc(sent.base_branch)}</dd>
        <dt>branch</dt><dd class="mono">${esc(run.branch)}</dd>
        <dt>deadline</dt><dd>${clock(run.deadline)}</dd>
      </dl>
      ${run.run_url ? `<p><a class="btn ghost" href="${esc(run.run_url)}" target="_blank" rel="noopener noreferrer">Open the run in neorc</a></p>` : ""}
    </section>`;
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

// ---------- extensions ----------

// The screens of the extensions' packs (docs/architecture/extensions.md). Each is an ES module of
// its pack, which exports mount(root, host); mount may return a function that unmounts it.
let extensionScreens = [];
let leaveScreen = null; // the unmount of the extension's screen on show, if it gave one

function extensionNav() {
  const nav = document.querySelector(".nav");
  nav.querySelectorAll("a[data-extension]").forEach((a) => a.remove());
  for (const s of extensionScreens) {
    const a = document.createElement("a");
    a.href = `#/x/${encodeURIComponent(s.pack)}/${encodeURIComponent(s.id)}`;
    a.dataset.top = `x/${s.pack}/${s.id}`;
    a.dataset.extension = "";
    a.textContent = s.title;
    nav.append(a);
  }
}

// What a screen may do in the console. Its runs go through the console's server, which starts
// the flows its manifest names alone.
function consoleHost(s) {
  return Object.freeze({
    screen: Object.freeze({ pack: s.pack, id: s.id, title: s.title, flows: Object.freeze([...s.flows]) }),
    startRun: (flow, inputs) =>
      api(`flows/${encodeURIComponent(flow)}/runs`, { method: "POST", body: JSON.stringify({ inputs }) }),
    datetime: (when) => ({ $datetime: new Date(when).toISOString() }),
    toast,
    runLink(run) {
      if (!run?.run_url) return null;
      const a = document.createElement("a");
      a.className = "btn ghost";
      a.href = run.run_url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = "Open the run in neorc";
      return a;
    },
  });
}

async function extensionScreen(pack, id) {
  const mine = shown;
  const s = extensionScreens.find((x) => x.pack === pack && x.id === id);
  if (!s) {
    view.innerHTML = `<header class="page"><h1>Screen not found</h1></header><p class="muted">No extension has this screen.</p>`;
    return;
  }
  view.innerHTML = `<header class="page"><h1>${esc(s.title)}</h1></header><div class="extension" data-testid="extension-screen"></div>`;
  const root = view.querySelector(".extension");
  for (const href of s.styles) {
    if (![...document.querySelectorAll("link[data-extension]")].some((l) => l.getAttribute("href") === href)) {
      const link = Object.assign(document.createElement("link"), { rel: "stylesheet", href });
      link.dataset.extension = "";
      document.head.append(link);
    }
  }
  try {
    const module = await import(s.module);
    if (mine !== shown) return;
    const left = await module.mount(root, consoleHost(s));
    if (mine !== shown) return typeof left === "function" && left();
    if (typeof left === "function") leaveScreen = left;
  } catch (e) {
    if (mine !== shown) return;
    console.error(e);
    root.innerHTML = `<p class="st-warn">This screen failed to load: ${esc(e.message)}</p>`;
  }
}

// ---------- router ----------

function route() {
  shown++;
  if (leaveScreen) {
    try { leaveScreen(); } catch (e) { console.error(e); }
    leaveScreen = null;
  }
  const path = location.hash.slice(1).split("?")[0] || "/";
  const [, top = "", id, part] = path.split("/").map(decodeURIComponent);
  const section = top === "x" ? `x/${id}/${part}` : top || "queues";
  document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("on", a.dataset.top === section));
  document.querySelector(".profile")?.classList.toggle("on", section === "preferences");
  if (top === "tasks" && id) taskScreen(id);
  else if (top === "tasks") tasksScreen();
  else if (top === "code-task") codeTaskScreen();
  else if (top === "workers") workersScreen();
  else if (top === "preferences") preferencesScreen();
  else if (top === "x") extensionScreen(id, part);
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
// The screens come after the first paint: the console works without them.
api("extensions").then(
  (r) => {
    extensionScreens = Array.isArray(r.screens) ? r.screens : [];
    extensionNav();
    if (location.hash.startsWith("#/x/")) route();
  },
  (e) => console.warn("The extensions' screens are not listed:", e.message)
);
window.addEventListener("hashchange", route);
let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => document.querySelector(".chart") && route(), 150);
});
route();
