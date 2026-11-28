# Components

m3-factory has six components, each built from a Dockerfile of its own. A component in Python
uses Python 3.12 and `uv`.

| component | folder | language | role |
|---|---|---|---|
| task queue | `components/task-queue/` | Python, FastAPI | holds the tasks and their results |
| worker | `components/worker/` | Python | runs up to `M3_FACTORY_WORKER_MAX_CONCURRENCY` tasks in parallel with NeMo Fabric and OpenShell |
| sandbox | `components/sandbox/` | a Dockerfile alone | the image of the workload inside an OpenShell sandbox |
| tools | `components/tools/` | Python, FastAPI and MCP | serves operations to the agent, as MCP tools and as an HTTP API |
| reverse proxy | `components/cred-proxy/`, `components/cred-authz/` | Envoy with Lua; Python for `cred-authz` | adds the credentials to the agent's requests |
| console | `components/console/` | Python, FastAPI; HTML, CSS and JavaScript | submits tasks, and shows the queues, workers, tasks, results and logs to people |

The components share the library `m3-core`, with the models and the ports. Each port has adapters,
in packages of their own ([ports-and-adapters.md](ports-and-adapters.md)).

The local Docker Compose project is in `deploy/compose/`. The AWS deployment is in
`deploy/aws/`, and [docs/deployment/aws/overview.md](../deployment/aws/overview.md) describes it.

```
admin ──publish──► task queue ◄──claim / heartbeat / result── worker ──► openshell-gateway
  ▲                    │                                         │              │
  └───claim results────┘                                         │ Fabric       ▼
                                                                 └──────► sandbox-<task>
                                                                           │ Claude Code
                                                    tools ◄──cred-proxy ◄──┘
                                                      └────►cred-proxy ──► Anthropic, GitHub
```

## Task queue

The task queue is a FastAPI server. It holds the least code that the worker's loop needs.

- The task queue keeps its tasks in PostgreSQL. `M3_QUEUE_DATABASE_URL` holds the database's URL.
- The task queue reads libpq's variables without that URL. `PGHOST` and `PGPASSFILE` are two of
  them.
- The task queue creates its table as it starts. Replicas of the task queue share the database.
- The task queue announces each queued task through a `Delivery`. The base delivery wakes the
  long polls of `POST /tasks/claim`.

### Endpoints

| method and path | role | does |
|---|---|---|
| `POST /tasks` | `admin` | publishes a task, and returns its id |
| `GET /tasks/{id}` | `admin` | reads the task: its inputs, its deadline, its state, and its outcome once its run has ended |
| `POST /tasks/claim?wait=<seconds>` | `worker` | waits up to `wait` seconds for a task, and leases it; `204` when the wait ends empty |
| `POST /tasks/{id}/claim` | `worker` | leases the task with this id; `409` when another worker holds it, or it has ended |
| `POST /tasks/{id}/heartbeat?lease=<lease>` | `worker` | extends the lease; `409` when the task is no longer under it |
| `POST /tasks/{id}/result?lease=<lease>` | `worker` | reports the result or the error of the task's run; `409` when the task is no longer under the lease |
| `POST /results/claim?wait=<seconds>` | `admin` | waits up to `wait` seconds for a finished task, and hands over its result; `204` when the wait ends empty |
| `POST /results/{id}/ack` | `admin` | acknowledges the task's result, which is handed over no more |

- The server serves its OpenAPI spec at `/openapi.json`.
- A task's id is a random UUID. The server makes the id when the task is published.
- Both claims return the lease's id and its end, with the task's id, its inputs and its deadline.
- `GET /tasks/{id}` returns `task`, `state` and `outcome`. The outcome is `null` until the task
  has finished.
- A read changes nothing. A read takes no lease, holds no result and acknowledges none, and a
  delivered task reads the same as before.
- A `wait` lasts 60 seconds at most. A claim without `wait` answers at once.
- `POST /tasks/{id}/claim` serves the task sources that learn of a task elsewhere, such as SQS.

### A task

A task holds inputs and a deadline. The inputs are a JSON object, and each kind of task defines
its own.

A result holds a JSON value or an error, and one alone. The task queue stores the inputs and the
result unread.

| state | next |
|---|---|
| `queued` | `leased`, when a worker claims it |
| `leased` | `finished`, when the worker reports a result; `queued`, when the lease lapses |
| `finished` | `delivered`, when an admin acknowledges the result |

