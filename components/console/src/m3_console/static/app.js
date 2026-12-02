// neorc's statuses of a task, in the order of its life.
const STATES = ["pending", "received", "running", "succeeded", "failed"];
const view = document.getElementById("view");

// Who is signed in, from oneberth-access's GET /auth/session: null for nobody. Without
// oneberth-access the console has no sign-in, and `signInOn` is false.
let me = null, signInOn = false, signIn = null, signOut = null;

async function whoAmI() {
  try { signInOn = (await api("config")).sign_in === true; } catch (e) { signInOn = false; }
  if (!signInOn) return;
  const helper = await import(String(new URL("../auth/oneberth.js", location.href)));
  ({ signIn, signOut } = helper);
  const { principal } = await helper.session();
  me = principal && { name: principal.name, email: principal.email ?? "", role: principal.roles.join(", ") };
}

function signInScreen() {
  view.innerHTML = `
    <header class="page"><h1>Sign in</h1></header>
    <p class="muted">Sign in to see the queues and the tasks, and to start code tasks.</p>
    <p><button class="btn" id="sign-in">Sign in</button></p>`;
  view.querySelector("#sign-in").onclick = () => signIn();
}

// neorc's queues and tasks, through the console's API. neorc reports no workers yet.
let queues = [], tasks = [], byId = {}, loadError = "", loaded = false;
const workers = [];

async function load() {
  try {
    const [q, t] = await Promise.all([api("queues"), api("tasks")]);
    queues = q.queues;
    tasks = t.tasks;
    byId = { ...byId, ...Object.fromEntries(tasks.map((x) => [x.id, { ...byId[x.id], ...x }])) };
    loadError = "";
  } catch (e) {
    loadError = e.message;
  }
  loaded = true;
}

const loadNote = () =>
  loadError ? `<p class="st-warn" role="status">neorc could not be read: ${esc(loadError)}</p>`
  : loaded ? "" : '<p class="muted small" role="status">Reading neorc…</p>';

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

// A person's preferences, kept in this browser. theme-boot.js reads the same key before the
// first paint.
const PREFS_KEY = "m3-prefs";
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
const created = (t) => t.created_at;

const badge = (t) => `<span class="badge s-${esc(t.status)}">${esc(t.status)}</span>`;

const taskLink = (id) => `<a class="mono" href="#/tasks/${encodeURIComponent(id)}" title="${esc(id)}">${esc(String(id).slice(0, 8))}</a>`;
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

