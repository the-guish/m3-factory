# Components

m3-factory has six components, each built from a Dockerfile of its own. A component in Python
uses Python 3.12 and `uv`.

| component | folder | language | role |
|---|---|---|---|
| task queue | `components/task-queue/` | Python, FastAPI | holds the tasks and their results |
| worker | `components/worker/` | Python | runs up to `M3_FACTORY_WORKER_MAX_CONCURRENCY` tasks in parallel with NeMo Fabric, in an OpenShell sandbox that it keeps |
| sandbox | `components/sandbox/` | a Dockerfile alone | the image of a worker's OpenShell sandbox, with the three harnesses |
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
                                                                 └──────► sandbox-<worker>
                                                                           │ the harness
                                                    tools ◄──cred-proxy ◄──┘
                                                      └────►cred-proxy ──► Anthropic, OpenAI, GitHub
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

The worker takes tasks from the task queue and runs each one with NeMo Fabric, in an OpenShell
sandbox that the worker keeps. Its loop has four steps.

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

The `Runner` runs a task. `M3_RUNNER` names the runner.

| runner | does |
|---|---|
| `fabric-openshell` | runs an agent's task with NeMo Fabric, in the worker's OpenShell sandbox; the default |
| `receipt` | prints `task received` with the task's id, and reports the result `received` |

- The `Runner` is a library function, apart from the loop. A neorc handler calls it too
  ([ports-and-adapters.md](ports-and-adapters.md), "The neorc worker").
- The `receipt` runner stands in for a run where no OpenShell gateway is. The journeys that run
  no agent name it (`tests/e2e/compose.yaml`).
- The worker closes its runner as it stops. The `fabric-openshell` runner then ends its sandbox.

The `fabric-openshell` runner takes seven steps for a task.

1. The worker reads the task's inputs. A wrong field ends the task with an error that names the
   field.
2. The worker asks Fabric's descriptor of the adapter whether the harness takes the task. A
   refused task takes no workspace.
3. The worker reserves a free workspace, and checks the task's repositories out there.
4. The worker runs `prepare_env_exec`, then `run_tests_exec`, of a code task, in the workspace's
   folder. A failure of either ends the task, and the agent does not start.
5. The worker starts the harness in the workspace's folder, and hands it the task. Fabric's
   calls are `attach_environment`, then `start_runtime_in`, then one invocation.
6. The worker pushes the branches of a code task, and opens its draft pull requests.
7. The worker frees the workspace, whatever the run's end.

- A run ends at the task's deadline. The two executables and the agent each get the time left.
- A code task keeps 60 seconds before its deadline for its pushes and its drafts. Its agent ends
  that much earlier, and a code task with less time than that does not start.
- A cancelled run stops its agent while the agent works, and frees its workspace. Fabric answers
  a cancellation only once an invocation has ended, so the worker stops the runtime itself.

### The tasks

A task of an agent is a code task or a review task. Both name their harness and their model as
NeMo Fabric does.

```json
{
  "kind": "code",
  "repositories": [{ "name": "owner/name", "base_branch": "main" }],
  "prompt": "...",
  "prepare_env_exec": "name/scripts/prepare-env.sh",
  "run_tests_exec": "name/scripts/run-tests.sh",
  "harness": {
    "adapter_id": "nvidia.fabric.codex",
    "settings": { "reasoning_effort": "high" }
  },
  "model": { "provider": "openai", "model": "..." }
}
```

```json
{
  "kind": "review",
  "pull_request": "https://github.com/owner/name/pull/12",
  "run_tests_exec": "name/scripts/run-tests.sh",
  "harness": { "adapter_id": "nvidia.fabric.claude" },
  "model": { "provider": "anthropic", "model": "..." }
}
```

- `repositories` names the repositories that the agent works on, each from its base branch. A
  task names one repository or several.
- `prepare_env_exec` and `run_tests_exec` hold the path of an executable, from the workspace's
  folder. Both are optional, and the worker runs both there before the agent of a code task.
