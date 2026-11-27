import { queues, workers, tasks, events, logs } from "./data.js";

const STATES = ["waiting", "queued", "leased", "finished", "delivered"];
const byId = Object.fromEntries(tasks.map((t) => [t.id, t]));
const view = document.getElementById("view");

// The parts of a theme that CSS cannot reach: how the graph routes its edges and shapes its
// nodes. The colours, fonts and corners live in style.css ("studio") and themes.css.
//   edge:    "bezier" | "step" (square, with corners of radius `bend`) | "straight"
//   rx:      the corner radius of a node
//   head:    a header band on each node
//   handles: a dot where an edge meets a node
//   animate: dashes that run along the edges into a leased task
export const THEMES = {
  studio:    { label: "Studio",    note: "The base theme. Follows the system's light or dark mode.", edge: "bezier", rx: 8, head: false, handles: false, animate: false },
  telemetry: { label: "Telemetry", note: "Deep navy, cyan signal, monospace labels, dot grid, square-routed edges.", edge: "step", bend: 8, rx: 4, head: false, handles: true, animate: true },
  ember:     { label: "Ember",     note: "Charcoal with a coral glow; rounded and warm, for investigation canvases.", edge: "bezier", rx: 14, head: false, handles: false, animate: false },
  neon:      { label: "Neon",      note: "Glass panels on near-black, violet handles, live edges that flow.", edge: "bezier", rx: 16, head: false, handles: true, animate: true },
  schematic: { label: "Schematic", note: "Paper and ink: square corners, thick rules, hard shadows, mint headers.", edge: "step", bend: 0, rx: 0, head: true, handles: false, animate: false },
  amber:     { label: "Amber",     note: "Cream paper, honey accents, soft rounded cards: a friendly desktop app.", edge: "bezier", rx: 18, head: false, handles: false, animate: false },
  clean:     { label: "Clean",     note: "Crisp white, electric blue, large type, faint dots: enterprise SaaS.", edge: "straight", rx: 12, head: false, handles: true, animate: false },
};
const themeId = () => (THEMES[document.documentElement.dataset.theme] ? document.documentElement.dataset.theme : "studio");
const theme = () => THEMES[themeId()];

function setTheme(id) {
  if (id === "studio") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = id;
  try { localStorage.setItem("m3-theme", id); } catch (e) {}
  route();
}

const picker = document.getElementById("theme");
picker.innerHTML = Object.entries(THEMES).map(([id, t]) => `<option value="${id}">${t.label}</option>`).join("");
picker.value = themeId();
picker.onchange = () => setTheme(picker.value);