// The figures of one queue. Completed and errors count the tasks that ended in the
// last hour, succeeded or failed. Running counts the received tasks and the running ones.
const HOUR = 3600 * 1000;
function queueStats(q) {
  const mine = tasks.filter((t) => t.queue === q.name);
  const recent = mine.filter((t) => t.finished_at && Date.now() - Date.parse(t.finished_at) <= HOUR);
  return {
    name: q.name,
    queued: mine.filter((t) => t.status === "pending").length,
    running: mine.filter((t) => t.status === "received" || t.status === "running").length,
    completed: recent.filter((t) => t.status === "succeeded").length,
    errors: recent.filter((t) => t.status === "failed").length,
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
  if (!stats.length) return `<section class="card chart"><h2>Queued tasks by queue</h2><div class="chart-box"><p class="muted">No queues yet.</p></div></section>`;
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
    ${loadNote()}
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
    .filter((t) => !p.state || t.status === p.state)
    .filter((t) => !p.q || `${t.id} ${t.run_id ?? ""} ${t.flow ?? ""} ${t.handler ?? ""}`.toLowerCase().includes(p.q.toLowerCase()));
  const cols = [
    { k: "id", label: "task", get: (t) => t.id, cell: (t) => taskLink(t.id) },
    { k: "created", label: "created at", get: (t) => (created(t) ? Date.parse(created(t)) : null), cell: (t) => `<span class="nowrap">${clock(created(t))}</span> <span class="muted small">${ago(created(t))}</span>` },
    { k: "queue", label: "queue", get: (t) => t.queue, cell: (t) => (t.queue ? queueLink(t.queue) : '<span class="muted">—</span>') },
    { k: "flow", label: "flow", get: (t) => t.flow ?? null, cell: (t) => (t.flow ? esc(t.flow) : '<span class="muted">—</span>') },
    { k: "handler", label: "handler", get: (t) => t.handler ?? null, cell: (t) => `<span class="mono">${esc(t.handler)}</span>` },
    { k: "state", label: "status", get: (t) => STATES.indexOf(t.status), cell: badge },
  ];
  const { sorted, head, body } = sortable(list, cols, p, { sort: "created", dir: "desc" });
  const pages = Math.max(1, Math.ceil(sorted.length / PAGE));
  const page = Math.min(pages, Math.max(1, Number(p.page) || 1));
  const from = (page - 1) * PAGE;
  const rows = body.slice(from, from + PAGE).map((cells, i) => `<tr data-href="#/tasks/${sorted[from + i].id}">${cells}</tr>`).join("");

  view.innerHTML = `
    <header class="page"><h1>Tasks</h1><a class="btn" href="#/code-task">+ Code Task</a></header>
    ${loadNote()}
    <section class="card">
      <div class="filters">
        <input id="q" type="search" placeholder="Search id, run, flow, handler" value="${esc(p.q)}">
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
  const mine = shown;
  if (!byId[id]?.inputs) view.innerHTML = `<nav class="crumbs"><a href="#/tasks">Tasks</a> / <span class="mono">${esc(id)}</span></nav><p class="muted small" role="status">Reading neorc…</p>`;
  else taskView(byId[id]);
  api(`tasks/${encodeURIComponent(id)}`).then(
    (t) => {
      // What "Run again" takes from a code task's inputs.
      const repo = t.inputs?.repositories?.[0];
      const task = { ...t, repository: t.inputs?.repository ?? repo?.name, baseBranch: t.inputs?.base_branch ?? repo?.base_branch, prompt: t.inputs?.prompt };
      byId[id] = task;
      if (mine === shown) taskView(task);
    },
    (e) => {
      if (mine !== shown) return;
      view.innerHTML = e.status === 404
        ? `<header class="page"><h1>Task not found</h1></header><p><a href="#/tasks">Back to the tasks</a></p>`
        : `<nav class="crumbs"><a href="#/tasks">Tasks</a> / <span class="mono">${esc(id)}</span></nav><p class="st-warn" role="status">neorc could not be read: ${esc(e.message)}</p>`;
    }
  );
}

const json = (v) => esc(JSON.stringify(v, null, 2));
const leased = (t) => t.status === "received" || t.status === "running";

function taskView(t) {
  const timeline = [
    ["published", t.created_at], ["started", t.started_at], [t.status === "failed" ? "failed" : "succeeded", t.finished_at],
  ].filter(([, at]) => at);
  view.innerHTML = `
    <nav class="crumbs"><a href="#/tasks">Tasks</a> / <span class="mono">${esc(t.id)}</span></nav>
    <header class="page">
      <h1><span class="mono">${esc(t.id)}</span> ${badge(t)}</h1>
      <div class="actions">
        ${t.run_url ? `<a class="btn ghost" href="${esc(t.run_url)}" target="_blank" rel="noopener">Open the run in neorc</a>` : ""}
        ${t.prompt && t.repository ? `<a class="btn ghost" href="#/code-task?from=${encodeURIComponent(t.id)}">Run again</a>` : ""}
      </div>
    </header>

    <div class="grid2">
      <section class="card">
        <h2>Task</h2>
        <dl>
          <dt>queue</dt><dd>${t.queue ? queueLink(t.queue) : "—"}</dd>
          <dt>handler</dt><dd class="mono">${esc(t.handler)}</dd>
          <dt>run</dt><dd class="mono">${esc(t.run_id)}</dd>
          <dt>attempts</dt><dd>${esc(t.attempts)}</dd>
          <dt>created at</dt><dd>${clock(t.created_at)}</dd>
          ${leased(t) ? `<dt>lease ends</dt><dd data-ago="${esc(t.lease_expires_at)}">${ago(t.lease_expires_at)}</dd>` : ""}
        </dl>
        <h3>Inputs</h3><pre class="prompt-box">${json(t.inputs ?? {})}</pre>
      </section>

      <section class="card">
        <h2>Result</h2>
        ${
          t.error ? `<pre class="err-box">${esc(t.error)}</pre>`
          : t.result != null ? `<pre class="prompt-box">${json(t.result)}</pre>`
          : '<p class="muted">No result yet.</p>'
        }
        <h3>Timeline</h3>
        <ol class="timeline">
          ${timeline.map(([what, at]) => `<li><span>${what}</span><span class="muted small">${clock(at)}</span></li>`).join("")}
        </ol>
      </section>
    </div>`;
}

// ---------- my runs ----------

// neorc's statuses of a run.
const RUN_STATES = ["active", "succeeded", "failed", "cancelled"];

// The runs that neorc records as started by the person signed in, through the console's API.
// `more` is the `before` of the next page, and `deeper` says a person asked for one.
const noRuns = (status) => ({ status, runs: [], more: null, deeper: false, starter: null, error: "", loaded: false, reading: false });
let myRuns = noRuns("");
const runStatus = () => (RUN_STATES.includes(params().status) ? params().status : "");
const myRunsPath = (status, more) =>
  `my-runs?${new URLSearchParams({ ...(status && { status }), ...more })}`;

// The newest runs again: their statuses now, and the runs started since. The answer replaces
// what it covers of the loaded runs, and the older ones stay.
async function loadMyRuns() {
  const status = runStatus();
  if (myRuns.status !== status) myRuns = noRuns(status);
  const mine = myRuns;
  try {
    const a = await api(myRunsPath(status, { limit: Math.min(100, Math.max(PAGE, mine.runs.length)) }));
    if (mine !== myRuns) return;
    const fresh = new Set(a.runs.map((r) => r.id));
    const last = Date.parse(a.runs.at(-1)?.created_at);
    // The answer covers every run when neorc holds no older one, and the runs since its last one.
    const covered = (r) => !a.next || Date.parse(r.created_at) > last;
    mine.runs = [...a.runs, ...mine.runs.filter((r) => !fresh.has(r.id) && !covered(r))];
    if (!mine.deeper || !a.next) mine.more = a.next;
    mine.starter = a.starter;
    mine.error = "";
  } catch (e) {
    if (mine === myRuns) mine.error = e.message;
  }
  mine.loaded = true;
}

// The page of runs before the loaded ones.
async function olderRuns() {
  const mine = myRuns;
  if (!mine.more || mine.reading) return;
  mine.reading = true;
  myRunsScreen();
  try {
    const a = await api(myRunsPath(mine.status, { limit: PAGE, before: mine.more }));
    const known = new Set(mine.runs.map((r) => r.id));
    mine.runs = [...mine.runs, ...a.runs.filter((r) => !known.has(r.id))];
    mine.more = a.next;
    mine.deeper = true;
    mine.error = "";
  } catch (e) {
    mine.error = e.message;
  }
  mine.reading = false;
  if (mine === myRuns && location.hash.startsWith("#/my-runs")) myRunsScreen();
}

function took(from, to) {
  const s = Math.max(0, Math.round((Date.parse(to) - Date.parse(from)) / 1000));
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

// What a run is about: a code task's description, or the first text among its inputs.
const runAbout = (r) => r.inputs.prompt ?? r.inputs.pull_request ?? Object.entries(r.inputs).find(([k, v]) => k !== "repository" && typeof v === "string" && v)?.[1] ?? "";

function myRunsScreen() {
  const p = params();
  const m = myRuns.status === runStatus() ? myRuns : noRuns(runStatus());
  const runLink = (r) => {
    const id = `<span class="mono" title="${esc(r.id)}">${esc(String(r.id).slice(0, 8))}</span>`;
    return r.run_url ? `<a href="${esc(r.run_url)}" target="_blank" rel="noopener noreferrer" aria-label="Open the run ${esc(r.id)} in neorc">${id}</a>` : id;
  };
  const cols = [
    { k: "run", label: "run", get: (r) => r.id, cell: runLink },
    { k: "started", label: "started at", get: (r) => (r.created_at ? Date.parse(r.created_at) : null), cell: (r) => `<span class="nowrap">${clock(r.created_at)}</span> <span class="muted small">${ago(r.created_at)}</span>` },
    { k: "flow", label: "flow", get: (r) => r.flow ?? null, cell: (r) => esc(r.flow) },
    { k: "about", label: "about", get: (r) => `${r.inputs.repository ?? ""} ${runAbout(r)}`.trim() || null, cls: () => "prompt",
      cell: (r) => `${r.inputs.repository ? `<span class="mono">${esc(r.inputs.repository)}</span> ` : ""}${esc(runAbout(r))}` || "—" },
    { k: "status", label: "status", get: (r) => RUN_STATES.indexOf(r.status), cell: (r) => `<span class="badge s-${esc(r.status)}" title="${esc(r.reason)}">${esc(r.status)}</span>` },
    { k: "took", label: "took", num: true, get: (r) => (r.finished_at && r.created_at ? Date.parse(r.finished_at) - Date.parse(r.created_at) : null), cell: (r) => (r.finished_at && r.created_at ? took(r.created_at, r.finished_at) : '<span class="muted">—</span>') },
  ];
  const { sorted, head, body } = sortable(m.runs, cols, p, { sort: "started", dir: "desc" });
  const whose = !m.starter ? ""
    : m.starter.kind === "user" ? "Every run that neorc records as started by you, of any flow: from this console, or from neorc itself."
    : signInOn ? `You call as a program: these are the runs that the console started as ${m.starter.id}.`
    : `Nobody signs in here: these are the runs that this console started as ${m.starter.id}, whoever asked.`;
  const note = m.error ? `<p class="st-warn" role="status">neorc could not be read: ${esc(m.error)}</p>`
    : m.loaded ? "" : '<p class="muted small" role="status">Reading neorc…</p>';
  const none = !m.loaded ? "Reading neorc…"
    : m.more ? "None of your runs among the runs read so far."
    : m.status ? `None of your runs is ${m.status}.` : "You have started no run yet.";

  view.innerHTML = `
    <header class="page"><h1>My Runs</h1><a class="btn" href="#/code-task">+ Code Task</a></header>
    <p class="muted" id="my-runs-whose">${esc(whose)}</p>
    ${note}
    <section class="card" data-testid="my-runs">
      <div class="filters">
        <div class="chips">
          <button class="chip ${!m.status ? "on" : ""}" data-status="">all</button>
          ${RUN_STATES.map((s) => `<button class="chip ${m.status === s ? "on" : ""}" data-status="${s}">${s}</button>`).join("")}
        </div>
      </div>
      <div class="scroll">
      <table class="tasks">
        <thead><tr>${head}</tr></thead>
        <tbody>${body.map((cells, i) => `<tr data-run-id="${esc(sorted[i].id)}">${cells}</tr>`).join("") || `<tr><td colspan="${cols.length}" class="muted center">${none}</td></tr>`}</tbody>
      </table>
      </div>
      <div class="pager">
        <span class="muted small">${sorted.length} run${sorted.length === 1 ? "" : "s"}${m.more ? ", and neorc holds older runs" : ""}</span>
        <span class="spacer"></span>
        ${m.more ? `<button class="btn ghost" id="older-runs" ${m.reading ? "disabled" : ""}>${m.reading ? "Reading…" : "Older runs"}</button>` : ""}
      </div>
    </section>`;

  bindSort(p);
  view.querySelectorAll(".chip").forEach((b) => (b.onclick = () => setParams({ ...p, status: b.dataset.status })));
  view.querySelector("#older-runs")?.addEventListener("click", olderRuns);
}

// ---------- my queue ----------

// The pending tasks of the queues that the console names for My Queue: tasks that wait for a
// person, who completes each in neorc's UI.
let myQueue = { queues: [], tasks: [], error: "", loaded: false };

async function loadMyQueue() {
  try {
    const a = await api("my-queue");
    myQueue = { queues: a.queues, tasks: a.tasks, error: "", loaded: true };
  } catch (e) {
    myQueue = { ...myQueue, error: e.message, loaded: true };
  }
}

function myQueueScreen() {
  const p = params();
  const m = myQueue;
  const runLink = (t) => {
    const id = `<span class="mono" title="${esc(t.run_id)}">${esc(String(t.run_id).slice(0, 8))}</span>`;
    return t.run_url ? `<a href="${esc(t.run_url)}" target="_blank" rel="noopener noreferrer" aria-label="Open the run ${esc(t.run_id)} in neorc">${id}</a>` : id;
  };
  // The pack's screen for the task, when its flow names one; neorc's queue page otherwise.
  const open = (t) => (t.screen_url
    ? `<a class="btn" href="${esc(t.screen_url)}" title="The task ${esc(t.id)}, on its pack's screen">Open</a>`
    : t.task_url
    ? `<a class="btn ghost" href="${esc(t.task_url)}" target="_blank" rel="noopener noreferrer" title="The task ${esc(t.id)}, on its queue's page">Open in neorc</a>`
    : '<span class="muted">—</span>');
  const cols = [
    { k: "waiting", label: "waiting since", get: (t) => (t.created_at ? Date.parse(t.created_at) : null), cell: (t) => `<span class="nowrap">${clock(t.created_at)}</span> <span class="muted small">${ago(t.created_at)}</span>` },
    { k: "flow", label: "flow", get: (t) => t.flow ?? null, cell: (t) => esc(t.flow ?? "—") },
    { k: "task", label: "task", get: (t) => t.handler ?? null, cls: () => "prompt", cell: (t) => esc(t.handler ?? "") || "—" },
    { k: "run", label: "run", get: (t) => t.run_id, cell: runLink },
    { k: "open", label: "complete", get: () => null, cell: open },
  ];
  const { sorted, head, body } = sortable(m.tasks, cols, p, { sort: "waiting", dir: "asc" });
  // The title and the table alone: what the table cannot show, it says in its empty row.
  const none = m.error ? `neorc could not be read: ${esc(m.error)}`
    : !m.loaded ? "Reading neorc…" : m.queues.length ? "Nothing waits for you." : "No queue is set.";

  view.innerHTML = `
    <header class="page"><h1>My Queue</h1></header>
    <section class="card" data-testid="my-queue">
      <div class="scroll">
      <table class="tasks">
        <thead><tr>${head}</tr></thead>
        <tbody>${body.map((cells, i) => `<tr data-task-id="${esc(sorted[i].id)}">${cells}</tr>`).join("") || `<tr><td colspan="${cols.length}" class="muted center">${none}</td></tr>`}</tbody>
      </table>
      </div>
      <div class="pager">
        <span class="muted small">${sorted.length} task${sorted.length === 1 ? "" : "s"} waiting</span>
      </div>
    </section>`;

  bindSort(p);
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
  if (res.status === 401 && signInOn && me) {
    me = null;
    profileMenu();
    signInScreen();
  }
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
        <div class="field">
          <label for="ct-task-branch">Task branch</label>
          <input type="text" id="ct-task-branch" name="branch" class="mono" autocomplete="off" spellcheck="false" aria-describedby="ct-task-branch-hint">
          <span class="hint" id="ct-task-branch-hint">Under m3/. The worker pushes the agent's work there by force, and opens its draft from it. It follows the description until you change it.</span>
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
        <p class="muted small">The console's server starts a run of the neorc flow <span class="mono">${FLOW}</span> with these inputs, with its own secret${me ? ", in your name" : ""}. A neorc worker takes the run's one task.</p>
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
  // The task's branch: m3/, a few words of the description, and a suffix of this form's own, so
  // two tasks of one description take two branches. A person's own name for it stays.
  const suffix = Array.from(crypto.getRandomValues(new Uint8Array(2)), (b) => b.toString(16).padStart(2, "0")).join("");
  let branchEdited = false;
  const proposeBranch = () => {
    if (branchEdited) return;
    const words = el.prompt.value.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim().split(" ").filter(Boolean);
    const slug = words.slice(0, 5).join("-").slice(0, 40).replace(/-+$/, "");
    el.branch.value = `m3/${slug || "task"}-${suffix}`;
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
      branch: el.branch.value.trim(),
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
  proposeBranch();
  show();
  el.prompt.addEventListener("input", proposeBranch);
  el.branch.addEventListener("input", () => { branchEdited = el.branch.value.trim() !== ""; if (!branchEdited) proposeBranch(); });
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
    if (!/^m3\/[A-Za-z0-9_]/.test(sent.branch)) {
      err.textContent = "Name the task's branch under m3/, such as m3/fix-login.";
      el.branch.setAttribute("aria-invalid", "true");
      el.branch.focus();
      return;
    }
    el.branch.setAttribute("aria-invalid", "false");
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
      <p class="actions">
        ${run.run_url ? `<a class="btn ghost" href="${esc(run.run_url)}" target="_blank" rel="noopener noreferrer">Open the run in neorc</a>` : ""}
        <a class="btn ghost" href="#/my-runs">See My Runs</a>
      </p>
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
    <p class="muted small">neorc reports no workers yet, so this list stays empty. A worker without a heartbeat for more than ${LATE} s shows as late. CPU and memory meters turn amber at 70% and red at 90%.</p>`;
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
    ${me ? `<section class="card profile-card">
      <span class="avatar lg">${initials(me.name)}</span>
      <div><div class="pname">${esc(me.name)}</div><div class="muted">${[me.email, me.role].filter(Boolean).map(esc).join(" · ")}</div></div>
    </section>` : ""}
    <section class="card">
      <h2>Theme</h2>
      <p class="muted small">Your theme applies in this browser.</p>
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
  if (!me) {
    box.innerHTML = signInOn
      ? '<button class="btn ghost" data-signin>Sign in</button>'
      : '<span class="muted small">Sign-in is off: anyone who reaches the console uses it.</span>';
    box.querySelector("[data-signin]")?.addEventListener("click", () => signIn());
    return;
  }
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
  menu.querySelector("[data-signout]").onclick = () => { set(false); signOut().catch((e) => toast(e.message)); };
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
    // A screen off the menu opens from a link alone, such as a task's in My Queue.
    if (s.menu === false) continue;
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
    params: Object.freeze(params()),
    user: me ? Object.freeze({ name: me.name, email: me.email }) : null,
    task: (id) => api(`tasks/${encodeURIComponent(id)}`),
    completeTask: (id, result) =>
      api(`tasks/${encodeURIComponent(id)}/complete`, { method: "POST", body: JSON.stringify({ result }) }),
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

// A screen of neorc's queues and tasks, or of a person's runs: shown with what the console has,
// then again once neorc answers. It reads neorc again every 5 s, with `read`, and shows the
// answer unless the person is typing.
const REFRESH_MS = 5000;
let refreshTimer;
function listScreen(screen, read = load) {
  const mine = shown;
  screen();
  const again = () =>
    read().then(() => {
      if (mine !== shown) return;
      if (!view.contains(document.activeElement) || !document.activeElement.matches("input, select")) {
        screen();
        view.querySelectorAll("[data-w]").forEach((el) => (el.style.width = `${el.dataset.w}%`));
      }
      clearTimeout(refreshTimer);
      refreshTimer = setTimeout(() => mine === shown && again(), REFRESH_MS);
    });
  again();
}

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
  if (signInOn && !me) {
    signInScreen();
    return;
  }
  if (top === "tasks" && id) taskScreen(id);
  else if (top === "tasks") listScreen(tasksScreen);
  else if (top === "code-task") codeTaskScreen();
  else if (top === "my-runs") listScreen(myRunsScreen, loadMyRuns);
  else if (top === "my-queue") listScreen(myQueueScreen, loadMyQueue);
  else if (top === "workers") listScreen(workersScreen);
  else if (top === "preferences") preferencesScreen();
  else if (top === "x") extensionScreen(id, part);
  else listScreen(queuesScreen);
  view.querySelectorAll("[data-w]").forEach((el) => (el.style.width = `${el.dataset.w}%`));
  view.focus({ preventScroll: true });
}

// Live bits: relative times and the lease bar tick without a re-render.
setInterval(() => {
  document.querySelectorAll("[data-ago]").forEach((el) => {
    const iso = el.dataset.ago;
    if (!iso) return;
    const txt = ago(iso);
    el.textContent = el.classList.contains("muted") ? `(${txt})` : txt;
  });
}, 1000);

// A row with data-href opens it, unless the click was on a link or a button inside the row.
view.addEventListener("click", (e) => {
  const row = e.target.closest("tr[data-href]");
  if (row && !e.target.closest("a, button")) location.hash = row.dataset.href;
});

// Who is signed in first: the screens and their data need it.
await whoAmI();
profileMenu();
// The screens come after the first paint: the console works without them.
(signInOn && !me ? Promise.reject(new Error("nobody is signed in")) : api("extensions")).then(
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