- `prepare_env_exec` sets the workspace up. What it makes stays in the workspace, so its author
  writes it to refresh a virtual environment that is already there.
- `run_tests_exec` runs the tests. A code task whose tests fail before its agent starts ends with
  the tests' output as its error.
- `harness.adapter_id` holds the id of the harness's Fabric adapter. The harnesses are Claude Code
  (`nvidia.fabric.claude`), Codex (`nvidia.fabric.codex`) and OpenCode (`nvidia.fabric.opencode`).
- `harness.settings.reasoning_effort` holds one of the harness's own effort values. A task without
  it leaves the harness its default.
- Each harness has its own effort values, and Fabric's descriptor of the adapter lists them. The
  worker keeps no list of its own.
- Fabric's OpenCode adapter takes no effort. A task that sets one on OpenCode is refused.
- A task chooses the effort alone among the harness's settings. The worker holds the others.

A code task ends in draft pull requests.

- The agent works on the branch `m3/task-<id>` of each repository, and commits there. The worker
  pushes each branch that holds commits, and opens its draft pull request.
- A draft takes the subject of the branch's last commit as its title. Its description is the
  `summary` of the agent's answer.
- The result holds `response`, `usage`, `pull_requests`, `uncommitted` and `failed`. `response`
  holds the agent's answer, a JSON object.
  `pull_requests` lists each draft's repository, branch and link, and `uncommitted` names the
  repositories where the agent left changes without a commit.
- A draft that fails leaves the other drafts open. `failed` then lists the repository, its
  branch and the failure, and a task with no draft open ends with the failure as its error.
- A task that runs twice pushes over its branch. It keeps the pull request of its first run.

A review task ends with the review.

- `pull_request` holds the link of a pull request on github.com. The worker checks the request's
  head out in the workspace.
- The agent reads the request's title and its base branch. The task's result holds `response`,
  the agent's answer, and `usage`.
- The worker runs neither executable of a review. Both are the pull request's own code, so the
  agent reads their paths, and runs them when the review needs them.

### The answers

An agent's answer is one JSON object, and nothing else. The worker asks each agent for it, and
stores it as the result's `response`.

- A code task's answer holds a `summary` with text: what the agent did. The object may hold more
  fields.
- A review's answer holds the review in its `review`. The worker asks for the field, and checks
  the object alone.
- The worker takes an answer inside one fenced block too, as a harness often writes JSON.
- The worker refuses another answer, and asks the agent once more, in the same session. Its
  question says what is wrong.
- A second answer that is refused ends the task with an error, which shows the answer's start. A
  code task then pushes no branch, and opens no draft.
- The usage is the usage of the last answer.

### The sandbox of a worker

A worker has one sandbox, and keeps it while the worker lives. Fabric's `prepare_environment`
makes the sandbox at the first task, from the image of `components/sandbox/`.

- The sandbox holds the clones and the workspaces. A sandbox that the gateway recycled is made
  again at the next task, with fresh clones.
- The gateway's word alone ends a sandbox. A gateway that gives no answer fails the task that
  asked, and the sandbox stays for the others.
- The tasks of a worker share its sandbox. A task can read the workspace of a task that runs at
  the same time.
- Fabric binds an environment to one folder. So each run attaches to the sandbox anew, with the
  folder of its own workspace.
- OpenShell's SDK runs the worker's own commands in the sandbox: git, the two executables and the
  calls to GitHub's API. Fabric's SDK runs none.
- The sandbox ends no command early. So a cancelled task keeps its workspace, and the clones it
  was fetching, until its command has ended.

The worker has this one shape for now. A setting will later choose a sandbox per workspace, for
tasks that must not see each other.

### The sandbox's token

The sandbox reaches the models and GitHub through `cred-proxy`, with one token.

- The worker asks `cred-authz` for a token per sandbox. The token names every repository of the
  worker's list, and its `task` holds the sandbox's name.
- The worker hands the token to the gateway, as a provider of the profile `m3-cred-proxy`. The
  sandbox then holds a placeholder, and OpenShell swaps it on the way to `cred-proxy` alone.