- A lease lasts 60 seconds. The worker sends a heartbeat every 20 seconds.
- A lapsed lease returns the task to the queue, and the delivery announces it again. Delivery is
  at least once, so a task is safe to run twice.
- A lease has an id of its own. A heartbeat and a result name their lease, and get `409` once the
  lease has lapsed or another worker holds the task.
- A task takes one result, from the worker that holds its lease. A task that no worker holds
  takes none.
- A task past its deadline finishes with the error `deadline`. A result that comes after the
  deadline gets `409`.
- A claimed result stays in the admin's hands for 60 seconds. The task queue hands it over again
  after that, unless the admin acknowledged it, so an admin may get a result twice.
- The server looks for lapsed leases and passed deadlines every second.

### Roles

The task queue has two fixed roles: `worker` and `admin`. Each role has the endpoints of the
table alone.

- A request carries a bearer token. The server reads the SHA-256 of each token, with its role,
  from a file named by `M3_QUEUE_TOKENS_FILE`.
- Each line of the file holds a role and a hash in hex. A role may have many tokens.
- A hash appears once in the file. A hash on two lines stops the server at start.
- A token without a known hash gets `401`. A token on another role's endpoint gets `403`.
- The `admin` role reads the tasks, as the console does. A role that reads alone, such as
  `viewer`, is still open ([components/console/README.md](../../components/console/README.md),
  "Open").

## Worker

The worker takes tasks from the task queue and runs each one with NeMo Fabric and OpenShell. Its
loop has four steps.

1. The worker takes a lease from its `TaskSource`. The base source long-polls `POST /tasks/claim`,
   30 seconds at a time.
2. The worker runs the task, and sends a heartbeat every third of the lease.
3. The worker reports the result to `POST /tasks/{id}/result`, on the same host, under its lease.
4. The worker polls again, while it holds fewer than `M3_FACTORY_WORKER_MAX_CONCURRENCY` tasks.

- The worker runs up to `M3_FACTORY_WORKER_MAX_CONCURRENCY` tasks in parallel. The variable
  defaults to 1.
- A `401` or `403` stops the worker. A refused heartbeat also ends the tasks in hand.
- A `409` or `404` on a heartbeat means a lost lease. The worker ends that task's run, reports
  nothing for it, and frees its place.
- Another error is logged. A failed poll is tried again after one second.
- A stop finishes the tasks in hand, and cuts an idle poll short. The task queue queues again at
  once a task that it leased as the poll's client left.
- An error message is cut to 64 KiB before the worker reports it.

### A run

The `Runner` runs a task. The `Runner` is a library function, apart from the loop, so a neorc
handler calls it too ([ports-and-adapters.md](ports-and-adapters.md), "The neorc worker").

The run with Fabric and OpenShell is yet to come. The `Runner` prints `task received` with the
task's id for now, and reports the result `received`.

1. The worker asks `cred-authz` for a task token, bound to the task and its repository.
2. The worker creates an OpenShell provider holding the task token.
3. The worker runs the task with Fabric's environment calls: `prepare_environment`, then
   `start_runtime_in`, then `release_environment`. The environment is an OpenShell sandbox from
   the image of `components/sandbox/`, with the task's provider.
4. The worker ends the run at the task's deadline.
5. The worker revokes the task token and deletes the provider.

The worker reads its settings from variables:

| variable | holds |
|---|---|
| `M3_FACTORY_WORKER_QUEUE_URL` | the task queue's address |
| `M3_FACTORY_WORKER_TOKEN_FILE` | the file with the worker's token |
| `M3_FACTORY_WORKER_MAX_CONCURRENCY` | the most tasks in parallel, 1 by default |

The gateway's address and the address of `cred-authz` come with the run.

## Sandbox

The sandbox image is the workload of an OpenShell sandbox. The worker names the image; the image
has no service of its own.

- The image holds Fabric's runtime, the adapter `nvidia.fabric.claude`, Claude Code, git and the
  trust bundle of the private CA.
- Claude Code reads `ANTHROPIC_BASE_URL`, which points at `cred-proxy`.
- git rewrites `https://github.com/` to the route of `cred-proxy`, with `url.<base>.insteadOf`.

## Tools

The tools server serves operations to the agent. Each operation is one Python function, served
two ways from the same code.

| way | path | for |
|---|---|---|
| MCP, over streamable HTTP | `/mcp` | the agent's tool calls |
| HTTP API, with an OpenAPI spec | `/api`, `/openapi.json` | the agent's scripts |