function edgePath(x1, y1, x2, y2) {
  const th = theme();
  const mx = (x1 + x2) / 2;
  if (th.edge === "straight") return `M${x1},${y1} L${x2},${y2}`;
  if (th.edge === "step") {
    const r = Math.min(th.bend ?? 0, Math.abs(y2 - y1) / 2, Math.abs(mx - x1));
    if (r === 0 || y1 === y2) return `M${x1},${y1} H${mx} V${y2} H${x2}`;
    const dy = y2 > y1 ? 1 : -1;
    return `M${x1},${y1} H${mx - r} Q${mx},${y1} ${mx},${y1 + dy * r} V${y2 - dy * r} Q${mx},${y2} ${mx + r},${y2} H${x2}`;
  }
  return `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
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

function outcome(t) {
  if (!t.result) return "";
  return t.result.status === "success" ? "ok" : "err";
}

const badge = (t) =>
  `<span class="badge s-${t.state} ${outcome(t)}">${t.state}${t.result?.error ? " · error" : ""}</span>`;

const taskLink = (id) => `<a class="mono" href="#/tasks/${id}">${id}</a>`;

function params() {
  const q = location.hash.split("?")[1] || "";
  return Object.fromEntries(new URLSearchParams(q));
}

function setParams(p) {
  const base = location.hash.split("?")[0] || "#/";
  const q = new URLSearchParams(Object.entries(p).filter(([, v]) => v)).toString();
  location.hash = q ? `${base}?${q}` : base;
}

// ---------- screens ----------

function queuesScreen() {
  const p = params();
  const counts = (q) => Object.fromEntries(STATES.map((s) => [s, tasks.filter((t) => t.queue === q && t.state === s).length]));

  const cards = queues
    .map((q) => {
      const c = counts(q.name);
      const busy = workers.filter((w) => w.queue === q.name && w.task).length;
      return `
      <a class="card qcard ${p.queue === q.name ? "sel" : ""}" href="#/?queue=${p.queue === q.name ? "" : q.name}">
        <div class="qhead"><h3>${q.name}</h3><span class="muted small">${q.delivery} · ${q.store}</span></div>
        <div class="counts">
          ${STATES.map((s) => `<div><span class="num s-${s}-fg">${c[s]}</span><span class="lbl">${s}</span></div>`).join("")}
        </div>
        <div class="bar">${STATES.map((s) => `<i class="s-${s}" style="flex:${c[s]}"></i>`).join("")}</div>
        <div class="muted small">${busy} of ${q.workers} workers busy</div>
      </a>`;
    })
    .join("");

  const rows = tasks
    .filter((t) => !p.queue || t.queue === p.queue)
    .filter((t) => !p.state || t.state === p.state)
    .filter((t) => !p.q || `${t.id} ${t.repository} ${t.prompt}`.toLowerCase().includes(p.q.toLowerCase()))
    .map(
      (t) => `
      <tr onclick="location.hash='#/tasks/${t.id}'">
        <td>${taskLink(t.id)}</td>
        <td>${badge(t)}</td>
        <td>${esc(t.queue)}</td>
        <td><span class="mono">${esc(t.repository)}</span><span class="muted"> @ ${esc(t.baseBranch)}</span></td>
        <td class="prompt">${esc(t.prompt)}</td>
        <td>${t.flow ? `<a href="#/graph?flow=${t.flow}" onclick="event.stopPropagation()">${t.flow}</a>` : '<span class="muted">—</span>'}</td>
        <td class="mono">${esc(t.worker ?? "—")}</td>
        <td data-ago="${t.state === "leased" ? t.leaseEnd : ""}">${t.state === "leased" ? `lease ${ago(t.leaseEnd)}` : `<span class="muted">${ago(t.published)}</span>`}</td>
      </tr>`
    )
    .join("");

  view.innerHTML = `
    <header class="page"><h1>Queues</h1><button class="btn" onclick="alert('Mock: opens a form for POST /tasks')">Publish a task</button></header>
    <section class="cards">${cards}</section>
    <section class="card">
      <div class="filters">
        <input id="q" type="search" placeholder="Search id, repository, prompt" value="${esc(p.q)}">
        <div class="chips">
          <button class="chip ${!p.state ? "on" : ""}" data-state="">all</button>
          ${STATES.map((s) => `<button class="chip ${p.state === s ? "on" : ""}" data-state="${s}">${s}</button>`).join("")}
        </div>
      </div>
      <div class="scroll">
      <table class="tasks">
        <thead><tr><th>task</th><th>state</th><th>queue</th><th>repository</th><th>prompt</th><th>flow</th><th>worker</th><th>time</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="8" class="muted center">No task matches.</td></tr>'}</tbody>
      </table>
      </div>
    </section>`;

  view.querySelectorAll(".chip").forEach((b) => (b.onclick = () => setParams({ ...p, state: b.dataset.state })));
  const q = view.querySelector("#q");
  q.onchange = () => setParams({ ...p, q: q.value });
}

function taskScreen(id) {
  const t = byId[id];
  if (!t) {
    view.innerHTML = `<header class="page"><h1>Task not found</h1></header><p><a href="#/">Back to the queues</a></p>`;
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
    <nav class="crumbs"><a href="#/?queue=${t.queue}">${t.queue}</a> / <span class="mono">${t.id}</span></nav>
    <header class="page">
      <h1><span class="mono">${t.id}</span> ${badge(t)}</h1>
      <div class="actions">
        ${t.flow ? `<a class="btn ghost" href="#/graph?flow=${t.flow}&sel=${t.id}">Show in graph</a>` : ""}
        <button class="btn ghost" onclick="alert('Mock: publishes the same inputs as a new task')">Run again</button>
      </div>
    </header>

    <div class="grid2">
      <section class="card">
        <h2>Inputs</h2>
        <dl>
          <dt>repository</dt><dd class="mono">${esc(t.repository)}</dd>
          <dt>base branch</dt><dd class="mono">${esc(t.baseBranch)}</dd>
          <dt>deadline</dt><dd>${t.deadline ? `${new Date(t.deadline).toLocaleTimeString()} <span class="muted" data-ago="${t.deadline}">(${ago(t.deadline)})</span>` : "—"}</dd>
          <dt>flow</dt><dd>${t.flow ?? "—"}</dd>
          <dt>after</dt><dd>${t.after.map(taskLink).join(" ") || "—"}</dd>
          <dt>before</dt><dd>${dependents.map((d) => taskLink(d.id)).join(" ") || "—"}</dd>
        </dl>
        <h3>Prompt</h3>
        <pre class="prompt-box">${esc(t.prompt)}</pre>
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

// A layered layout: a task's column is one more than the deepest task it waits for.
function layout(list) {
  const depth = {};
  const d = (t) => (depth[t.id] ??= t.after.length ? 1 + Math.max(...t.after.map((a) => d(byId[a]))) : 0);
  list.forEach(d);
  const cols = [];
  list.forEach((t) => (cols[depth[t.id]] ??= []).push(t));
  const W = 190, H = 64, GX = 80, GY = 22;
  const tallest = Math.max(...cols.map((c) => c.length));
  const pos = {};
  cols.forEach((c, i) => {
    const off = ((tallest - c.length) * (H + GY)) / 2;
    c.forEach((t, j) => (pos[t.id] = { x: 20 + i * (W + GX), y: 20 + off + j * (H + GY) }));
  });
  return { pos, W, H, width: 40 + cols.length * (W + GX) - GX, height: 40 + tallest * (H + GY) - GY };
}

function graphScreen() {
  const p = params();
  const flows = [...new Set(tasks.map((t) => t.flow).filter(Boolean))];
  const flow = p.flow || flows[0];
  const list = tasks.filter((t) => t.flow === flow);
  const sel = byId[p.sel];
  const { pos, W, H, width, height } = layout(list);
  const th = theme();

  const edges = list
    .flatMap((t) =>
      t.after.map((a) => {
        const s = pos[a], e = pos[t.id];
        const x1 = s.x + W, y1 = s.y + H / 2, x2 = e.x - (th.handles ? 4 : 0), y2 = e.y + H / 2;
        const hot = sel && (sel.id === a || sel.id === t.id);
        const live = th.animate && t.state === "leased";
        return `<path class="edge ${hot ? "hot" : ""} ${live ? "live" : ""}" d="${edgePath(x1, y1, x2, y2)}" ${th.handles ? "" : 'marker-end="url(#arrow)"'}/>`;
      })
    )
    .join("");

  const nodes = list
    .map((t) => {
      const { x, y } = pos[t.id];
      return `<g class="node s-${t.state} ${outcome(t)} ${sel?.id === t.id ? "sel" : ""}" data-id="${t.id}" transform="translate(${x},${y})">
        <rect class="body" width="${W}" height="${H}" rx="${th.rx}"/>
        ${th.head ? `<rect class="head" x="1" y="1" width="${W - 2}" height="26"/><line x1="0" y1="27" x2="${W}" y2="27" class="rule"/>` : ""}
        <rect class="stripe" width="5" height="${H}" rx="${Math.min(2, th.rx)}"/>
        <text x="16" y="${th.head ? 19 : 24}" class="nid">${t.id}</text>
        <text x="16" y="${th.head ? 48 : 44}" class="nstate">${t.state}${t.result?.error ? " · error" : ""}${t.state === "leased" ? ` · ${t.worker}` : ""}</text>
        ${t.state === "leased" ? `<circle class="pulse" cx="${W - 16}" cy="${th.head ? 14 : 18}" r="5"/>` : ""}
        ${th.handles ? `${t.after.length ? `<circle class="handle" cx="0" cy="${H / 2}" r="4"/>` : ""}${tasks.some((x) => x.after.includes(t.id)) ? `<circle class="handle" cx="${W}" cy="${H / 2}" r="4"/>` : ""}` : ""}
      </g>`;
    })
    .join("");

  const panel = sel
    ? `<aside class="card side">
        <div class="qhead"><h2 class="mono">${sel.id}</h2><a href="#/graph?flow=${flow}" class="muted">✕</a></div>
        ${badge(sel)}
        <pre class="prompt-box">${esc(sel.prompt)}</pre>
        <dl><dt>repository</dt><dd class="mono">${esc(sel.repository)}</dd>
          <dt>worker</dt><dd class="mono">${esc(sel.worker ?? "—")}</dd>
          <dt>branch</dt><dd class="mono">${esc(sel.result?.branch ?? "—")}</dd></dl>
        ${sel.result?.error ? `<pre class="err-box">${esc(sel.result.error)}</pre>` : sel.result ? `<pre class="prompt-box">${esc(sel.result.output)}</pre>` : ""}
        <h3>Last log lines</h3>
        <div class="log small">${logs(sel).worker.slice(-4).map(([at, lvl, m]) => `<div class="ln"><span class="ts">${at}</span><span class="lvl l-${lvl}">${lvl}</span>${esc(m)}</div>`).join("") || '<p class="muted">Not run yet.</p>'}</div>
        <a class="btn" href="#/tasks/${sel.id}">Open the task</a>
      </aside>`
    : `<aside class="card side muted">Select a task to see its result and its logs.</aside>`;

  view.innerHTML = `
    <header class="page"><h1>Task graph</h1>
      <select id="flow">${flows.map((f) => `<option ${f === flow ? "selected" : ""}>${f}</option>`).join("")}</select>
    </header>
    <div class="legend">${STATES.map((s) => `<span><i class="s-${s}"></i>${s}</span>`).join("")}<span><i class="err-dot"></i>error</span></div>
    <div class="graph-wrap">
      <section class="card graph scroll">
        <svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">
          <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z"/></marker></defs>
          ${edges}${nodes}
        </svg>
      </section>
      ${panel}
    </div>`;

  view.querySelector("#flow").onchange = (e) => setParams({ flow: e.target.value });
  view.querySelectorAll(".node").forEach((n) => (n.onclick = () => setParams({ flow, sel: n.dataset.id })));
}

function workersScreen() {
  const rows = workers
    .map((w) => {
      const late = (Date.now() - Date.parse(w.lastBeat)) / 1000 > 25;
      return `<tr>
        <td class="mono">${w.id}</td>
        <td>${w.queue}</td>
        <td>${w.source}</td>
        <td>${w.task ? taskLink(w.task) : '<span class="muted">idle, polling</span>'}</td>
        <td class="${late ? "st-warn" : ""}" data-ago="${w.lastBeat}">${ago(w.lastBeat)}</td>
        <td class="muted">${ago(w.started)}</td>
      </tr>`;
    })
    .join("");
  view.innerHTML = `
    <header class="page"><h1>Workers</h1></header>
    <section class="card scroll">
      <table class="tasks">
        <thead><tr><th>worker</th><th>queue</th><th>source</th><th>task</th><th>last poll or heartbeat</th><th>up since</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </section>
    <p class="muted small">A worker late by more than 25 s shows in amber: it has missed a heartbeat.</p>`;
}

function themesScreen() {
  const cards = Object.entries(THEMES)
    .map(
      ([id, t]) => `
      <section class="card tcard ${id === themeId() ? "sel" : ""}">
        <div class="qhead"><h2>${t.label}</h2>${id === themeId() ? '<span class="muted small">in use</span>' : `<button class="btn ghost" data-use="${id}">Use</button>`}</div>
        <p class="muted small">${t.note}</p>
        <div class="frame"><iframe loading="lazy" title="${t.label}" src="index.html?theme=${id}&embed=1#/graph?flow=deps-bump&sel=c09d2f17"></iframe></div>
        <p class="muted small">Edges: ${t.edge}${t.animate ? ", animated when live" : ""}. Nodes: ${t.rx}px corners${t.head ? ", header band" : ""}${t.handles ? ", handles" : ""}.</p>
      </section>`
    )
    .join("");
  view.innerHTML = `
    <header class="page"><h1>Themes</h1></header>
    <p class="muted">Each theme draws on one family of styles seen among node-based tools. A link opens a theme with <span class="mono">?theme=&lt;name&gt;</span>.</p>
    <section class="tgrid">${cards}</section>`;
  view.querySelectorAll("[data-use]").forEach((b) => (b.onclick = () => { picker.value = b.dataset.use; setTheme(b.dataset.use); }));
}

// ---------- router ----------

function route() {
  const path = location.hash.slice(1).split("?")[0] || "/";
  const [, top, id] = path.split("/");
  document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("on", a.dataset.top === (top || "queues") || (top === "tasks" && a.dataset.top === "queues")));
  if (top === "tasks" && id) taskScreen(id);
  else if (top === "graph") graphScreen();
  else if (top === "workers") workersScreen();
  else if (top === "themes") themesScreen();
  else queuesScreen();
}

// Live bits: relative times and the lease bar tick without a re-render.
setInterval(() => {
  // The mock's heartbeats: every 20 s a leased task's lease goes back to 60 s.
  tasks.forEach((t) => {
    if (t.state === "leased" && Date.parse(t.leaseEnd) - Date.now() < 40000) {
      t.leaseEnd = new Date(Date.now() + 60000).toISOString();
      document.querySelectorAll(`[data-ago]`).forEach((el) => el.closest("tr")?.innerHTML.includes(t.id) && el.textContent.startsWith("lease") && (el.dataset.ago = t.leaseEnd));
      const dd = document.querySelector(`dd[data-ago]`);
      if (dd && location.hash.includes(t.id) && dd.previousElementSibling?.textContent === "lease ends") dd.dataset.ago = t.leaseEnd;
    }
  });
  document.querySelectorAll("[data-ago]").forEach((el) => {
    const iso = el.dataset.ago;
    if (!iso) return;
    const txt = ago(iso);
    if (el.closest("td") === el && el.textContent.startsWith("lease")) el.textContent = `lease ${txt}`;
    else el.textContent = el.classList.contains("muted") ? `(${txt})` : txt;
  });
  const bar = document.getElementById("leasebar");
  if (bar) {
    const t = byId[location.hash.split("/")[2]?.split("?")[0]];
    const left = Math.max(0, (Date.parse(t.leaseEnd) - Date.now()) / 1000);
    bar.style.width = `${(left / 60) * 100}%`;
  }
}, 1000);

if (new URLSearchParams(location.search).has("embed")) document.body.classList.add("embed");

window.addEventListener("hashchange", route);
route();
