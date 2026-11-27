# Console

The console is the interface of m3-factory for people. It submits tasks, and shows the queues,
the workers, the tasks, and each task's result and logs.

The console is a mock for now. Its data is fixed, in `static/data.js`, and no server sends it any.

## Run it

    python3 -m http.server -d components/console/static 8080

The console then serves at `http://localhost:8080`. The Dockerfile serves the same folder:

    docker build -t m3-console components/console
    docker run --rm -p 8080:8080 m3-console

## Screens

The menu on the left holds four screens: Submit task, Queues, Workers and Tasks. The profile at
its foot opens Preferences.

| screen | route | shows |
|---|---|---|
| Submit task | `#/submit` | a form for a task's queue, repository, base branch, prompt and deadline, beside the request it sends |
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
- "Run again" on a task opens Submit task with that task's inputs.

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
- A theme is a set of tokens in `static/themes.css`. A theme applies to any element with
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
  needs `GET /tasks`, `GET /tasks/{id}` and `GET /tasks/{id}/events`.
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
- **The queue of a task.** `POST /tasks` takes no queue. Submit task sends one, for a task queue
  that holds more than one queue.
- **Queues.** The task queue has one queue. The mock shows eight, to test the layout; a seeded
  generator in `static/data.js` makes the tasks of six of them.
- **Finish times.** A task records no finish time. The counts of the last hour need one on each
  result.