- A script calls many operations in one run of code. The agent then spends one tool call on a
  loop over many items.
- The tools server replaces the command-line tools that take no base URL, such as `gh`.
- The first operations cover GitHub: pull requests, their comments and their checks.

The agent reaches the tools server through `cred-proxy`, at the route `/tools/`. The tools server
holds no secret: it calls GitHub through `cred-proxy`, with the task token of the request.

## Reverse proxy

The reverse proxy adds the credentials to the agent's requests, as
[docs/deployment/aws/overview.md](../deployment/aws/overview.md) describes.

- **`cred-proxy`** is Envoy. It serves HTTPS with a certificate from the private CA, and routes
  `/anthropic/`, `/git/github.com/`, `/github-api/` and `/tools/`.
- **`cred-authz`** is Envoy's authorization service, over HTTP, in Python. It checks the task
  token, and returns the headers that Envoy adds.
- Small changes to headers stay in Envoy, in Lua.

`cred-authz` also mints the task tokens. The worker asks for a token as a run starts, and
revokes the token as the run ends.

### A request

1. Envoy's Lua filter drops the credentials that the agent wrote itself: `authorization`,
   `proxy-authorization`, `x-api-key` and `cookie`.
2. Envoy sends the request's method, path and `x-task-token` header to `cred-authz`, under
   `/check`.
3. `cred-authz` finds the grant of the task token, and checks the path against it.
4. `cred-authz` answers `200` with the route's credential. Envoy adds that header, removes
   `x-task-token`, and sends the request to the route's upstream.

| route | paths accepted | header added |
|---|---|---|
| `/anthropic/` | every path | `x-api-key` |
| `/git/github.com/` | `<owner>/<name>/` and `<owner>/<name>.git/` of the task's repository | `Authorization`, as Basic |
| `/github-api/` | `repos/<owner>/<name>` of the task's repository, and the paths under it | `Authorization`, as Bearer |
| `/tools/` | every path | none; the route keeps `x-task-token` |

- Envoy normalizes a path before the check, and refuses an encoded slash with `400`.
  `cred-authz` refuses a dot segment, and an encoded slash, backslash, dot or percent sign.
- A refusal is a `403`, with its reason as text. A path without a route gets `404`.
- A failure is a `503`: `cred-authz` down, a missing or unusable secret, or GitHub giving no
  token.
- `/healthz` answers `200` without a task token, for a probe.
- The access log is one JSON line per request, on standard output: `time`, `task`, `route`,
  `method`, `path` and `status`. A refusal names its task too, when its token is valid.

`cred-authz` answers a check with the credential itself. The network lets `cred-proxy` and the
worker alone reach `cred-authz`.

### The task tokens

| method and path | does |
|---|---|
| `POST /tokens` | mints a token for a `task`, a `repository` and a `deadline`; returns its `id`, the `token` and its `expires` |
| `DELETE /tokens/{id}` | revokes the token of this id; `204`, also for a token already gone |

- The token API takes the worker's bearer token. `cred-authz` reads the SHA-256 of each token,
  with its role, from the file named by `M3_AUTHZ_TOKENS_FILE`.
- The file has the format of the task queue's, so one file serves both. A token without a known
  hash gets `401`, and a token of another role gets `403`.
- A `repository` is `owner/name` on github.com, without `.git`. A `deadline` is an RFC 3339 time
  with its offset.
- A token ends at its deadline, or when the worker revokes it. A token lives
  `M3_AUTHZ_TOKEN_MAX_HOURS` at most, whatever its deadline, and `expires` holds its true end.
- `cred-authz` keeps the grants in memory, under the SHA-256 of their tokens.
- `cred-authz` mints the GitHub App token of a task at the first request that needs it. A token
  within five minutes of its end is replaced.
- The GitHub App token of a task holds three permissions on its repository: `contents: write`,
  `pull_requests: write` and `metadata: read`. The App holds these at least, and a wider App
  widens no task.

### Settings