- OpenShell swaps a placeholder in one place of a request. So the profile gives the token two
  variables: `TASK_TOKEN` for a bearer, and `TASK_TOKEN_KEY` for `x-api-key`.
- The worker moves the token's deadline forward a quarter into the token's life, as `cred-authz`
  answered it. A dead worker's token ends by itself.
- A token that `cred-authz` forgot makes the worker's sandbox again at the next task. `cred-authz`
  forgets its tokens as it restarts.
- The worker revokes the token and deletes the provider as the sandbox ends.

`deploy/openshell/m3-cred-proxy.yaml` holds the profile. An operator imports it into the gateway
once.

### The workspaces

```
/sandbox/
  repos/<owner>/<name>/             one clone of each repository
  workspaces/workspace-1/<name>/    a worktree of each clone
  workspaces/workspace-2/<name>/
```

- The settings name the repositories. The sandbox keeps one clone of each, and a task that names
  another repository is refused.
- A workspace holds a worktree of every repository, in a folder of the repository's own name. Two
  repositories of one name stop the worker at start.
- The worker has `M3_FACTORY_WORKER_MAX_CONCURRENCY` workspaces at most. The lowest free number
  goes first, so a second workspace is made only when two tasks run at once.
- A checkout fetches the repository, and brings its worktree to the base branch as GitHub has
  it. The checkout drops what the last task changed in the tracked files, and its untracked files.
- The files that git ignores stay. So a virtual environment is made once per workspace.
- A freed workspace keeps what its task left there. The next task finds the ignored files of the
  last one, and what its `prepare_env_exec` installed.
- A reservation repairs what a task broke. A worktree that was deleted is made again, a lock that
  a killed git left is removed, and a clone takes its place only once it is whole.
- Each clone keeps the header that carries the token's placeholder. So the agent's own git
  reaches the repository as the worker's does.

### Settings

The worker reads its settings from variables:

| variable | holds |
|---|---|
| `M3_FACTORY_WORKER_QUEUE_URL` | the task queue's address |
| `M3_FACTORY_WORKER_TOKEN_FILE` | the file with the worker's token |
| `M3_FACTORY_WORKER_MAX_CONCURRENCY` | the most tasks in parallel, and the most workspaces; 1 by default |
| `M3_RUNNER` | the runner, `fabric-openshell` by default |
| `M3_FABRIC_OPENSHELL_SETTINGS_FILE` | the file with the settings of the `fabric-openshell` runner |

The settings file of the `fabric-openshell` runner is TOML. A relative path in it starts at the
file's folder.

```toml
policy_file = "sandbox-policy.yaml"
repositories = ["owner/name", "owner/other"]

[connection]
gateway = "https://openshell-gateway.m3.internal:8080"

[sandbox]
image = "sha256:..."
task_discovery_paths = ["/opt/opencode/node_modules/nemo-fabric-adapters-opencode"]

[credentials]
url = "https://cred-authz.m3.internal:8443"
token_file = "worker-token"
ca_file = "ca.crt"

[github]
url = "https://cred-proxy.m3.internal:8443/git/github.com"
api_url = "https://cred-proxy.m3.internal:8443/github-api"

[git]
user_name = "m3-factory"
user_email = "m3-factory@example.com"

[harnesses."nvidia.fabric.claude"]
settings = { permission_mode = "bypassPermissions" }

[harnesses."nvidia.fabric.claude".models.anthropic]
api_key_env = "TASK_TOKEN_KEY"
base_url = "https://cred-proxy.m3.internal:8443/anthropic"

[harnesses."nvidia.fabric.codex".models.openai]
api_key_env = "TASK_TOKEN"
base_url = "https://cred-proxy.m3.internal:8443/openai/v1"
```

- `repositories` holds the repositories that the sandbox keeps a clone of. A task names its
  repositories among them.
- `connection` holds the gateway's connection, as Fabric's OpenShell provider reads it.
  `openshell` holds the same gateway for OpenShell's SDK, where the two differ.
- An `https` gateway gets TLS from OpenShell's SDK too. The system's roots check its certificate,
  unless `openshell.ca_file` names a CA.
