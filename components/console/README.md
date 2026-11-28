# Console

The console is the interface of m3-factory for people. It submits tasks, and shows the queues,
the workers, the tasks, and each task's result and logs.

The console is a FastAPI service, `m3-console`, and the web UI it serves. Submit task reaches the
task queue for real; the other screens show fixed data, from `src/m3_console/static/data.js`, until
the task queue has endpoints to read.

## The service

The service serves the UI and a small API of its own. The UI calls the console's API alone, and the
console calls the task queue with one token, of the `admin` role. The person in front of the
console signs in nowhere yet.

| method and path | does |
|---|---|
| `GET /` | leads to `/ui/` |
| `GET /ui/` | the UI |
| `POST /api/tasks` | takes any JSON object of at most 1 MiB, and publishes it with the task queue's `POST /tasks`, as it is; answers `201` with the task's id |
| `GET /api/config` | whether a task queue is configured |
| `GET /health` | `200` while the service answers |
| `GET /api/docs`, `GET /api/openapi.json` | the API's documentation |

- A task's fields are not settled yet. The console checks that a task is a JSON object, and the
  task queue checks the rest.
- A task the task queue refuses comes back with the task queue's status and detail. A refused token
  gives `502`, since the person can do nothing about it, and the console logs it.
- An unreachable or failing task queue gives `502`, and a slow one `504`, after 10 seconds.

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
| `M3_QUEUE_URL` | the task queue's address, such as `https://task-queue:8000` |
| `M3_QUEUE_TOKEN_FILE` | a file holding the console's admin token, alone |
| `M3_CONSOLE_UI_DIR` | another folder of the UI to serve, in place of the package's |
| `M3_CONSOLE_HOST`, `M3_CONSOLE_PORT` | where the service listens: `0.0.0.0` and `8080` by default |

- `M3_QUEUE_URL` and `M3_QUEUE_TOKEN_FILE` go together. One without the other stops the service at
  start, naming the fix.
- Without both, the console serves its UI, and `POST /api/tasks` answers `503`.

## Run it

    cd components/console
    uv sync
    M3_QUEUE_URL=http://localhost:8000 M3_QUEUE_TOKEN_FILE=./admin-token uv run m3-console

The console then serves at `http://localhost:8080`. The image does the same:

    docker build -t m3-console components/console
    docker run --rm -p 8080:8080 -e M3_QUEUE_URL=http://task-queue:8000 \
      -e M3_QUEUE_TOKEN_FILE=/run/secrets/queue-token \
      -v ./admin-token:/run/secrets/queue-token:ro m3-console

- The image runs as an unprivileged user, and checks `/health`.
- The tests run with `uv run pytest`, and need no task queue: a stand-in answers in its place.
  CI runs them, with ruff and mypy, and builds the image (`.github/workflows/console.yml`).

## Screens

The menu on the left holds four screens: Submit task, Queues, Workers and Tasks. The profile at
its foot opens Preferences.

| screen | route | shows |
|---|---|---|
| Submit task | `#/submit` | a JSON editor for a task, beside the request it sends; it checks that the task is a JSON object before it sends it |
| Queues | `#/queues` | a bar chart of the queued tasks per queue, in lexicographical order; then one row per queue with its queued and running tasks, and its completed tasks and errors of the last hour |
| Workers | `#/workers` | each worker's queue, status, last heartbeat, CPU, memory and running tasks |
| Tasks | `#/tasks` | every task with its creation time, queue, worker and status, filtered by queue, status and text, 25 to a page |
| Task | `#/tasks/<id>` | the inputs, the lease or the result, the timeline of states, and three logs: the worker's, the sandbox's and `cred-proxy`'s requests |
| Preferences | `#/preferences` | the user, and the choice of theme |

- The console is static: HTML, CSS and JavaScript modules, with no build step.
- A screen's state lives in its route. A link to a screen opens the same view.
- Every table sorts by any column, both ways. A queue's row opens the Tasks screen, filtered to it.
- A completed task finished with success. An error finished with an error, the deadline included.
  Both count the results of the last hour.
- A worker without a heartbeat for 25 seconds shows as late. A meter turns amber at 70% and red
  at 90%.
- "Run again" on a task opens Submit task with that task's inputs, as JSON.
- A submitted task joins the mock's list, so its page opens; a reload forgets it.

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

- **Read endpoints.** The task queue has no endpoint that lists tasks or reads one. The console
  needs `GET /tasks`, `GET /tasks/{id}` and `GET /tasks/{id}/events`, behind its own API.
- **The answer of `POST /tasks`.** The spec says the task queue returns the task's id. The console
  reads it from `{"id": "..."}`.
- **A role for reading.** The two roles `worker` and `admin` cover no read. A `viewer` role would
  read the tasks alone.
- **Reading a result.** `POST /results/claim` hands a result over once. The console reads a result
  without claiming it.
- **Workers.** The task queue knows a worker only through its leases. The Workers screen needs the
  worker's id on each claim and heartbeat, or a registry.
- **Worker resources.** A heartbeat carries no CPU or memory. The Workers screen needs them on the
  heartbeat, or from the platform's metrics, such as the Kubernetes metrics API.
- **Running tasks.** A worker runs one task at a time, so its running tasks are 0 or 1. The column
  allows more, for a worker that runs tasks side by side later.
- **Users.** The task queue has tokens and roles, and no users. The profile, Submit task as a
  person, and preferences saved per user need users, through a sign-in, and a store for their
  preferences. The mock keeps a user's preferences in the browser, under the user's id.
- **Flows.** A task has no flow and no `after`. The graph in `wip/ui-mock` needs both, and the
  state `waiting` for a task whose `after` has not finished. neorc's flows may hold them instead.
- **Logs.** The worker, the sandbox and `cred-proxy` each log elsewhere. The console needs one
  place that holds them per task, such as a log store queried by task id.
- **The queue of a task.** `POST /tasks` takes no queue. A task names one in its JSON, as
  `"queue"`, for a task queue that holds more than one.
- **Sign-in.** The console has no authentication: anyone who reaches it publishes tasks with its
  admin token. It stays on a private network until people sign in.
- **Queues.** The task queue has one queue. The mock shows eight, to test the layout; a seeded
  generator in `src/m3_console/static/data.js` makes the tasks of six of them.
- **Finish times.** A task records no finish time. The counts of the last hour need one on each
  result.
