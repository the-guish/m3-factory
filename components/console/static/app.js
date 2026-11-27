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

const COLS = [
  ["name", "queue"],
  ["queued", "queued"],
  ["running", "running"],
  ["completed", "completed (1 h)"],
  ["errors", "errors (1 h)"],
];

function queuesScreen() {
  const p = params();
  const stats = queues.map(queueStats);
  const sort = COLS.some(([k]) => k === p.sort) ? p.sort : "name";
  const dir = p.dir === "desc" ? -1 : 1;
  const sorted = [...stats].sort((a, b) =>
    (sort === "name" ? a.name.localeCompare(b.name) : a[sort] - b[sort] || a.name.localeCompare(b.name)) * dir
  );
  const total = (k) => stats.reduce((n, r) => n + r[k], 0);

  const head = COLS.map(([k, label]) => {
    const on = k === sort;
    const next = on && dir === 1 ? "desc" : on ? "asc" : k === "name" ? "asc" : "desc";
    return `<th class="${k === "name" ? "" : "num"}" aria-sort="${on ? (dir === 1 ? "ascending" : "descending") : "none"}">
      <button class="sort ${on ? "on" : ""}" data-sort="${k}" data-dir="${next}">${label}<span class="arrow">${on ? (dir === 1 ? "▲" : "▼") : "↕"}</span></button></th>`;
  }).join("");

  const rows = sorted
    .map((r) => `
      <tr onclick="location.hash='#/queues/${encodeURIComponent(r.name)}'">
        <td><a href="#/queues/${encodeURIComponent(r.name)}">${esc(r.name)}</a></td>
        <td class="num">${r.queued}</td>
        <td class="num">${r.running}</td>
        <td class="num">${r.completed}</td>
        <td class="num ${r.errors ? "st-bad" : "muted"}">${r.errors}</td>
      </tr>`)
    .join("");

  view.innerHTML = `
    <header class="page"><h1>Queues</h1><button class="btn" onclick="alert('Mock: opens a form for POST /tasks')">Publish a task</button></header>
    ${queuedChart(stats)}
    <section class="card scroll">
      <table class="tasks qtable">
        <thead><tr>${head}</tr></thead>
        <tbody>${rows}</tbody>
        <tfoot><tr><td>all queues</td><td class="num">${total("queued")}</td><td class="num">${total("running")}</td><td class="num">${total("completed")}</td><td class="num">${total("errors")}</td></tr></tfoot>
      </table>
    </section>`;

  view.querySelectorAll(".sort").forEach((b) => (b.onclick = () => setParams({ sort: b.dataset.sort, dir: b.dataset.dir })));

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
    const open = () => (location.hash = `#/queues/${encodeURIComponent(r.name)}`);
    g.addEventListener("mousemove", show);
    g.addEventListener("mouseleave", hide);
    g.addEventListener("focus", () => show());
    g.addEventListener("blur", hide);
    g.addEventListener("click", open);
    g.addEventListener("keydown", (e) => e.key === "Enter" && open());
  });
}

function queueScreen(name) {
  const q = queues.find((x) => x.name === name);
  if (!q) {
    view.innerHTML = `<header class="page"><h1>Queue not found</h1></header><p><a href="#/">Back to the queues</a></p>`;
    return;
  }
  const p = params();
  const st = queueStats(q);
  const rows = tasks
    .filter((t) => t.queue === name)
    .filter((t) => !p.state || t.state === p.state)
    .filter((t) => !p.q || `${t.id} ${t.repository} ${t.prompt}`.toLowerCase().includes(p.q.toLowerCase()))
    .map(
      (t) => `
      <tr onclick="location.hash='#/tasks/${t.id}'">
        <td>${taskLink(t.id)}</td>
        <td>${badge(t)}</td>
        <td><span class="mono">${esc(t.repository)}</span><span class="muted"> @ ${esc(t.baseBranch)}</span></td>
        <td class="prompt">${esc(t.prompt)}</td>
        <td>${t.flow ? `<a href="#/graph?flow=${t.flow}" onclick="event.stopPropagation()">${t.flow}</a>` : '<span class="muted">—</span>'}</td>
        <td class="mono">${esc(t.worker ?? "—")}</td>
        <td data-ago="${t.state === "leased" ? t.leaseEnd : ""}">${t.state === "leased" ? `lease ${ago(t.leaseEnd)}` : `<span class="muted">${ago(t.finishedAt ?? t.published)}</span>`}</td>
      </tr>`
    )
    .join("");

  view.innerHTML = `
    <nav class="crumbs"><a href="#/">Queues</a> / ${esc(name)}</nav>
    <header class="page"><h1>${esc(name)}</h1><span class="muted small">${q.delivery} · ${q.store} · ${q.workers} workers</span></header>
    <section class="stats">
      <div class="card stat"><span class="lbl">Queued</span><span class="val">${st.queued}</span></div>
      <div class="card stat"><span class="lbl">Running</span><span class="val">${st.running}</span></div>
      <div class="card stat"><span class="lbl">Completed in the last hour</span><span class="val">${st.completed}</span></div>
      <div class="card stat"><span class="lbl">Errors in the last hour</span><span class="val ${st.errors ? "st-bad" : ""}">${st.errors}</span></div>
    </section>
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
        <thead><tr><th>task</th><th>state</th><th>repository</th><th>prompt</th><th>flow</th><th>worker</th><th>time</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="7" class="muted center">No task matches.</td></tr>'}</tbody>
      </table>
      </div>
    </section>`;

  view.querySelectorAll(".chip").forEach((b) => (b.onclick = () => setParams({ ...p, state: b.dataset.state })));
  const qi = view.querySelector("#q");
  qi.onchange = () => setParams({ ...p, q: qi.value });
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
    <nav class="crumbs"><a href="#/">Queues</a> / <a href="#/queues/${encodeURIComponent(t.queue)}">${t.queue}</a> / <span class="mono">${t.id}</span></nav>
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
  document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("on", a.dataset.top === (top || "queues") || ((top === "tasks" || top === "queues") && a.dataset.top === "queues")));
  if (top === "tasks" && id) taskScreen(id);
  else if (top === "queues" && id) queueScreen(decodeURIComponent(id));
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
let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => document.querySelector(".chart") && route(), 150);
});
route();