- `policy_file` names the sandbox's OpenShell policy. The worker reads it once as it starts, and
  a missing file stops the start.
- `sandbox.image` holds a digest or a local image id. OpenShell takes no moving tag.
- `sandbox.task_discovery_paths` names where the image keeps an adapter's descriptor. An adapter
  that no Python package installs needs it, as OpenCode's does.
- `credentials` holds the address of `cred-authz`, and the file with the worker's token for it.
  `sandbox.providers` names more providers of the gateway for the sandbox.
- `github` holds the routes of `cred-proxy` to github.com and to GitHub's API. `auth_header`
  names the header that carries the token, `Authorization: Bearer` by default.
- `git` holds who the agent's commits are from. The worker writes it into each clone.
- `harnesses` holds each harness that this worker runs, by the id of its Fabric adapter. A task
  that names another harness is refused.
- A harness's `settings` holds the worker's own settings of it. A task's effort goes over them.
- A harness's `models` holds the route and the variable for each model provider. A task that
  names another provider is refused.
- Codex reaches its model over plain HTTP under a provider's own name, such as `m3-openai`. Under
  the name `openai`, Codex first asks for a WebSocket, which `cred-proxy` has no route for, and
  then falls back to HTTP.

## Sandbox

The sandbox image is the workload of a worker's OpenShell sandbox. The worker names the image; the
image has no service of its own.

- The image holds Fabric's runtime server, the three harnesses with their Fabric adapters, git and
  curl. Its command is `fabric-agent-ctl serve`, which starts a harness for each run.
- OpenShell starts a sandbox's commands on a `PATH` of its own, without the image's environment.
  So `fabric-agent-ctl` is a script on that `PATH`, which sets what Fabric and the harnesses read.
- The image keeps Fabric and the harnesses under `/opt`. OpenShell's own policy lets no program
  there run, so the worker's settings name `deploy/openshell/sandbox-policy.yaml`.
- The image names no address of `cred-proxy`. The worker's settings hold each route, and Fabric
  hands a harness its model's route as it starts.
- A harness sends the token's placeholder as its own key. Claude Code sends it in `x-api-key`,
  and Codex and OpenCode send a bearer.
- The trust bundle of the private CA comes with a deployment. An image for a deployment starts
  from this one, and adds the bundle.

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
  `/anthropic/`, `/openai/`, `/git/github.com/`, `/github-api/` and `/tools/`.
- **`cred-authz`** is Envoy's authorization service, over HTTP, in Python. It checks the task
  token, and returns the headers that Envoy adds.
- Small changes to headers stay in Envoy, in Lua.

`cred-authz` also mints the task tokens. The worker asks for a token, moves the token's
deadline while it needs the token, and revokes the token at the end.

### A request

1. Envoy's Lua filter drops the client's headers that no route reads: `proxy-authorization` and
   `cookie`.
2. Envoy sends the request's method and path to `cred-authz`, under `/check`, with the three
   headers that may hold the task token: `x-task-token`, `authorization` and `x-api-key`.
3. `cred-authz` finds the task token and its grant, and checks the path against the grant.
4. `cred-authz` answers `200` with the route's credential in one of the three headers, and with
   the names of the two others. Envoy sets the first, removes the others, and sends the request
   to the route's upstream.

A client writes the task token where it writes a credential of its own:

| header | holds |
|---|---|
| `x-task-token` | the task token |
| `Authorization` | `Bearer <token>`, `token <token>`, or Basic with the token as its password |
| `x-api-key` | the task token |

- A stock client sends a credential in its own header alone. OpenShell swaps the placeholder
  for the task token there, and adds no header of its own.
- `cred-authz` reads the three headers in the table's order. The first header present holds the
  token, whatever a later header holds.
- A Basic value holds the token as its password. The user's name is the client's own.
- An upstream gets none of the three headers as the client wrote it. Envoy sets a header from
  the answer of `cred-authz`, or removes it.

