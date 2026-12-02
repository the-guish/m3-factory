# Console

The console is the interface of m3-factory for people. It starts code tasks, and shows the queues,
the workers, the tasks, and each task's result and logs.

The console is a FastAPI service, `m3-console`, and the web UI it serves. "+ Code Task" starts a
run of the neorc flow `m3_code_task`. My Runs shows the runs that the person signed in started,
as neorc records them. Queues and Tasks show neorc's queues and their tasks. Workers stays empty:
neorc reports no workers yet.

## The service

The service serves the UI and a small API of its own. The UI calls the console's API alone, and the
console calls neorc's manager over HTTP as one caller, with its secret. The caller's role holds
`neorc/runs:start`, `neorc/runs:read` and `neorc/queues:read` ([components/worker-neorc/README.md](../worker-neorc/README.md), "What m3-factory
needs of a neorc deployment"). People sign in with oneberth-access, when it is configured ("Sign-in").

| method and path | does |
|---|---|
| `GET /` | leads to `/ui/` |
| `GET /ui/` | the UI |
| `GET /api/code-task/options` | the lists of values of "+ Code Task": `repositories` with their `branches`, `agents` with their `efforts` and `models`, and `time_limits` in minutes |
| `POST /api/code-tasks` | takes a code task, checks each value against the lists, and starts a run of the neorc flow `m3_code_task`; answers `201` with `run_id`, `status`, `deadline`, `branch` and `run_url` |
| `GET /api/config` | whether a neorc manager is configured, and whether the lists hold a repository and an agent |
| `GET /api/extensions` | the screens of the extensions' packs: each with its `module`, its `styles` and the `flows` it may start |
| `POST /api/flows/{flow}/runs` | takes `{"inputs": {...}}`, and starts a run of a flow that a screen names; `404` for any other flow; answers `201` with `run_id`, `status` and `run_url` |
| `GET /api/my-runs` | the runs that the one who asks started, of any flow, the newest first: `starter`, `runs` and `next` ("My Runs") |
| `GET /api/my-queue` | the pending tasks of the queues of My Queue, the one that waited longest first, up to 500 per queue: `queues`, each with its `name` and whether neorc `declared` it, and `tasks`, each as in `GET /api/tasks` with a `task_url` that opens it on its queue's page in neorc's UI, and a `screen_url`, the route of its pack's screen, or `null` ("My Queue") |
| `POST /api/tasks/{id}/complete` | takes `{"result": ...}`, and completes a pending task of a queue of My Queue for the one who asks; `404` for a task off those queues, `409` for one no longer pending, `422` for a result neorc refuses ("My Queue") |
| `GET /api/queues` | neorc's queues, each with its `name` and `kind` |
| `GET /api/tasks` | the tasks of every queue that changed in the last 24 hours, up to 500 per queue, the last published first: each with its `id`, `run_id`, `run_url`, `flow`, `queue`, `handler`, `status`, `attempts`, `lease_expires_at`, `created_at`, `started_at`, `finished_at`, `result` and `error` |
| `GET /api/tasks/{id}` | one task, as above, with its `inputs`; `404` when neorc holds no such task |
| `GET /extensions/<pack>/...` | the compiled files of a pack's screens |
| `GET /health` | `200` while the service answers |
| `GET /api/openapi.json` | the API's spec |

A code task, as `POST /api/code-tasks` takes it:

```json
{
  "repository": "acme/web",
  "base_branch": "main",
  "branch": "m3/healthz",
  "prompt": "Add a health endpoint at /healthz, with a test.",
  "harness": "nvidia.fabric.claude",
  "model_provider": "anthropic",
  "model": "claude-opus-5-5",
  "reasoning_effort": "high",
  "time_limit_minutes": 60
}
```

- Each value but the description comes from the lists. Another repository, a branch of another
  repository, an agent, a model of another agent, an effort the agent lacks or another time limit
  gets `422`, naming its field, before any call.
- `branch` is the task's branch, under `m3/`, and is trimmed. Another branch, or a name git
  refuses, gets `422`. The form proposes `m3/`, the description's first words and a random
  suffix, and follows the description until the person changes it.
- `reasoning_effort` is optional. Empty, it leaves the harness its default; an agent without
  efforts, as OpenCode, takes none.
- The description is trimmed, and holds 100,000 characters at most.
- The run's inputs are the code task's, with the deadline in neorc's form of a datetime:
  `{"$datetime": "..."}`. The deadline is the time limit from the console's clock, in UTC.
- The run's `runner` is empty: "+ Code Task" runs on the code worker's default runner. A screen
  of an extension starts `m3_code_task` with a runner of the code worker's own.
- The answer holds the run's id, its status, its deadline and the task's `branch`. `run_url` is
  the run's page in neorc's UI.
- A refused token, a flow the manager does not hold, or inputs the manager refuses give `502`,
  since the person can do nothing about them, and the console logs them.
- An unreachable or failing manager gives `502`, and a slow one `504`, after 10 seconds.
- A request is at most 1 MiB, nests at most 64 levels deep, counting its own object, and holds no
  integer longer than 4300 digits. The console refuses a larger one with `413` or `422`, before it
  parses the nesting.

### The lists of values

`M3_FACTORY_CONSOLE_CATALOG_FILE` names a TOML file with the lists:

```toml
time_limits = [30, 60, 120, 240]   # minutes; 60 is the default when listed

[[repositories]]
name = "acme/web"
branches = ["main", "release/1.x"]  # the first is the default

[[agents]]
harness = "nvidia.fabric.claude"    # the id of the harness's Fabric adapter
label = "Claude Code"
efforts = ["low", "medium", "high"] # the harness's own effort values

[[agents.models]]
provider = "anthropic"
model = "claude-opus-5-5"
label = "Claude Opus 5.5"
```

- A wrong file stops the service at start, naming the field.
- A repository or an agent listed twice stops it too. A time limit is 5 minutes at least, and a
  day at most.
- The worker's settings hold what it runs: its repositories, its harnesses and their model
  providers. The lists offer a part of that; the worker refuses a task it cannot run.
- Without the file the lists are empty, and every code task gets `422`.

### Sign-in

`M3_FACTORY_CONSOLE_ACCESS_FILE` names oneberth-access's `oneberth.toml`: the identity provider,
the session's secret, the roles and the callers. Without it, nobody signs in, and the API answers
anyone who reaches the console.

- The console serves oneberth-access's `/auth/login`, `/auth/session`, `/auth/logout` and
  `/auth/oneberth.js`. The UI shows the person of `GET /auth/session`, and signs them in and out.
- Each route of the API needs a permission. The reads need `m3/console:read`, and the runs need
  `m3/runs:start`. `GET /api/config` answers anyone, with `sign_in`.
- A person's groups at the identity provider give their roles, in the roles file.
- A program calls the API with its caller's secret, as `Authorization: Bearer`. It acts as the
  caller's system user, with the roles that list the caller.
- The console calls neorc as its caller `m3-console`, and names the person who asks. neorc records
  that person as the one who started a run ("My Runs").
- `examples/extensions/console/` holds the files of the tests, with the Keycloak of the tests.

### My Runs

neorc's manager records who started each run. `GET /api/my-runs` lists the runs of the one who
asks, as the manager holds them.

- The console starts a run for the person signed in. It calls the manager with its own secret, and
  names the person's subject in `Oneberth-User`, oneberth-access's header of a call for a user.
  The manager records the person as the run's starter, with the kind `user`.
- The console and the manager share one identity provider, so a subject names one person in both.
  My Runs then lists the runs that the person started in neorc's own UI too.
- A program that calls with a caller's secret is no person, unless it names one in
  `Oneberth-User`. For a program, and without sign-in, the console's own caller starts the run,
  with the kind `service`. My Runs then lists the runs that the console started for no person.
- `starter` says whose runs the answer holds: `{"kind": "user", "id": "<subject>"}`, or
  `{"kind": "service", "id": "m3-console"}`. The manager names the console's caller in its
  `GET /auth/session`, and the console asks once.
- Each run has its `id`, `run_url`, `flow`, `version`, `status`, `reason`, `created_at`,
  `finished_at` and `inputs`. The inputs are the texts, the numbers and the booleans alone, and a
  text is cut at 280 characters. The run's output stays in neorc.
- `status` keeps the runs in one of neorc's statuses: `active`, `succeeded`, `failed` or
  `cancelled`. `limit` is 25 by default, and 100 at most. `next` is the `before` of the next page,
  and `null` at the end. A `before` that names no run gets `404`.
- neorc's list of runs takes no starter. The console reads it 100 runs at a time, 500 at most for
  one page, and keeps the starter's. A page may hold fewer runs than `limit`, or none, with a
  `next` to go on from.
- Sub-flow runs stay out. A run's tree has the starter of its first run.
- A run that the console started before it named people stays its caller's.

### My Queue

Some tasks wait for a person: a task on an external queue of neorc, such as the acknowledgement
of a review's report on `review-ack`. `M3_FACTORY_CONSOLE_MY_QUEUES` names the queues of such
tasks, and `GET /api/my-queue` lists their pending tasks, the one that waited longest first.

- The console reads neorc's list of a queue's tasks, with `status=pending` and `since` the start
  of 1970, so a task that has waited for days stays on it. That list needs `neorc/queues:read`
  alone, which the console's caller holds. neorc's own list of a queue's pending tasks needs a
  responder's permission on the queue, which the console does not take.
- A task's `task_url` opens its queue's page in neorc's UI on the task, a year back. There the
  person completes it: with the task's form, when the flow gives it one.
- **A pack's screen for a task.** A flow names one with the fixed param `m3_screen` of the task's
  step, such as `m3_screen: x/multi-review/ack`: a screen of its pack, off the menu
  ([docs/architecture/extensions.md](../../docs/architecture/extensions.md), "A task's screen").
  The task then has `screen_url`, `#/x/multi-review/ack?task=<id>`, and My Queue's Open goes
  there in the place of neorc's UI. A screen the console does not list gives no `screen_url`: a
  flow names no other page.
- **The console completes a task** of My Queue with `POST /api/tasks/{id}/complete`, which a
  task's screen calls. It names the person to neorc's manager, as it does when it starts a run.
  It completes the tasks of the queues of `M3_FACTORY_CONSOLE_MY_QUEUES` alone, and needs its
  caller to hold `neorc/queues/<queue>:respond` on each: a call for a person has the caller's
  permissions at neorc. neorc checks the result against the task's form, when it has one. neorc
  does not record who completed a task: a screen may say it in the result.
- Every person sees the same queues: the console names them, not the person. neorc gives every
  signed-in person `neorc/tasks:complete`, on every queue.
- A queue that neorc does not hold comes with `"declared": false`, and no task.
- Without `M3_FACTORY_CONSOLE_MY_QUEUES`, My Queue lists nothing, and the console asks neorc
  nothing for it.

### Other sites

The console starts runs with its own token. So other sites must not start runs or read the lists
through a person's browser.

- A request names one of the console's host names, from `M3_FACTORY_CONSOLE_ALLOWED_HOSTS`, or gets
  `400`. A page whose domain is rebound to the console's address names its own host. `/health`
  answers any name, since a probe calls an address.
- `POST /api/code-tasks` takes `application/json` alone, or answers `415`. A form cannot send JSON,
  and a cross-site `fetch` of JSON needs a CORS preflight, which the console never grants.
- A write that names another `Origin`, or that the browser marks as cross-site or same-site in
  `Sec-Fetch-Site`, gets `403`. An `Origin` is the console's own when it names the request's
  `Host`, or one of the allowed host names.
- `GET /api/code-task/options` answers the console's own pages alone, the same way.
- The console serves no docs pages. FastAPI's load Swagger UI from a CDN, with inline script, on the
  origin of the console's token. The spec stays, under the policy.

### Serving the UI

The service serves the UI the way neorc's manager serves its own.

- The UI lives under `/ui/`, and the root leads there. The UI routes with the URL's hash, so it
  needs no fallback route.
- Every answer carries a Content-Security-Policy that allows the console's own origin alone, with
  no inline script and no inline style. `index.html` loads `theme-boot.js` for the theme before the
  first paint, and the UI sets widths from `data-w` attributes, since a `style` attribute breaks
  the policy. A test checks the UI's files for both.
- The UI's files have no hash in their names, so each answer is `no-cache`: the browser keeps a
  copy and checks its ETag.
- The UI has no build step. Its files sit in the package, in `src/m3_console/static/`, and ship in
  the wheel: the console needs no second distribution and no build hook, as neorc's UI does.

### Settings

| variable | holds |
|---|---|
| `M3_FACTORY_CONSOLE_NEORC_URL` | the address of neorc's manager, such as `http://neorc-manager:8420` |
| `M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE` | a file holding the secret of the console's neorc caller, alone |
| `M3_FACTORY_CONSOLE_NEORC_UI_URL` | where people open neorc's UI, for the link to a run; the manager's address by default |
| `M3_FACTORY_CONSOLE_CATALOG_FILE` | the TOML file of the lists of values of "+ Code Task" |
| `M3_FACTORY_CONSOLE_UI_DIR` | another folder of the UI to serve, in place of the package's |
| `M3_FACTORY_CONSOLE_ALLOWED_HOSTS` | the host names the console answers to, split by commas: `localhost`, `127.0.0.1` and `::1` by default, or `*` for any. A port is dropped: `console.example:8443` allows `console.example` |
| `M3_FACTORY_CONSOLE_HOST`, `M3_FACTORY_CONSOLE_PORT` | where the service listens: `127.0.0.1` and `8081` by default |
| `M3_FACTORY_CONSOLE_ACCESS_FILE` | oneberth-access's `oneberth.toml`; without it, nobody signs in ("Sign-in") |
| `M3_FACTORY_CONSOLE_MY_QUEUES` | the queues of My Queue, split by commas, such as `review-ack,approvals`; none by default ("My Queue") |
| `M3_FACTORY_CONSOLE_EXTENSIONS_DIR` | the folder of the extensions' compiled screens, one folder per pack; `/app/extensions` in the image ([docs/architecture/extensions.md](../../docs/architecture/extensions.md), "Screens") |

- The manager's address and the secret's file go together. One without the other stops the service
  at start, naming the fix.
- Without both, the console serves its UI, and `POST /api/code-tasks` answers `503`.
- The console listens on this host alone by default. The image listens
  on every interface of its container, and its network is the fence.
- A console behind another name, such as a load balancer's, adds that name to
  `M3_FACTORY_CONSOLE_ALLOWED_HOSTS`.
- A proxy that rewrites `Host`, as nginx does by default, sends its upstream's name, such as
  `console`. The list then holds both names: `console.example,console`. A proxy that passes the
  browser's `Host` (`proxy_set_header Host $host;`) needs the public name alone.

## Run it

The Compose project of the tests runs the console beside neorc's manager, its scheduler and the
code worker (README.md, "The Compose project of the tests"):

    cd examples/extensions
    ./build.sh
    docker compose --env-file test.env up

The console then serves at `http://127.0.0.1:8081`, with sign-in. To run the console from the
workspace instead, without sign-in, with the Compose project's manager and the console's secret
from `examples/extensions/test.env`:

    sed -n 's/^NEORC_CALLER_M3_CONSOLE_SECRET=//p' examples/extensions/test.env > /tmp/console-token
    uv sync
    M3_FACTORY_CONSOLE_NEORC_URL=http://127.0.0.1:8420 \
      M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE=/tmp/console-token \
      M3_FACTORY_CONSOLE_CATALOG_FILE=examples/extensions/catalog.toml \
      M3_FACTORY_CONSOLE_PORT=8082 uv run m3-console

- The image builds from the repository's root, as the other images do:
  `docker build -f components/console/Dockerfile -t m3-console .`. It runs as an unprivileged
  user, and checks `/health`.
- The console is a package of the uv workspace. `uv run pytest` runs its tests with the others:
  against a stand-in manager, and against neorc's in-memory cluster with the real flow
  (`tests/test_console_with_neorc.py`).
- `tests/e2e/run.sh` starts a code task through the console's image, and sees the neorc worker
  run it.
- `tests/browser/run.sh` starts a code task on "+ Code Task", in Chromium, and sees the run
  succeed. The person then finds the run in My Runs, follows its link, signs in to neorc's UI as
  `ada`, and sees the run there.

## Screens

The menu on the left holds six screens: + Code Task, My Runs, My Queue, Queues, Workers and
Tasks. The profile at its foot opens Preferences.

| screen | route | shows |
|---|---|---|
| + Code Task | `#/code-task` | the lists of a code task and its description, beside the run the console's server starts; then the started run, with its branch and its link to neorc's UI |
| My Runs | `#/my-runs` | the runs that the person signed in started, the newest first: each with its flow, what it is about, its status, how long it took, and a link to the run in neorc's UI; filtered by status |
| My Queue | `#/my-queue` | the tasks that wait for a person on the queues of `M3_FACTORY_CONSOLE_MY_QUEUES`, the one that waited longest first: each with when it was published, its flow, its text for the person, its run, and Open: its pack's screen, when the flow names one, or neorc's UI, where the person completes it |
| Queues | `#/queues` | a bar chart of the queued tasks per queue, in lexicographical order; then one row per queue with its queued and running tasks, and its completed tasks and errors of the last hour |
| Workers | `#/workers` | each worker's queue, status, last heartbeat, CPU, memory and running tasks |
| Tasks | `#/tasks` | every task with its creation time, queue, worker and status, filtered by queue, status and text, 25 to a page |
| Task | `#/tasks/<id>` | the inputs, the lease or the result, the timeline of states, and three logs: the worker's, the sandbox's and `cred-proxy`'s requests |
| Preferences | `#/preferences` | the user, and the choice of theme |

- The console is static: HTML, CSS and JavaScript modules, with no build step.
- A screen's state lives in its route. A link to a screen opens the same view.
- "+ Code Task" offers the branches of the chosen repository, and the models and efforts of the
  chosen agent. An agent without efforts disables the choice.
- The panel beside the form shows the request the console's server sends to neorc, with the
  deadline it would have now.
- A refusal shows its reason under the form, and the form stays as it was.
- A started run shows in `#run-started` (`data-testid="run-started"`), with its id in
  `data-run-id`, for a browser test.
- A started run links to My Runs. My Runs reads neorc again every 5 seconds, and "Older runs"
  reads the page before the runs on show.
- My Runs says whose runs it shows: the person's, or the console's own without a person.
- The list of My Runs is `data-testid="my-runs"`, and each run's row has its id in `data-run-id`,
  for a browser test.
- My Queue is its title and its table alone. It reads neorc again every 5 seconds, so a task
  that someone completed leaves it. A queue that neorc does not hold shows in
  `GET /api/my-queue`, with `"declared": false`.
- The list of My Queue is `data-testid="my-queue"`, and each task's row has its id in
  `data-task-id`, for a browser test.
- "Run again" on a task opens "+ Code Task" with that task's repository, branch and prompt.
- Every table sorts by any column, both ways. A queue's row opens the Tasks screen, filtered to it.
- A completed task finished with success. An error finished with an error, the deadline included.
  Both count the results of the last hour.
- A worker without a heartbeat for 25 seconds shows as late. A meter turns amber at 70% and red
  at 90%.

## Themes

The console has seven themes, and `clean` is the default. Each user picks one in Preferences, and
the choice is personal.

| theme | look |
|---|---|
| `clean` | white, electric blue, large type |
| `studio` | neutral, light or dark with the system |
| `telemetry` | deep navy, a cyan accent, monospace labels |
| `ember` | charcoal with a coral glow, warm and rounded |
| `neon` | glass panels on near-black, violet and teal |
| `schematic` | paper and ink, square corners, thick rules, hard shadows |
| `amber` | cream paper, honey accents, soft rounded cards |

- Each theme draws on one family of styles among node-based tools, from React Flow's showcase.
  A theme copies no product's name, logo or assets.
- A theme is a set of tokens in `src/m3_console/static/themes.css`. A theme applies to any element with
  `data-theme`, so Preferences shows each theme in place.
- A theme names its fonts with system fallbacks, and loads no font from the network.
- `?theme=<name>` in the address opens a theme for one visit, without saving it.

## Drafts

The branch `wip/ui-mock` keeps the earlier drafts: a graph of a flow's tasks, with a theme's edge
routing and node shapes, and a gallery of the themes on that graph.

## Open

The mock shows more than neorc lets the console read. Each gap needs a decision before the console
reads real data.

- **Older tasks.** Tasks reads the tasks that changed in the last 24 hours, up to 500 per queue.
  A task left pending for longer drops out of the list.
- **Workers.** neorc knows a worker through its leases. The Workers screen needs the worker's id
  on each claim and heartbeat, or a registry.
- **Worker resources.** A heartbeat carries no CPU or memory. The Workers screen needs them on the
  heartbeat, or from the platform's metrics, such as the Kubernetes metrics API.
- **A starter in neorc's list of runs.** neorc lists runs by flow and by status alone, so the
  console reads the runs page by page to find a person's. A starter in `GET /neorc/runs` would
  answer My Runs in one read. neorc's stores already hold each run's starter.
- **A person's name at neorc.** A call for a user carries the subject alone. neorc's UI then shows
  the subject as the starter of a run from the console, and the name for a run started there.
- **Preferences per user.** The theme is kept in the browser. A store would keep it per person.
- **Logs.** The worker, the sandbox and `cred-proxy` each log elsewhere. The console needs one
  place that holds them per task, such as a log store queried by task id.
- **Branches from GitHub.** The lists name each repository's branches. Reading them from GitHub
  would keep them current, through `cred-proxy` and a token that reads.
- **More kinds of task.** "+ Code Task" starts the flow `m3_code_task` alone. A review task, and
  the flows of several tasks, each take a flow and a screen.
