# Components

m3-factory has five components, each built from a Dockerfile of its own. A component in Python
uses Python 3.12 and `uv`.

| component | folder | language | role |
|---|---|---|---|
| task queue | `components/task-queue/` | Python, FastAPI | holds the tasks and their results |
| worker | `components/worker/` | Python | runs one task at a time with NeMo Fabric and OpenShell |
| sandbox | `components/sandbox/` | a Dockerfile alone | the image of the workload inside an OpenShell sandbox |
| tools | `components/tools/` | Python, FastAPI and MCP | serves operations to the agent, as MCP tools and as an HTTP API |
| reverse proxy | `components/cred-proxy/`, `components/cred-authz/` | Envoy with Lua; Python for `cred-authz` | adds the credentials to the agent's requests |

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

The task queue is a FastAPI server with one SQLite database. It holds the least code that the
worker's loop needs.

### Endpoints

| method and path | role | does |
|---|---|---|
| `POST /tasks` | `admin` | publishes a task, and returns its id |
| `POST /tasks/claim?wait=<seconds>` | `worker` | waits up to `wait` seconds for a task, and leases it; `204` when the wait ends empty |
| `POST /tasks/{id}/heartbeat` | `worker` | extends the task's lease |
| `POST /tasks/{id}/result` | `worker` | reports the task's result or its error |
| `POST /results/claim?wait=<seconds>` | `admin` | waits up to `wait` seconds for a finished task, and hands over its result once; `204` when the wait ends empty |

- The server serves its OpenAPI spec at `/openapi.json`.
- A task's id is a random UUID. The server makes the id when the task is published.
- `POST /tasks/claim` returns the task's id, its inputs and the lease's end.

### A task

A task holds a repository, a base branch, a prompt and a deadline. The result holds Fabric's
status and output, the pushed branch, or an error.

| state | next |
|---|---|
| `queued` | `leased`, when a worker claims it |
| `leased` | `finished`, when the worker reports a result; `queued`, when the lease lapses |
| `finished` | `delivered`, when an admin claims the result |

- A lease lasts 60 seconds. The worker sends a heartbeat every 20 seconds.
- A lapsed lease returns the task to the queue. Delivery is at least once, so a task is safe to
  run twice.
- The first result of a task wins. A later result gets `409`.
- A task past its deadline finishes with the error `deadline`.

### Roles

The task queue has two fixed roles: `worker` and `admin`. Each role has the endpoints of the
table alone.

- A request carries a bearer token. The server reads the SHA-256 of each token, with its role,
  from a file named by `M3_QUEUE_TOKENS_FILE`.
- A token without a known hash gets `401`. A token on another role's endpoint gets `403`.

## Worker

The worker takes tasks from the task queue and runs each one with NeMo Fabric and OpenShell. Its
loop has four steps.

1. The worker long-polls `POST /tasks/claim`, 30 seconds at a time.
2. The worker runs the task, and sends a heartbeat every third of the lease.
3. The worker reports the result to `POST /tasks/{id}/result`, on the same host.
4. The worker polls again.

- The worker runs one task at a time. More tasks need more workers.
- A `401` or `403` stops the worker. A refused heartbeat also ends the task in hand.
- Another error is logged, and the worker polls again after one second.
- A stop finishes the task in hand, and cuts an idle poll short.
- An error message is cut to 64 KiB before the worker reports it.

### A run

1. The worker asks `cred-authz` for a job token, bound to the task and its repository.
2. The worker creates an OpenShell provider holding the job token.
3. The worker runs the task with Fabric's environment calls: `prepare_environment`, then
   `start_runtime_in`, then `release_environment`. The environment is an OpenShell sandbox from
   the image of `components/sandbox/`, with the job's provider.
4. The worker ends the run at the task's deadline.
5. The worker revokes the job token and deletes the provider.

The worker reads its settings from variables: the task queue's address, its token's file, the
gateway's address, and the address of `cred-authz`.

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
holds no secret: it calls GitHub through `cred-proxy`, with the job token of the request.

## Reverse proxy

The reverse proxy adds the credentials to the agent's requests, as
[docs/deployment/aws/overview.md](../deployment/aws/overview.md) describes.

- **`cred-proxy`** is Envoy. It serves HTTPS with a certificate from the private CA, and routes
  `/anthropic/`, `/git/github.com/`, `/github-api/` and `/tools/`.
- **`cred-authz`** is Envoy's authorization service, over HTTP, in Python. It checks the job
  token, and returns the headers that Envoy adds.
- Small changes to headers stay in Envoy, in Lua.

`cred-authz` also mints the job tokens. The worker asks for a token as a run starts, and
revokes the token as the run ends.

## Folders

```
components/
  task-queue/   Dockerfile, pyproject.toml, src/
  worker/       Dockerfile, pyproject.toml, src/
  sandbox/      Dockerfile
  tools/        Dockerfile, pyproject.toml, src/
  cred-proxy/   Dockerfile, envoy.yaml, lua/
  cred-authz/   Dockerfile, pyproject.toml, src/
deploy/
  compose/      compose.yaml, the OpenShell gateway's configuration, a script for a local CA
  aws/          the EKS manifests
docs/
  architecture/
  deployment/aws/
```

## Local Docker Compose

`deploy/compose/compose.yaml` runs every component on one host. The OpenShell gateway runs there
with its `docker` compute driver, and starts each sandbox as a container.

- The gateway mounts the Docker socket. The socket gives the gateway root on the host.
- A script in `deploy/compose/` makes a local CA and the certificates of `cred-proxy`,
  `cred-authz` and the tools server.
- The admin's and the worker's tokens come from a file next to `compose.yaml`, kept out of git.

## Open

- **The sandbox's network in Compose.** OpenShell's `docker` driver runs the workload with no
  network, through the supervisor. The way the supervisor reaches the Compose network needs a
  first run.
- **Results' lifetime.** The task queue keeps a delivered result. A cleanup comes later.