| variable of `cred-authz` | default | holds |
|---|---|---|
| `M3_AUTHZ_TOKENS_FILE` | none | the file of the worker's token hashes |
| `M3_AUTHZ_TOKEN_MAX_HOURS` | `6` | the longest life of a task token, in hours |
| `M3_GITHUB_APP_ID` | none | the id, or the client id, of the GitHub App |
| `M3_GITHUB_API_URL` | `https://api.github.com` | the address of GitHub's API |
| `M3_SECRET_SOURCE` | `file` | the adapter of `SecretSource` |
| `M3_SECRETS_DIR` | `/run/secrets` | the folder of the `file` adapter |
| `M3_AUTHZ_PORT` | `8443` | the port |
| `M3_AUTHZ_TLS_CERT`, `M3_AUTHZ_TLS_KEY` | `/etc/m3/tls/tls.crt`, `/etc/m3/tls/tls.key` | the certificate of `cred-authz` |

- `cred-authz` reads two secrets: `anthropic-api-key` and `github-app-private-key`.
- `cred-proxy` has no variable. Its `envoy.yaml` names its upstreams `cred-authz` and `tools`,
  on port 8443, and their certificates carry those names.
- `cred-proxy` listens on 8443. It reads `tls.crt`, `tls.key` and the private CA's `ca.crt` from
  `/etc/m3/tls/`.

## Console

The console is the interface for people. It submits tasks, and shows the queues, the workers, the
tasks, and each task's result and logs.

- The console is a FastAPI service that serves the UI under `/ui/`, as neorc's manager does.
- The console calls the task queue with one token, of the `admin` role. People sign in nowhere
  yet.
- Submit task takes a task's inputs, any JSON object, and a deadline, and publishes them with
  `POST /tasks`.
- The Task screen reads a task with `GET /tasks/{id}`. The screen reads it again until the task
  has finished.
- `M3_FACTORY_CONSOLE_QUEUE_URL` holds the task queue's address, and
  `M3_FACTORY_CONSOLE_TOKEN_FILE` names the file with the admin's token.
- The other screens show fixed data, until the task queue has endpoints that list tasks.
  [components/console/README.md](../../components/console/README.md) lists them.

## Folders

```
components/
  core/         pyproject.toml, src/: m3-core, the models and the ports
  task-queue/   Dockerfile, pyproject.toml, src/
  worker/       Dockerfile, pyproject.toml, src/
  worker-neorc/ Dockerfile, neorc-code/
  adapters/
    redis/      pyproject.toml, src/: m3-redis
    sqs/        pyproject.toml, src/: m3-sqs
    aws-secrets/ pyproject.toml, src/: m3-aws-secrets
  sandbox/      Dockerfile
  tools/        Dockerfile, pyproject.toml, src/
  cred-proxy/   Dockerfile, envoy.yaml, lua/
  cred-authz/   Dockerfile, pyproject.toml, src/
  console/      Dockerfile, pyproject.toml, src/: the console, with its UI in src/m3_console/static/
deploy/
  compose/      compose.yaml, a script for the local secrets, the OpenShell gateway's
                configuration, a script for a local CA
  aws/          the EKS manifests, and images/: the AWS images of the task queue, the worker
                and cred-authz
docs/
  architecture/
  deployment/aws/
tests/          the tests of the worker with the task queue, e2e/: a task through the images,
                and proxy/: a task's credentials through cred-proxy and cred-authz
pyproject.toml  the uv workspace of the Python packages, with uv.lock
```

## Local Docker Compose

`deploy/compose/compose.yaml` runs every component on one host. The OpenShell gateway runs there
with its `docker` compute driver, and starts each sandbox as a container.

- The gateway mounts the Docker socket. The socket gives the gateway root on the host.
- A script in `deploy/compose/` makes a local CA and the certificates of `cred-proxy`,
  `cred-authz` and the tools server.
- `make-secrets.sh` makes the admin's and the worker's tokens and the database's password. The
  files stay next to `compose.yaml`, out of git.
- The Compose project runs the task queue, its PostgreSQL and a worker for now. The other
  components join as they are built.

## Open

- **The sandbox's network in Compose.** OpenShell's `docker` driver runs the workload with no
  network, through the supervisor. The way the supervisor reaches the Compose network needs a
  first run.
- **Results' lifetime.** The task queue keeps a delivered result. A cleanup comes later.
- **The task tokens of two replicas.** `cred-authz` keeps the task tokens in memory, so a restart
  forgets the tokens of the tasks in hand. Two replicas need a store they share.
- **A second fence around `cred-authz`.** A check answers with the credential itself, and the
  network alone keeps others from asking. A client certificate on `cred-authz` would let
  `cred-proxy` and the worker alone ask, whoever else holds a task token.
