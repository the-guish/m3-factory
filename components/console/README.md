# Console

The console is the interface of m3-factory for people. It submits tasks, and shows the queues,
the workers, the tasks, and each task's result and logs.

The console is a FastAPI service, `m3-console`, and the web UI it serves. Submit task and the page
of a real task reach the task queue for real; the other screens show fixed data, from
`src/m3_console/static/data.js`, until the task queue has endpoints that list tasks.

## The service

The service serves the UI and a small API of its own. The UI calls the console's API alone, and the
console calls the task queue with one token, of the `admin` role. The person in front of the
console signs in nowhere yet.

| method and path | does |
|---|---|
| `GET /` | leads to `/ui/` |
| `GET /ui/` | the UI |
| `POST /api/tasks` | takes a task, `{"inputs": {...}, "deadline": "..."}`, of at most 1 MiB, and publishes it with the task queue's `POST /tasks`; answers `201` with the task's id |
| `GET /api/tasks/{id}` | reads the task with the task queue's `GET /tasks/{id}`, and answers it as the task queue does: `task`, `state` and `outcome` |
| `GET /api/config` | whether a task queue is configured |
| `GET /health` | `200` while the service answers |
| `GET /api/openapi.json` | the API's spec |

- A task's inputs are any JSON object, since the kinds of task are not settled yet. The task queue
  stores them unread, and the code that runs the task reads them.
- The console checks a task with `m3_core.Task`, as the task queue does, so a refusal names its
  field before any call. The deadline holds a time zone, and reaches the task queue in UTC.
- A task the task queue refuses comes back with the task queue's status and detail. A refused token
  gives `502`, since the person can do nothing about it, and the console logs it.
- An unreachable or failing task queue gives `502`, and a slow one `504`, after 10 seconds.
- A read takes a task's id as the task queue makes it: a UUID in lower case. The id goes into a
  path sent with the admin token, so any other id gets `404` before any call.
- A read of an unknown task gives `404`, and a read without a task queue `503`. A read changes
  nothing in the task queue: the result stays the admin's to claim.
- A number keeps its value and its type, and not its spelling.
  - An integer stays exact at any size, and `1.0` stays a decimal.
  - A decimal travels as a binary double, in the console as in the task queue: `1e2` arrives as
    `100.0`, `1.10` as `1.1`, and a decimal with more digits than a double holds is rounded to one.
  - The UI sends the inputs as they were typed, and formats them without reading their numbers:
    JavaScript would round an integer past 2^53, and write `1.0` as `1`.
  - A number out of range, such as `1e400`, is refused.
- A task is at most 1 MiB, nests at most 64 levels deep, counting its own object, and holds no
  integer longer than 4300 digits, Python's limit. The console refuses a larger one with `413` or
  `422`, before it parses the nesting.

### Other sites

The console publishes and reads with an admin token, and nobody signs in yet. So other sites must
not publish or read through a person's browser.

- A request names one of the console's host names, from `M3_FACTORY_CONSOLE_ALLOWED_HOSTS`, or gets
  `400`. A page whose domain is rebound to the console's address names its own host. `/health`
  answers any name, since a probe calls an address.
- `POST /api/tasks` takes `application/json` alone, or answers `415`. A form cannot send JSON, and a
  cross-site `fetch` of JSON needs a CORS preflight, which the console never grants.
- A write that names another `Origin`, or that the browser marks as cross-site or same-site in
  `Sec-Fetch-Site`, gets `403`. An `Origin` is the console's own when it names the request's
  `Host`, or one of the allowed host names.
- `GET /api/tasks/{id}` reads a result with the admin token. The browser keeps other sites from
  reading the answer, since the console grants no CORS; a read that names another `Origin`, or
  that the browser marks as cross-site or same-site, gets `403` all the same.
- The console serves no docs pages. FastAPI's load Swagger UI from a CDN, with inline script, on the
  origin of the admin token's API; the task queue turns them off too. The spec stays, under the
  policy.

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
| `M3_FACTORY_CONSOLE_QUEUE_URL` | the task queue's address, such as `http://task-queue:8080` |
| `M3_FACTORY_CONSOLE_TOKEN_FILE` | a file holding the console's admin token, alone |
| `M3_FACTORY_CONSOLE_UI_DIR` | another folder of the UI to serve, in place of the package's |
| `M3_FACTORY_CONSOLE_ALLOWED_HOSTS` | the host names the console answers to, split by commas: `localhost`, `127.0.0.1` and `::1` by default, or `*` for any. A port is dropped: `console.example:8443` allows `console.example` |
| `M3_FACTORY_CONSOLE_HOST`, `M3_FACTORY_CONSOLE_PORT` | where the service listens: `127.0.0.1` and `8081` by default |

- The queue's address and the token file go together. One without the other stops the service at
  start, naming the fix.
- Without both, the console serves its UI, and `POST /api/tasks` and `GET /api/tasks/{id}`
  answer `503`.
- The console listens on this host alone by default, since nobody signs in yet. The image listens
  on every interface of its container, and its network is the fence.
- Its port is 8081, since the task queue takes 8080. A console behind another name, such as a
  load balancer's, adds that name to `M3_FACTORY_CONSOLE_ALLOWED_HOSTS`.
- A proxy that rewrites `Host`, as nginx does by default, sends its upstream's name, such as
  `console`. The list then holds both names: `console.example,console`. A proxy that passes the
  browser's `Host` (`proxy_set_header Host $host;`) needs the public name alone.

## Run it

The local Compose project runs the console beside the task queue, with the admin's token
(README.md, "Run it locally"):

    deploy/compose/make-secrets.sh
    docker compose --project-directory deploy/compose up --build

