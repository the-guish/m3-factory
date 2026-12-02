# Components

m3-factory has six components, each built from a Dockerfile of its own, and runs its tasks on
neorc. A component in Python uses Python 3.12 and `uv`.

| component | folder | language | role |
|---|---|---|---|
| worker | `components/worker/`, `components/worker-neorc/` | Python | runs a task with NeMo Fabric, in an OpenShell sandbox that it keeps; the neorc worker runs it as a neorc task |
| basic worker | `components/worker-basic/` | Python | neorc's worker without an agent: the base image of the extensions' workers ([extensions.md](extensions.md)) |
| sandbox | `components/sandbox/` | a Dockerfile alone | the image of a worker's OpenShell sandbox, with the three harnesses |
| tools | `components/tools/` | Python, FastAPI and MCP | serves operations to the agent, as MCP tools and as an HTTP API |
| reverse proxy | `components/cred-proxy/`, `components/cred-authz/` | Envoy with Lua; Python for `cred-authz` | adds the credentials to the agent's requests |
| console | `components/console/` | Python, FastAPI; HTML, CSS and JavaScript | starts code tasks from its lists of values, and shows the queues, workers, tasks, results and logs to people |

The components share the library `m3-core`, with the models and the ports. Each port has adapters,
in packages of their own ([ports-and-adapters.md](ports-and-adapters.md)).

The library `tracklink` (`components/tracklink/`) gives one async interface over Jira, Shortcut
and Linear. It is no component of its own: no image runs it yet, and an image that needs it copies
it in ([components/tracklink/README.md](../../components/tracklink/README.md), "Delivery").

neorc holds the flows, their runs and the tasks of each run. Its manager and its scheduler run as
neorc's own documentation says; m3-factory adds its flows, in `components/worker-neorc/flows/`,
and its worker. m3-factory holds no queue service of its own.

The Compose project of the tests is in `examples/extensions/`. The AWS deployment is in
`deploy/aws/`, and [docs/deployment/aws/overview.md](../deployment/aws/overview.md) describes it.

```
person ──► console ──start a run──► neorc's manager ◄── neorc's scheduler
                                          ▲
                receive / claim / heartbeat / finish
                                          │
                                   neorc worker ──► openshell-gateway
                                          │              │
                                          │ Fabric       ▼
                                          └──────► sandbox-<worker>
                                                    │ the harness
                             tools ◄──cred-proxy ◄──┘
                               └────►cred-proxy ──► Anthropic, OpenAI, GitHub
```

## neorc

- The flow `m3_code_task` has one task: a code task, on the queue `m3-code`
  (`components/worker-neorc/flows/m3_code_task.yaml`). `queues.toml` beside it declares the queue
  as a worker queue.
