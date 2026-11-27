# Console

The console is the interface of m3-factory for people. It shows the queues, the tasks, the
graph of a flow's tasks, and each task's result and logs.

The console is a mock for now. Its data is fixed, in `static/data.js`, and no server sends it any.

## Run it

    python3 -m http.server -d components/console/static 8080

The console then serves at `http://localhost:8080`. The Dockerfile serves the same folder:

    docker build -t m3-console components/console
    docker run --rm -p 8080:8080 m3-console

## Screens

| screen | route | shows |
|---|---|---|
| Queues | `#/` | a bar chart of the queued tasks per queue, in lexicographical order; then one row per queue with its queued and running tasks, and its completed tasks and errors of the last hour, sortable by any column |
| Queue | `#/queues/<name>` | the queue's four figures, and its tasks, filtered by state and text |
| Task | `#/tasks/<id>` | the inputs, the lease or the result, the timeline of states, and three logs: the worker's, the sandbox's and `cred-proxy`'s requests |
| Task graph | `#/graph?flow=<flow>` | a flow's tasks as a graph; a task picked in the graph shows its result and its last log lines |
| Workers | `#/workers` | each worker's source, its task in hand, and its last poll or heartbeat |
| Themes | `#/themes` | each theme, on a live preview of the graph |

- The console is static: HTML, CSS and JavaScript modules, with no build step.
- A screen's state lives in its route. A link to a screen opens the same view.
- A completed task finished with success. An error finished with an error, the deadline included.
  Both count the results of the last hour.
- The base theme follows the system's light or dark mode.

## Themes

The console has seven themes. The picker under the menu chooses one, and the browser keeps the
choice; `?theme=<name>` in the address opens one.

| theme | look | graph |
|---|---|---|
| `studio` | the base theme, light or dark with the system | curved edges, 8px corners |
| `telemetry` | deep navy, a cyan accent, monospace labels, a dot grid | square edges with round bends, handles, flowing live edges |
| `ember` | charcoal with a coral glow, warm and rounded | curved edges, 14px corners |
| `neon` | glass panels on near-black, violet handles, a teal button | curved edges, handles, flowing live edges |
| `schematic` | paper and ink, square corners, thick rules, hard shadows | square edges, mint header bands |
| `amber` | cream paper, honey accents, soft rounded cards | curved edges, 18px corners |
| `clean` | white, electric blue, large type, faint dots | straight edges, handles |

- Each theme draws on one family of styles among node-based tools, from React Flow's showcase.
  A theme copies no product's name, logo or assets.
- A theme's colours, fonts and corners are tokens in `static/themes.css`. Its edge routing and
  node shape are in `THEMES`, in `static/app.js`.
- A theme names its fonts with system fallbacks, and loads no font from the network.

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
- **Flows.** A task has no flow and no `after`. The graph needs both, and the state `waiting` for
  a task whose `after` has not finished. neorc's flows may hold them instead of the task queue.
- **Logs.** The worker, the sandbox and `cred-proxy` each log elsewhere. The console needs one
  place that holds them per task, such as a log store queried by task id.
- **Queues.** The task queue has one queue. The mock shows eight, to test the layout; a seeded
  generator in `static/data.js` makes the tasks of six of them.
- **Finish times.** A task records no finish time. The counts of the last hour need one on each
  result.