The console then serves at `http://127.0.0.1:8081`. To run the console from the workspace instead,
start the task queue alone, then the console:

    docker compose --project-directory deploy/compose up --build --detach task-queue
    uv sync
    M3_FACTORY_CONSOLE_QUEUE_URL=http://127.0.0.1:8080 \
      M3_FACTORY_CONSOLE_TOKEN_FILE=deploy/compose/secrets/admin-token uv run m3-console

- The image builds from the repository's root, as the other images do:
  `docker build -f components/console/Dockerfile -t m3-console .`. It runs as an unprivileged
  user, and checks `/health`.
- The console is a package of the uv workspace. `uv run pytest` runs its tests with the others:
  against a stand-in task queue, and against the real one (`tests/test_console_with_queue.py`).
- `tests/e2e/run.sh` publishes a task through the console's image, sees the worker receive it, and
  reads its result through the console.
- `tests/browser/run.sh` submits a task on the Submit task screen, in Chromium, and sees its
  result on the task's page.

## Screens

The menu on the left holds four screens: Submit task, Queues, Workers and Tasks. The profile at
its foot opens Preferences.

| screen | route | shows |
|---|---|---|
| Submit task | `#/submit` | a JSON editor for a task's inputs and a choice of deadline, beside the request it sends; it checks that the inputs are a JSON object before it sends them |
| Queues | `#/queues` | a bar chart of the queued tasks per queue, in lexicographical order; then one row per queue with its queued and running tasks, and its completed tasks and errors of the last hour |
| Workers | `#/workers` | each worker's queue, status, last heartbeat, CPU, memory and running tasks |
| Tasks | `#/tasks` | every task with its creation time, queue, worker and status, filtered by queue, status and text, 25 to a page |
| Task | `#/tasks/<id>` | the inputs, the lease or the result, the timeline of states, and three logs: the worker's, the sandbox's and `cred-proxy`'s requests; for a real task, the inputs, the deadline, the state and the result |
| Preferences | `#/preferences` | the user, and the choice of theme |

- The console is static: HTML, CSS and JavaScript modules, with no build step.
- A screen's state lives in its route. A link to a screen opens the same view.
- Every table sorts by any column, both ways. A queue's row opens the Tasks screen, filtered to it.
- A completed task finished with success. An error finished with an error, the deadline included.
  Both count the results of the last hour.
- A worker without a heartbeat for 25 seconds shows as late. A meter turns amber at 70% and red
  at 90%.
- "Run again" on a task opens Submit task with that task's inputs, as JSON.
- A task whose id is a UUID is real: its page reads it from the task queue, through
  `GET /api/tasks/{id}`. A link to the page, or a reload, reads it again.
- A real task's page reads the task every 1.5 seconds until the task has finished. The reads stop
  when the person leaves the page.
- A hidden page reads nothing. The page reads the task again once it shows.
- A read that fails shows its reason on the page. The page reads again after 3 seconds, then
  after twice as long each time, up to 30 seconds, and the reason goes once a read works.
- A real task's page formats its inputs and its result without reading their numbers, as Submit
  task does.
- A real task's page has two hooks for a browser test. `#task-state` (`data-testid="task-state"`)
  holds the state, also in `data-state`. `#task-result` (`data-testid="task-result"`) holds the
  result as JSON, or the error, and `data-outcome` says `pending`, `result` or `error`.
- A submitted task joins the mock's list, and a reload forgets it there. The mock's tasks keep
  their fixed pages.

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

The mock shows more than the task queue holds. Each gap needs a decision before the console reads
real data.

- **List endpoints.** The task queue reads one task, and lists none. The Tasks and Queues screens
  need `GET /tasks`, and the timeline needs `GET /tasks/{id}/events`, behind the console's API.
- **A role for reading.** The `admin` role reads the tasks, and publishes them too. A `viewer` role
  would read the tasks alone.
- **Workers.** The task queue knows a worker only through its leases. The Workers screen needs the
  worker's id on each claim and heartbeat, or a registry.
- **Worker resources.** A heartbeat carries no CPU or memory. The Workers screen needs them on the
  heartbeat, or from the platform's metrics, such as the Kubernetes metrics API.
- **Running tasks.** A worker runs up to `M3_FACTORY_WORKER_MAX_CONCURRENCY` tasks side by side.
  The task queue knows which leases a worker holds once it knows the worker.
- **Users.** The task queue has tokens and roles, and no users. The profile, Submit task as a
  person, and preferences saved per user need users, through a sign-in, and a store for their
  preferences. The mock keeps a user's preferences in the browser, under the user's id.
- **Flows.** A task has no flow and no `after`. The graph in `wip/ui-mock` needs both, and the
  state `waiting` for a task whose `after` has not finished. neorc's flows may hold them instead.
- **Logs.** The worker, the sandbox and `cred-proxy` each log elsewhere. The console needs one
  place that holds them per task, such as a log store queried by task id.
- **The queue of a task.** `POST /tasks` takes no queue. The mock reads one from the inputs, as
  `"queue"`, for a task queue that holds more than one.
- **Sign-in.** The console has no authentication: anyone who reaches it publishes and reads tasks
  with its admin token. It listens on this host alone, and other sites can neither publish nor
  read through a browser; on a network it stays private until people sign in.
- **Queues.** The task queue has one queue. The mock shows eight, to test the layout; a seeded
  generator in `src/m3_console/static/data.js` makes the tasks of six of them.
- **Finish times.** A task records no finish time. The counts of the last hour need one on each
  result.