- The flow's inputs are the code task's, flat: `repository`, `base_branch`, `prompt`, `harness`,
  `reasoning_effort` (empty for the harness's default), `model_provider`, `model` and `deadline`,
  a datetime.
- m3-factory reaches neorc's manager over HTTP alone, as three callers of neorc. Each caller
  sends a secret of its own. [components/worker-neorc/README.md](../../components/worker-neorc/README.md)
  lists what a neorc deployment holds for m3-factory ("What m3-factory needs of a neorc
  deployment").
- The console starts a run as the caller `m3-console`, with `neorc/runs:start`, and names the
  person signed in. neorc records that person as the run's starter. The console reads the queues,
  their tasks and the runs with `neorc/queues:read` and `neorc/runs:read`. A person finds their
  runs in the console's My Runs, and follows a run in neorc's UI.
- `neorc flows upload components/worker-neorc/flows`, as the caller `m3-ci`, declares the queue
  and uploads the flow. A new version cancels the flow's active runs, as neorc does for any flow.
- The neorc worker calls as `m3-worker`, with `neorc/queues/m3-code:work`.

## Worker

The worker runs each task with NeMo Fabric, in an OpenShell sandbox that the worker keeps. Its
`Runner` is a library, and two loops call it.

- **The neorc worker** (`components/worker-neorc/`) runs neorc's own loop on the queue
  `m3-code`. Its handler `m3_tasks:code_task` builds a code task from the flow's inputs and hands
  it to the `Runner`. neorc keeps the leases, the heartbeats and the startup checks. This is the
  worker that m3-factory deploys.
- **The worker alone** (`m3-worker`) runs the worker's own loop on a queue of your own, through
  the adapters of the ports `TaskApi` and `TaskSource`. m3-factory ships no adapter of them.

### The neorc worker

- `m3-worker-neorc` runs `neorc worker start` with the code location `neorc-code/` and the queue
  `m3-code`. It reads the secret of its neorc caller from `M3_NEORC_TOKEN_FILE`.
- neorc's worker checks at start that the handler of each task on its queue imports, and takes
  the task's inputs. A handler that does not fit stops the start.
- A run's error fails the neorc task, with the error as the task's error. A result becomes the
  task's result, and the run's output.
- The run's id names the task's branch, `m3/task-<run id>`. A task that neorc runs twice pushes
  over the branch of its first run.
- A step of a flow may follow an earlier step: `follows: tasks.<step>` hands the handler that
  step's result. The task continues the branch that the earlier task pushed to its repository,
  and resumes its session on the same harness ("The tasks", "A follow-up").
- A refused secret stops neorc's worker, and ends the task in hand: neorc's rule.

### The worker alone

The worker's own loop has four steps.

1. The worker takes a lease from its `TaskSource`, 30 seconds of waiting at a time.
2. The worker runs the task, and sends a heartbeat through the `TaskApi` every third of the lease.
3. The worker reports the outcome through the `TaskApi`, under its lease.
4. The worker polls again, while it holds fewer than `M3_FACTORY_WORKER_MAX_CONCURRENCY` tasks.

- `M3_TASK_API` and `M3_TASK_SOURCE` name the adapters. Neither has a default, so the worker stops
  at start until a package installs them and the variables name them.
- The worker runs up to `M3_FACTORY_WORKER_MAX_CONCURRENCY` tasks in parallel. The variable
  defaults to 1.
- An `AccessError` stops the worker. A refused heartbeat also ends the tasks in hand.
- A `TaskStateError` or a `TaskNotFoundError` on a heartbeat means a lost lease. The worker ends
  that task's run, reports nothing for it, and frees its place.
- Another error is logged. A failed poll is tried again after one second.
- A stop finishes the tasks in hand, and cuts an idle poll short.
- An error message is cut to 64 KiB before the worker reports it.

### A run

The `Runner` runs a task. `M3_RUNNER` names the runner.

| runner | does |
|---|---|
| `fabric-openshell` | runs an agent's task with NeMo Fabric, in the worker's OpenShell sandbox; the default |
| `receipt` | prints `task received` with the task's id, and reports the result `received` |

- The `Runner` is a library, apart from the loops. The neorc worker's handler calls it
  ([ports-and-adapters.md](ports-and-adapters.md), "The neorc worker").
- The `receipt` runner stands in for a run where no OpenShell gateway is. The Compose project
  names it.
- The worker alone closes its runner as it stops. The `fabric-openshell` runner then ends its
  sandbox. The neorc worker does not yet ("Open").

The `fabric-openshell` runner takes seven steps for a task.

1. The worker reads the task's inputs. A wrong field ends the task with an error that names the
   field.
2. The worker asks Fabric's descriptor of the adapter whether the harness takes the task. A
   refused task takes no workspace.
3. The worker reserves a free workspace, and checks the task's repositories out there.
4. The worker runs `prepare_env_exec`, then `run_tests_exec`, of a code task, in the workspace's
   folder. A failure of either ends the task, and the agent does not start.
5. The worker starts the harness in the workspace's folder, and hands it the task. Fabric's
   calls are `attach_environment`, then `start_runtime_in`, with the session that the task
   resumes, then one invocation.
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
  agent's response.
- The result holds `response`, `usage`, `pull_requests`, `uncommitted` and `failed`.
  `pull_requests` lists each draft's repository, branch and link, and `uncommitted` names the
  repositories where the agent left changes without a commit.
- A draft that fails leaves the other drafts open. `failed` then lists the repository, its
  branch and the failure, and a task with no draft open ends with the failure as its error.
- A task that runs twice pushes over its branch. It keeps the pull request of its first run.

A code task may continue a branch on GitHub, such as an earlier task's, in place of a branch of
its own.

```json
{ "name": "owner/name", "base_branch": "main", "branch": "m3/task-6f1c0d4e" }
```

- A repository's `branch` names the branch to continue. The task's own branch, `m3/task-<id>`,
  starts from that branch's head as GitHub has it, and tracks it. The agent reads both names.
- The worker pushes the agent's commits onto `branch`, without force, and keeps its open pull
  request: GitHub opens no second one for a branch. The result's `pull_requests` names `branch`.
- The task counts the agent's commits since `branch`'s head. A task that adds none pushes
  nothing, and lists no pull request.
- A branch that moved on GitHub while the agent worked keeps what it holds: the push fails, and
  `failed` names the repository. A `branch` that GitHub lacks fails the task before its agent.
- `branch` is not `base_branch`. The leaving deletes the task's own branch from the clone alone,
  and the continued branch is never in a clone.
- A continued task that runs twice continues from what its first run pushed.

A review task ends with the review.

- `pull_request` holds the link of a pull request on github.com. The worker checks the request's
  head out in the workspace.
- The agent reads the request's title and its base branch. The task's result holds the agent's
  response and the usage.
- The worker runs neither executable of a review. Both are the pull request's own code, so the
  agent reads their paths, and runs them when the review needs them.

A review task may ask a question, and take its answer in a schema alone.

```json
{
  "kind": "review",
  "pull_request": "https://github.com/owner/name/pull/12",
  "prompt": "Decide whether this pull request touches security. ...",
  "answer_schema": { "type": "object", "properties": { "touches_security": { "type": "boolean" } },
                     "required": ["touches_security"], "additionalProperties": false },
  "harness": { "adapter_id": "nvidia.fabric.claude" },
  "model": { "provider": "anthropic", "model": "claude-haiku-5-5" }
}
```

- `prompt` holds the question, in place of a full review: the agent reads the pull request, and
  answers it.
- `answer_schema` holds a JSON Schema of draft 2020-12. A task whose schema is no JSON Schema is
  refused before it takes a workspace.
- With a schema, the agent changes no file and runs nothing of the pull request's: no tests, no
  scripts. The worker names neither executable to it.
- The worker gives the agent the schema, and refuses an answer that does not fit it, naming
  where, up to five places. It asks once more in the same session, and a second answer off the
  schema fails the task. The result's `response` is the answer that fits.

#### A harness's session

A harness whose Fabric adapter declares `session_resume`, and takes `runtime.keep_state`, keeps
its state. Claude Code's adapter does, from the fork that the sandbox's image installs ("Sandbox").
Its result then holds the session, and a later task resumes it.

```json
{
  "session": {
    "agent": "m3-task-6f1c0d4e-0a1b2c3d",
    "ref": {
      "schema_version": "fabric.session_ref/v1alpha1",
      "adapter_id": "nvidia.fabric.claude",
      "session_id": "..."
    }
  }
}
```

- The worker sets `runtime.keep_state` for each task on such a harness, from its first: a session
  is resumed from state that its first run kept. Each run gets an agent of its own,
  `m3-task-<id>-<8 hex>`, since one runtime at a time holds an agent's state, and the tasks of a
  neorc run share its id.
- The result's `session` holds the agent and Fabric's `SessionRef`. A task's `session` input
  takes it as it is, on a code task or a review task. Its run keeps the agent, so a conversation
  keeps one folder of state.
- The harness must be the session's, and its adapter must keep its state. Another task is
  refused before it takes a workspace.
- The state lives in the worker's sandbox, under `/sandbox/artifacts/.fabric/state/`. It is lost
  when the sandbox is made again or the worker restarts, and another worker has none of it. A
  follow-up must reach the worker that ran the session, while it keeps its sandbox.
- Fabric's errors of a session end the task with what they mean: `session_not_found` for a
  session that the sandbox lacks, `state_in_use` while another task resumes it,
  `session_adapter_mismatch`, `session_incompatible`, `session_storage_required` and
  `session_resume_unsupported`.
- A session whose last turn was cut off ends a resume with `session_recovery_required`. The
  worker acknowledges no recovery for a task: a later task leaves the session out, and starts
  anew.
- The state of every task stays in the sandbox while it lives. Nothing sweeps it yet ("Open").

#### A follow-up

A step of a flow hands an earlier step's result to the handler, as `follows: tasks.<step>`.
neorc hands a result whole, and its flows' inputs are strings, numbers, booleans and datetimes,
so a handler reads the result itself.

- `m3_tasks:code_task` continues the branch of the earlier task's draft in the repository, and
  resumes its session when the harness is the session's. Another harness starts a session anew.
- `m3_tasks:review_task` resumes the session alone.
- A result without a draft or a session leaves the task its own branch, or its own session. A
  value that is no task's result fails the task.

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
- A task that continues a branch checks it out from GitHub, and gets a branch of its own on top
  of it. Two tasks may continue one branch at once, in two workspaces: the second push fails.

### Settings

The worker reads its settings from variables:

| variable | holds |
|---|---|
| `NEORC_MANAGER_ADDRESS` | the neorc worker's: the address of neorc's manager |
| `M3_NEORC_TOKEN_FILE` | the neorc worker's: the file with the secret of its neorc caller |
| `M3_NEORC_CODE_LOCATION`, `M3_NEORC_QUEUE` | the neorc worker's: its handlers, `/app/neorc-code` by default, and its queue, `m3-code` by default |
| `M3_TASK_API`, `M3_TASK_SOURCE` | the worker alone's: the adapters of its queue, with no default |
| `M3_FACTORY_WORKER_MAX_CONCURRENCY` | both workers': the most tasks in parallel, and the most workspaces; 1 by default |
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
- Claude Code's adapter comes from a fork of Fabric's release, at one commit, whose adapter
  resumes sessions ("A harness's session"). The worker's catalog of descriptors is the same
  commit's, from the root `pyproject.toml`: the two change together.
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
- Each line of the file holds a role and the SHA-256 of a token, in hex. A token without a known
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

The console is the interface for people. It starts code tasks, and shows the queues, the workers,
the tasks, and each task's result and logs.

- The console is a FastAPI service that serves the UI under `/ui/`, as neorc's manager does.
- "+ Code Task" offers the console's lists of values: the repositories with their branches, the
  agents with their efforts and models, and the time limits. A TOML file holds them,
  `M3_FACTORY_CONSOLE_CATALOG_FILE`.
- The person picks a repository, its starting branch, an agent, a model and an effort, writes the
  task's description, and picks a time limit.
- The console's backend checks each value against its lists, and starts a run of the neorc flow
  `m3_code_task` with `POST /neorc/flows/m3_code_task/runs`. The run's deadline is the time limit
  from now.
- The console answers with the run's id, its branch and the link to the run in neorc's UI.
- `M3_FACTORY_CONSOLE_NEORC_URL` holds the manager's address, and
  `M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE` names the file with the secret of the console's neorc
  caller. `M3_FACTORY_CONSOLE_ACCESS_FILE` signs people in with oneberth-access.
- My Runs lists the runs that neorc records as started by the person signed in. My Queue lists
  the pending tasks of the queues that `M3_FACTORY_CONSOLE_MY_QUEUES` names: tasks for a person
  to complete in neorc's UI. Queues and Tasks read neorc's queues and tasks. Workers stays empty. [components/console/README.md](../../components/console/README.md)
  lists them.

## Folders

```
components/
  core/         pyproject.toml, src/: m3-core, the models and the ports
  worker/       Dockerfile, pyproject.toml, src/: the runners, and the worker alone's loop
  worker-neorc/ Dockerfile, pyproject.toml, src/, neorc-code/: the handlers, flows/: the flow
  adapters/
    redis/      pyproject.toml, src/: m3-redis, the worker alone on Redis, to come
    sqs/        pyproject.toml, src/: m3-sqs, the worker alone on SQS, to come
    aws-secrets/ pyproject.toml, src/: m3-aws-secrets
  sandbox/      Dockerfile
  tools/        Dockerfile, pyproject.toml, src/
  cred-proxy/   Dockerfile, envoy.yaml, lua/
  cred-authz/   Dockerfile, pyproject.toml, src/
  console/      Dockerfile, pyproject.toml, src/: the console, with its UI in src/m3_console/static/
deploy/
  aws/          the EKS manifests, and images/: the AWS images of the worker and cred-authz
  openshell/    the provider profile of a sandbox's token, for the gateway of any deployment
examples/
  docker/       the Compose project: compose.yaml, its test secrets in test.env, the console's
                catalog, neorc/: neorc's image and its configuration, keycloak/: the realm of
                the tests, openshell/: the gateway's configuration and its provider profiles
docs/
  architecture/
  deployment/aws/
tests/          the tests of the console with neorc and of the worker with cred-authz, e2e/: a
                code task through the images, proxy/: a task's credentials through cred-proxy
                and cred-authz, and browser/: a person in the console, in a browser
pyproject.toml  the uv workspace of the Python packages, with uv.lock
```

## The Compose project of the tests

`examples/extensions/compose.yaml` runs neorc and m3-factory on one host, for `tests/e2e/run.sh`,
`tests/browser/run.sh` and `tests/extensions/run.sh`. m3-factory runs in the cloud. The project
is no local environment. `examples/extensions/build.sh` builds its images, and
[extensions.md](extensions.md) describes its packs.

| service | runs |
|---|---|
| `neorc-manager` | neorc's manager, on a SQLite file in a volume of its own, at `http://127.0.0.1:8420` |
| `keycloak` | the identity provider of the tests, with the realm `m3`, at `http://localhost:8080` |
| `neorc-scheduler` | neorc's scheduler |
| `flows-upload` | once, as `m3-ci`: declares the queues and uploads m3-factory's flows and the packs' |
| `worker` | the code worker, with the `receipt` runner and the packs' runners |
| `ext-<queue>` | each worker of the packs |
| `console` | the console, with sign-in, the packs' screens and `catalog.toml`, at `http://127.0.0.1:8081` |
| `shell` | oneberth's shell, over the console and neorc's UI, at `http://127.0.0.1:8000` |

- neorc's processes and m3-factory's share the manager's address and a secret each. The manager
  alone mounts its database.
- `examples/extensions/neorc/` holds the manager's `oneberth.toml` and `roles.toml`. The callers
  are neorc's scheduler, `m3-ci`, `m3-worker`, `m3-console`, and one per worker of the packs.
- `examples/extensions/test.env` holds the secrets, for the tests on one host alone. Compose hands
  the workers and the console each its own secret as a file, under `/run/secrets/`.
- The identity provider of `oneberth.toml` is the Keycloak of the tests. Its realm, in
  `examples/extensions/keycloak/realm.json`, holds one person, `ada`, of the group `m3-users`.
- The role `user` holds the group `m3-users`. `tests/browser/run.sh` signs in to neorc's UI as
  `ada`. The tests call the console as its caller `m3-tests`, and `tests/e2e/run.sh` runs
  without Keycloak.
- The manager and the browser reach Keycloak at one address. Keycloak shares the manager's
  network, and the manager publishes the port 8080.
- A sign-in needs the two fixed addresses of `oneberth.toml`. The manager takes the host's port
  8420, and Keycloak the port 8080.
- A deployment of neorc brings its own identity provider. Keycloak is part of the tests alone.
- The worker has the `receipt` runner. `examples/extensions/agent.yaml` adds the OpenShell
  gateway, and the real agent.

## Open

- **The sandbox's network in Compose.** OpenShell's `docker` driver runs the workload with no
  network, through the supervisor. The way the supervisor reaches the Compose network needs a
  first run.
- **Results' lifetime.** neorc keeps every run. A cleanup is neorc's.
- **The neorc worker's runner.** neorc's worker stops its process without calling the
  handlers' code, so the `fabric-openshell` runner leaves its sandbox and its provider on the
  gateway. A hook for neorc's stop would call `close_runner`.
- **Workers in the console.** neorc has no list of workers. The Workers screen needs the worker's
  id on each claim and heartbeat, or a registry, in neorc.
- **Effort on OpenCode.** OpenCode sets its reasoning through a model's variant. Fabric's
  OpenCode adapter exposes no variant yet.
- **A first task on a gateway.** No task has run on an OpenShell gateway yet. A first run
  settles what the tests stand in for: several runs attached to one sandbox, each in its own
  folder; OpenShell's SDK for the worker's commands; and the profile `m3-cred-proxy`.
- **The images.** No machine has built the images of the worker and the sandbox since they
  hold Fabric. A first build settles them.
- **The state of sessions.** A harness that keeps its state leaves a folder per conversation in
  the sandbox's artifacts, until the sandbox ends. A sweep of old state comes later.
- **A follow-up on another run.** `follows` takes an earlier step of the same run. A later run
  of `m3_code_task`, as "+ Code Task" would start to continue a task, needs flow inputs for the
  branch and the session, flat ones, and a way to reach the worker that holds the session.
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
- **The gateway in Compose.** The Compose project has no OpenShell gateway, so its worker has
  the `receipt` runner. The gateway joins with `cred-proxy` and `cred-authz`.
- **The task tokens of two replicas.** `cred-authz` keeps the task tokens in memory, so a restart
  forgets the tokens of the tasks in hand. Two replicas need a store they share.
- **git's own credential.** git sends its Basic after a `401` that asks for one, and `cred-proxy`
  answers `403`. The sandbox's git needs `http.proactiveAuth` of git 2.46, or an
  `http.extraHeader` that holds the token as a Bearer.
- **A second fence around `cred-authz`.** A check answers with the credential itself, and the
  network alone keeps others from asking. A client certificate on `cred-authz` would let
  `cred-proxy` and the worker alone ask, whoever else holds a task token.
