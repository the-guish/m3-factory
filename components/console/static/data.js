// Mock data for the console. Nothing here comes from a server: the task queue has no read
// endpoints yet (components/console/README.md, "Open"). Times are relative to page load, so
// leases and heartbeats look alive.

const now = Date.now();
const s = (sec) => new Date(now + sec * 1000).toISOString();

export const queues = [
  { name: "default", delivery: "inprocess", store: "sqlite", workers: 3 },
  { name: "nightly", delivery: "sqs", store: "postgres", workers: 2 },
];

export const workers = [
  { id: "worker-7f3a", queue: "default", source: "http", task: "3b1e9c40", lastBeat: s(-6), started: s(-5400) },
  { id: "worker-a210", queue: "default", source: "http", task: "c09d2f17", lastBeat: s(-14), started: s(-5400) },
  { id: "worker-0e55", queue: "default", source: "http", task: null, lastBeat: s(-2), started: s(-1800) },
  { id: "neorc-1", queue: "nightly", source: "sqs", task: "8e44aa01", lastBeat: s(-9), started: s(-86000) },
  { id: "neorc-2", queue: "nightly", source: "sqs", task: null, lastBeat: s(-31), started: s(-86000) },
];

// A task as components.md defines it, plus `queue`, `flow` and `after`, which the console needs
// for the graph. `after` lists the tasks whose results this task waits for.
export const tasks = [
  // flow: deps-bump — a fan-out over repositories, then one review task
  {
    id: "1f0a77b2", queue: "default", flow: "deps-bump", after: [],
    repository: "acme/payments", baseBranch: "main",
    prompt: "List the outdated Python dependencies of every service, and write the list to deps.md.",
    state: "delivered", published: s(-3600), deadline: s(-1800),
    worker: "worker-7f3a", attempts: 1,
    result: { status: "success", branch: "m3/1f0a77b2-deps-list", output: "Found 14 outdated packages across 4 services. Wrote deps.md.", error: null },
  },
  {
    id: "3b1e9c40", queue: "default", flow: "deps-bump", after: ["1f0a77b2"],
    repository: "acme/payments", baseBranch: "main",
    prompt: "Bump the dependencies of services/ledger listed in deps.md, and run its tests.",
    state: "leased", published: s(-1700), deadline: s(1900),
    worker: "worker-7f3a", leaseEnd: s(54), attempts: 1, result: null,
  },
  {
    id: "c09d2f17", queue: "default", flow: "deps-bump", after: ["1f0a77b2"],
    repository: "acme/payments", baseBranch: "main",
    prompt: "Bump the dependencies of services/gateway listed in deps.md, and run its tests.",
    state: "leased", published: s(-1700), deadline: s(1900),
    worker: "worker-a210", leaseEnd: s(46), attempts: 2, result: null,
  },
  {
    id: "5d2e0b9a", queue: "default", flow: "deps-bump", after: ["1f0a77b2"],
    repository: "acme/payments", baseBranch: "main",
    prompt: "Bump the dependencies of services/notify listed in deps.md, and run its tests.",
    state: "finished", published: s(-1700), deadline: s(1900),
    worker: "worker-0e55", attempts: 1,
    result: { status: "error", branch: null, output: "", error: "tests failed: 3 of 212 in tests/test_templates.py" },
  },
  {
    id: "a7c3d4e8", queue: "default", flow: "deps-bump", after: ["1f0a77b2"],
    repository: "acme/payments", baseBranch: "main",
    prompt: "Bump the dependencies of services/reports listed in deps.md, and run its tests.",
    state: "queued", published: s(-1700), deadline: s(1900), attempts: 0, result: null,
  },
  {
    id: "e61b0f3c", queue: "default", flow: "deps-bump", after: ["3b1e9c40", "c09d2f17", "5d2e0b9a", "a7c3d4e8"],
    repository: "acme/payments", baseBranch: "main",
    prompt: "Review the four bump branches, and open one pull request that merges the ones whose tests pass.",
    state: "waiting", published: null, deadline: null, attempts: 0, result: null,
  },

  // flow: nightly-docs — a chain
  {
    id: "2c9f1e00", queue: "nightly", flow: "nightly-docs", after: [],
    repository: "acme/handbook", baseBranch: "main",
    prompt: "Find the pages whose code samples no longer match the API, and list them.",
    state: "delivered", published: s(-7200), deadline: s(-3600), worker: "neorc-2", attempts: 1,
    result: { status: "success", branch: null, output: "7 pages with stale samples.", error: null },
  },
  {
    id: "8e44aa01", queue: "nightly", flow: "nightly-docs", after: ["2c9f1e00"],
    repository: "acme/handbook", baseBranch: "main",
    prompt: "Fix the samples of the 7 pages, and push a branch.",
    state: "leased", published: s(-3500), deadline: s(100), worker: "neorc-1", leaseEnd: s(38), attempts: 1, result: null,
  },
  {
    id: "4ab02d6f", queue: "nightly", flow: "nightly-docs", after: ["8e44aa01"],
    repository: "acme/handbook", baseBranch: "main",
    prompt: "Open a pull request from the samples branch, and request a review.",
    state: "waiting", published: null, deadline: null, attempts: 0, result: null,
  },

  // single tasks, no flow
  {
    id: "9d10c2aa", queue: "default", flow: null, after: [],
    repository: "acme/web", baseBranch: "release/2.4",
    prompt: "Backport the fix of PR 812 to release/2.4.",
    state: "finished", published: s(-900), deadline: s(-60), worker: "worker-0e55", attempts: 1,
    result: { status: "error", branch: null, output: "", error: "deadline" },
  },
  {
    id: "b3e7f511", queue: "default", flow: null, after: [],
    repository: "acme/web", baseBranch: "main",
    prompt: "Add a dark theme toggle to the settings page.",
    state: "queued", published: s(-40), deadline: s(3560), attempts: 0, result: null,
  },
  {
    id: "f0c81d27", queue: "nightly", flow: null, after: [],
    repository: "acme/infra", baseBranch: "main",
    prompt: "Rename the module network/legacy to network/core, and update every reference.",
    state: "queued", published: s(-300), deadline: s(3300), attempts: 0, result: null,
  },
];