| route | paths accepted | header set |
|---|---|---|
| `/anthropic/` | every path | `x-api-key` |
| `/openai/` | every path | `Authorization`, as Bearer |
| `/git/github.com/` | `<owner>/<name>/` and `<owner>/<name>.git/` of a repository of the token | `Authorization`, as Basic |
| `/github-api/` | `repos/<owner>/<name>` of a repository of the token, and the paths under it | `Authorization`, as Bearer |
| `/tools/` | every path | `x-task-token`, with the task token |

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
| `POST /tokens` | mints a token for a `task`, its `repositories` and a `deadline`; returns its `id`, the `token`, its `repositories` and its `expires` |
| `PUT /tokens/{id}` | moves the token's end to a `deadline`; returns its `id` and its `expires`; `404` for a token that is gone or has ended |
| `DELETE /tokens/{id}` | revokes the token of this id; `204`, also for a token already gone |

- The token API takes the worker's bearer token. `cred-authz` reads the SHA-256 of each token,
  with its role, from the file named by `M3_AUTHZ_TOKENS_FILE`.
- The file has the format of the task queue's, so one file serves both. A token without a known
  hash gets `401`, and a token of another role gets `403`.
- `repositories` lists one repository or more. A repository is `owner/name` on github.com,
  without `.git`.
- A `task` is a label for the logs, of 128 letters, digits, `.`, `_` and `-` at most. A worker
  with one sandbox for many tasks mints one token for the sandbox, and names the sandbox there.
- A `deadline` is an RFC 3339 time with its offset. A deadline that has passed gets `422`.
- A token ends at its deadline, or when the worker revokes it. A token lives
  `M3_AUTHZ_TOKEN_MAX_HOURS` at most from its mint or its last `PUT`, whatever its deadline,
  and `expires` holds its true end.
- A sandbox outlives that longest life. Its worker moves the deadline every hour or so, and a
  dead worker's token lapses on its own.
- `cred-authz` keeps the grants in memory, under the SHA-256 of their tokens.
- `cred-authz` mints a GitHub App token per repository of a task token, at the first request
  that needs the repository. An App token within five minutes of its end is replaced.
- A GitHub App token holds three permissions on its one repository: `contents: write`,
  `pull_requests: write` and `metadata: read`. The App holds these at least, and a wider App
  widens no task.

### Settings

| variable of `cred-authz` | default | holds |
|---|---|---|
| `M3_AUTHZ_TOKENS_FILE` | none | the file of the worker's token hashes |
| `M3_AUTHZ_TOKEN_MAX_HOURS` | `6` | the longest life of a task token from its mint or its last `PUT`, in hours |
| `M3_GITHUB_APP_ID` | none | the id, or the client id, of the GitHub App |
| `M3_GITHUB_API_URL` | `https://api.github.com` | the address of GitHub's API |
| `M3_SECRET_SOURCE` | `file` | the adapter of `SecretSource` |
| `M3_SECRETS_DIR` | `/run/secrets` | the folder of the `file` adapter |
| `M3_AUTHZ_PORT` | `8443` | the port |
| `M3_AUTHZ_TLS_CERT`, `M3_AUTHZ_TLS_KEY` | `/etc/m3/tls/tls.crt`, `/etc/m3/tls/tls.key` | the certificate of `cred-authz` |

- `cred-authz` reads three secrets: `anthropic-api-key`, `openai-api-key` and
  `github-app-private-key`. A secret is read at the request that needs it, so a missing secret
  stops its own route alone.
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
  compose/      compose.yaml, and a script each for the local secrets, the local CA and the
                sandbox; openshell/: the gateway's configuration, and the images of
                OpenShell's command line and of its supervisor
  aws/          the EKS manifests, and images/: the AWS images of the task queue, the worker
                and cred-authz
  openshell/    the provider profile of a sandbox's token and the sandbox's policy, for the
                gateway of any deployment
docs/
  architecture/
  deployment/aws/
tests/          the tests of the worker with the task queue and with cred-authz, e2e/: a task
                through the images, proxy/: a task's credentials through cred-proxy and
                cred-authz, browser/: a person in the console, in a browser, and agent/: an
                agent's task from the console to a sandbox and back