// Events of a task, newest last. A real console reads them from the task queue.
export function events(task) {
  const ev = [];
  if (!task.published) return [{ at: null, kind: "waiting", text: `waits for ${task.after.join(", ")}` }];
  const p = Date.parse(task.published);
  const t = (sec) => new Date(p + sec * 1000).toISOString();
  ev.push({ at: task.published, kind: "published", text: "published by admin" });
  if (task.attempts > 1) {
    ev.push({ at: t(12), kind: "leased", text: "leased by worker-0e55" });
    ev.push({ at: t(72), kind: "lapsed", text: "lease lapsed; back to queued" });
    ev.push({ at: t(73), kind: "announced", text: "announced again by the delivery" });
  }
  if (task.worker) ev.push({ at: t(task.attempts > 1 ? 80 : 4), kind: "leased", text: `leased by ${task.worker}` });
  if (task.state === "leased") ev.push({ at: s(-6), kind: "heartbeat", text: "heartbeat; lease extended 60 s" });
  if (task.result) ev.push({ at: t(600), kind: task.result.status === "success" ? "finished" : "failed", text: task.result.error ? `finished with error: ${task.result.error}` : "finished" });
  if (task.state === "delivered") ev.push({ at: t(640), kind: "delivered", text: "result claimed by admin" });
  return ev;
}

// Logs of a task, by source.
export function logs(task) {
  if (!task.worker) return { worker: [], sandbox: [], proxy: [] };
  const p = Date.parse(task.published) + 4000;
  const t = (sec) => new Date(p + sec * 1000).toISOString().slice(11, 19);
  const worker = [
    [t(0), "INFO", `lease ${task.id} until +60s`],
    [t(0), "INFO", `cred-authz: task token minted for ${task.repository}`],
    [t(1), "INFO", `openshell: provider m3-${task.id} created`],
    [t(1), "INFO", "fabric: prepare_environment image=m3-sandbox:0.1"],
    [t(9), "INFO", `fabric: sandbox sandbox-${task.id} ready`],
    [t(9), "INFO", "fabric: start_runtime_in adapter=nvidia.fabric.claude"],
    [t(20), "DEBUG", "heartbeat ok"],
    [t(40), "DEBUG", "heartbeat ok"],
  ];
  if (task.attempts > 1) worker.splice(1, 0, [t(0), "WARN", "attempt 2: a previous lease lapsed"]);
  if (task.result) {
    worker.push([t(590), "INFO", "fabric: invocation returned"]);
    worker.push([t(591), "INFO", "fabric: release_environment"]);
    worker.push([t(592), "INFO", "cred-authz: task token revoked; provider deleted"]);
    worker.push([t(592), task.result.error ? "ERROR" : "INFO", task.result.error ? `report: error ${task.result.error}` : "report: success"]);
  }
  const sandbox = [
    [t(10), "claude", `git clone https://github.com/${task.repository} (via cred-proxy)`],
    [t(14), "claude", `git checkout ${task.baseBranch}`],
    [t(16), "claude", "Reading the task prompt"],
    [t(31), "tool", "Read deps.md"],
    [t(48), "tool", "Bash: uv lock --upgrade-package httpx"],
    [t(95), "tool", "Bash: uv run pytest -q"],
  ];
  if (task.result?.error?.startsWith("tests")) sandbox.push([t(180), "tool", "pytest: 3 failed, 209 passed"]);
  if (task.result?.branch) sandbox.push([t(560), "claude", `git push origin ${task.result.branch}`]);
  const proxy = [
    [t(10), "/git/github.com/", "GET", `/${task.repository}.git/info/refs`, 200],
    [t(11), "/git/github.com/", "POST", `/${task.repository}.git/git-upload-pack`, 200],
    [t(17), "/anthropic/", "POST", "/v1/messages", 200],
    [t(33), "/anthropic/", "POST", "/v1/messages", 200],
    [t(52), "/github-api/", "GET", "/repos/acme/other/pulls", 403],
    [t(60), "/anthropic/", "POST", "/v1/messages", 200],
    [t(97), "/tools/", "POST", "/mcp", 200],
  ];
  if (task.result?.branch) proxy.push([t(561), "/git/github.com/", "POST", `/${task.repository}.git/git-receive-pack`, 200]);
  return { worker, sandbox, proxy };
}