pyproject.toml  the uv workspace of the Python packages, with uv.lock
```

## Local Docker Compose

`deploy/compose/compose.yaml` runs every component on one host: the task queue, its PostgreSQL,
the console, the worker with its `fabric-openshell` runner, the OpenShell gateway, `cred-authz`
and `cred-proxy`. The tools server joins as it is built.

Three scripts make what the project needs of the host. Their files stay next to `compose.yaml`,
out of git.

- `make-secrets.sh` makes the admin's and the worker's tokens and the database's password.
- `make-certs.sh` makes a local CA, and the certificates of `cred-proxy` and `cred-authz`.
- `make-sandbox.sh` builds the sandbox image, and writes the worker's settings. The settings name
  the image by its id, so a changed image needs the script again.

The gateway runs with OpenShell's `docker` compute driver, and starts each sandbox as a container
of the host.

- The gateway mounts the Docker socket. The socket gives the gateway root on the host.
- The gateway makes its own keys at its first start, in its volume. It runs without TLS and
  without a sign-in, on the Compose network and the host's loopback alone.
- The driver gives a sandbox no network. The sandbox's supervisor runs on the host's network, and
  makes the sandbox's calls there.
- So the gateway and `cred-proxy` each publish a port on the host's loopback. A sandbox calls
  `cred-proxy` as `host.openshell.internal`, the name that OpenShell gives the gateway's host.
- The certificate of `cred-proxy` carries that name. The provider profile and the worker's
  settings name it too.
- The supervisor ends the sandbox's TLS, and trusts the roots of its own image alone. So
  `make-certs.sh` builds the supervisor's image again, with the local CA among its roots.
- The gateway holds the provider profiles that it was given alone. The service
  `openshell-profile` gives it `deploy/openshell/m3-cred-proxy.yaml`, with OpenShell's own
  command line.
- OpenShell publishes no image of its command line. `deploy/compose/openshell/cli.Dockerfile`
  holds the release's binary, checked by its SHA-256.
- A second start finds the profile in the gateway's volume. The service then updates it, at the
  version that the gateway holds.

`cred-authz` reads its keys from `deploy/compose/secrets/keys/`: `anthropic-api-key`,
`openai-api-key` and `github-app-private-key`. `M3_GITHUB_APP_ID` holds the GitHub App's id.

## Open

- **Results' lifetime.** The task queue keeps a delivered result. A cleanup comes later.
- **Effort on OpenCode.** OpenCode sets its reasoning through a model's variant. Fabric's
  OpenCode adapter exposes no variant yet.
- **A sandbox per workspace.** The tasks of a worker share one sandbox. A setting for a sandbox
  per workspace comes later, for tasks that must not see each other.
- **A review's agent and the pull request's code.** A review's agent may run the pull request's
  executables, with the sandbox's token. That token writes to every repository of the worker's
  list, so a pull request from a fork can still reach them through the agent. A token that reads
  one repository would fence a review.
- **A sandbox left behind.** A worker that dies leaves its sandbox and its provider on the
  gateway. A sweep of the gateway comes later.
- **A sandbox's token in the access log.** The access log of `cred-proxy` names a sandbox, since
  the token is the sandbox's. A request's task is yet to be named there.
- **The gateway's own door in Compose.** The Compose gateway runs without TLS and without a
  sign-in, since it answers the host alone. A deployment gives it both.
- **The task tokens of two replicas.** `cred-authz` keeps the task tokens in memory, so a restart
  forgets the tokens of the tasks in hand. Two replicas need a store they share.
- **git's own credential.** git sends its Basic after a `401` that asks for one, and `cred-proxy`
  answers `403`. The sandbox's git needs `http.proactiveAuth` of git 2.46, or an
  `http.extraHeader` that holds the token as a Bearer.
- **A second fence around `cred-authz`.** A check answers with the credential itself, and the
  network alone keeps others from asking. A client certificate on `cred-authz` would let
  `cred-proxy` and the worker alone ask, whoever else holds a task token.
