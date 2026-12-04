# Ports and adapters

The worker and `cred-authz` reach queues, runs and secrets through ports. A port is an abstract
base class of `m3-core`, and an adapter implements it.

- The base images hold the adapters that name no cloud. A cloud's adapters live in packages of
  their own.
- An image for a cloud starts from a base image, and adds that cloud's packages.

## neorc and the worker alone

neorc runs m3-factory's tasks. Its manager holds the flows, their runs and the tasks of each run,
and the neorc worker runs each task with m3-factory's `Runner` ("The neorc worker", below).
m3-factory holds no queue service of its own.

The worker's own loop stays, with its ports. It runs the worker alone on another queue, once
someone writes that queue's adapters ("The worker alone", below).

## The ports

### In the worker

| port | methods | base adapter |
|---|---|---|
| `Runner` | `run(task, deadline) -> Outcome`, `close()` | `fabric-openshell`: NeMo Fabric, in the worker's OpenShell sandbox; `receipt`: a stand-in |
| `TaskApi` | `claim(task_id) -> Lease \| None`, `heartbeat(lease)`, `report(lease, outcome)`, `close()` | none |
| `TaskSource` | `next(wait) -> Lease \| None` | none |

- The `Runner` is a library, apart from the loop. The neorc worker's handler calls it, and so does
  the worker's own loop.
- `TaskApi` and `TaskSource` serve the worker's own loop alone. m3-factory ships no adapter of
  them: neorc's worker keeps its leases with neorc's own client.

### In `cred-authz`

| port | methods | base adapter |
|---|---|---|
| `SecretSource` | `get(name) -> str` | `file`: one file per secret, in a folder |

## The neorc worker

The neorc worker runs neorc's own loop, with the `Runner` as a handler. neorc then keeps the
leases, the heartbeats, the startup checks and the refused secrets.

```
console ──POST /neorc/flows/m3_code_task/runs──► neorc's manager ◄── neorc's scheduler
                                                       ▲
                       receive, claim, heartbeat, finish
                                                       │
                          neorc worker (m3-worker-neorc, queue m3-code)
                            handler m3_tasks:code_task ──► Runner.run(task, deadline)
```

The image `m3-worker-neorc` holds a code location with one module:

```python
# neorc-code/m3_tasks.py
from m3_worker_neorc import run_code_task


async def code_task(run_id, repository, base_branch, branch, prompt, harness,
                    reasoning_effort, model_provider, model, deadline, runner="",
                    task_id="", attempt=1):
    return await run_code_task(run_id=run_id, repository=repository, ...)
```

- The flow `m3_code_task` (`components/worker-neorc/flows/m3_code_task.yaml`) has one task, on
  the queue `m3-code`, with the handler `m3_tasks:code_task`.
- neorc accepts a handler defined in its code location alone. `code_task` is defined there, and
  calls `m3_worker_neorc` inside its body.
- `run_code_task` builds the inputs of a code task from the flow's flat inputs, and hands the task
  to the `Runner`. An error of the run raises, and fails the neorc task with the error.
- neorc's id of the task names the task, from `neorc.task_id`. The task also holds its run's id
  and its attempt, from `neorc.flow_run_id` and `neorc.attempts`.
- The flow's input `branch` names the task's branch, under `m3/`. A task that neorc runs twice,
  after a lost lease, pushes over the branch of its first run.
- `M3_RUNNER` names the runner, as for the worker's own loop. The process makes one runner at its
  first task, and keeps it: the runner keeps the worker's sandbox between two tasks.
- A handler may name a runner of its own instead ("A runner of your own", below). The process then
  keeps one runner per name.
- neorc's worker runs up to `M3_FACTORY_WORKER_MAX_CONCURRENCY` tasks at once, 1 by default.

`components/worker-neorc/README.md` holds the worker's settings.

## A runner of your own

A deployment changes what a task does with a runner of its own: a `Runner` subclass, or a plain
`async` function of a task and its deadline. It is Python in the worker's image, and the
deployment's own code: it runs in the worker's process, with the worker's settings and
credentials.

```python
# shout.py, on the image's import path
from datetime import datetime

from m3_core import Outcome, Task


async def shout(task: Task, deadline: datetime) -> Outcome:
    return Outcome(result=str(task.inputs["text"]).upper())
```

- A function is enough for a runner that keeps nothing between two tasks. A runner that keeps
  something, such as a sandbox or a client, is a `Runner` subclass, and ends it in `close()`.
  `m3_core.runner(function)` makes the class of a function.
- `run` returns an `Outcome`: a result, or an error. An error fails the task with it.
- An `Outcome` may hold `usage` beside either one: what the task's agent used, its tokens and
  its cost. The `fabric-openshell` runner fills it ([components.md](components.md), "The usage").
- A `Task` holds its `id`, and the `run_id` and the `attempt` of a neorc task. A runner that
  hands its task on to another runner hands on all three, so the usage names the task.
- `run` ends by `deadline`. Nothing stops a runner that does not.

### Naming it

The worker's image chooses its runners, and a task picks one of them by name.

| the image offers | by the name |
|---|---|
| each runner a package installed under `m3.runners`: `fabric-openshell`, `receipt` | its entry point's name |
| each runner that `M3_RUNNERS` lists, `name=module:attribute`, split by commas | that name |
| each runner of a pack, in the folder `M3_RUNNER_PACKS` names: `<pack>/runners/runners.toml` | that name |

- `M3_RUNNER` is the default: a name the image offers, or an import path, `module:attribute`. It
  runs the worker's own loop, and the neorc tasks that name no runner.
- A neorc task names its runner with `run_task(..., runner=name)`. The code task's handler takes
  it from the flow's input `runner`: `""` is the default.
- **A task names a runner the image offers, never an import path**: a run's inputs come from
  whoever starts it. Another name raises `RunnerRefusedError`, which fails the task and names the
  runners the worker offers.
- A module of runners sits on the import path, with `PYTHONPATH` naming its folder. A package of
  runners is installed with `uv pip install`, and registers under `m3.runners`.
- `run_task` returns the runner's result, which is the neorc task's result. The runner's error
  raises `RunFailedError`, or the error that `failed` names, and fails the neorc task.
- The runner's usage is the neorc task's metadata, on a result and on an error alike.
  `RunFailedError` is neorc's `TaskFailedError` too, so neorc keeps the usage of a failed task.
- `run_outcome` runs the task as `run_task` does, and returns the runner's whole `Outcome`, its
  usage included.
- A runner that does not load fails the task, and the next task that names it tries again.
- A pack's runner offers a name of its own: a name another runner offers, or a module another
  pack holds, stops the worker's runners from loading. `M3_RUNNERS` may replace an installed one.
- `examples/extensions/` holds the whole of it: sec-triage's runners, which ask an
  agent for answers in a JSON Schema, and an image that offers them ([extensions.md](extensions.md),
  "The code worker").

### What a runner of your own leaves out

A runner of its own replaces the whole run. The `fabric-openshell` runner's steps are not parts
it can call: the workspace, the clones, the two executables, the agent and the drafts stay inside
that runner. A runner that wants an agent's task as it is runs it on a task of the `m3_code_task`
flow, as a sub-flow, or holds a `FabricOpenShellRunner` of its own, with a sandbox of its own,
and calls its `run`.

## The worker alone

The worker's own loop takes a lease from a `TaskSource`, runs the task under heartbeats sent
through the `TaskApi`, and reports its outcome there (components.md, "The worker alone").

A queue's package registers its adapters under the entry-point groups of the two ports:

```toml
[project.entry-points."m3.task_apis"]
my-queue = "my_queue:MyTaskApi.from_env"

[project.entry-points."m3.task_sources"]
my-queue = "my_queue:MyTaskSource"
```

- The source's factory takes the worker's `TaskApi`. A source that learns of a task elsewhere,
  such as a message queue, claims it through the API.
- A queue whose API finds a task and leases it in one call serves both ports with one object.
- `heartbeat` and `report` raise `TaskNotFoundError` or `TaskStateError` when the lease is lost,
  and every method raises `AccessError` when the queue refuses the token. The loop ends a task on
  a lost lease, and stops on a refused token.

### A task through SQS

An SQS package would hold both sides of a delivery: the source of the worker, and what tells the
queue's API that a task waits. The message's format then lives in one place.

1. The queue's API stores a task, then sends its id to SQS.
2. The worker's `SqsTaskSource` receives the message, waiting up to 20 seconds.
3. The source claims the task through the `TaskApi`. A lease comes back, or `None` when another
   worker holds the task or the task has ended.
4. The source deletes the message after the claim, whatever its answer.
5. The worker runs the task and reports its result to the API, as with any source.

A Redis adapter follows the same steps, with a Redis list or stream in place of the SQS queue.

## Packages

| package | holds | folder |
|---|---|---|
| `m3-core` | the models (`Task`, `Lease`, `Outcome`), the ports, the adapter loader, `runner` | `components/core/` |
| `m3-worker` | the runners `fabric-openshell` and `receipt`, and the worker's own loop | `components/worker/` |
| `m3-worker-basic` | the command `m3-worker-basic`: neorc's worker, with no agent | `components/worker-basic/` |
| `m3-worker-neorc` | the code task of neorc's flow, on the runner it names, and the command `m3-worker-neorc` | `components/worker-neorc/` |
| `m3-console` | the console, with "+ Code Task" | `components/console/` |
| `m3-cred-authz` | `cred-authz`, with `file` | `components/cred-authz/` |
| `m3-aws-secrets` | `SecretSource` on AWS Secrets Manager, to come | `components/adapters/aws-secrets/` |
| `m3-sqs`, `m3-redis` | a `TaskSource` and a `TaskApi` of the worker alone, to come | `components/adapters/sqs/`, `components/adapters/redis/` |

`neorc` and `neorc-core` come from a commit of neorc's repository, which the root
`pyproject.toml` pins: neither is on PyPI.

## Choosing an adapter

Each adapter registers under an entry-point group of its port:

| port | entry-point group | variable |
|---|---|---|
| `Runner` | `m3.runners` | `M3_RUNNER`, `fabric-openshell` by default |
| `TaskApi` | `m3.task_apis` | `M3_TASK_API`, no default |
| `TaskSource` | `m3.task_sources` | `M3_TASK_SOURCE`, no default |
| `SecretSource` | `m3.secret_sources` | `M3_SECRET_SOURCE`, `file` by default |

- An adapter reads its own settings from variables, such as `M3_SQS_QUEUE_URL`.
- A name without an installed adapter stops the process at start. The error lists the installed
  adapters. A port without a default stops it the same way when its variable is empty.
- A name with a `:` is an import path, `module:attribute`, of an adapter that no package
  installed. A module that does not import, or has no such attribute, stops the process the same
  way. For the `Runner`, the attribute may be a plain `async` function ("A runner of your own").
- An adapter for a cloud takes its identity from the cloud SDK's default chain, such as EKS Pod
  Identity. `m3-core` holds no code for identities.

## Images

| image | from | adds |
|---|---|---|
| `m3-worker` | a Python base image | `m3-core`, `m3-worker`, NeMo Fabric's SDK with its OpenShell provider, OpenShell's SDK |
| `m3-worker-neorc` | `m3-worker` | `m3-worker-neorc`, `neorc` with its HTTP client, and the code location of the handlers |
| `m3-worker-basic` | a Python base image | `m3-worker-basic`, `neorc` with its HTTP client, and an empty code location, for the extensions' workers |
| `m3-sandbox` | a Python base image | Fabric's runtime server, the three harnesses with their Fabric adapters, git and curl |
| `m3-console` | a Python base image | `m3-core`, `m3-console` |
| `m3-cred-authz` | a Python base image | `m3-core`, `m3-cred-authz` |
| `m3-cred-proxy` | Envoy's image | `envoy.yaml` and its Lua filter |
| `m3-neorc` | Node.js, then Debian | neorc's manager with its UI, its scheduler and its CLI, for the Compose project of the tests |
| `m3-worker-aws`, `m3-cred-authz-aws` | the base image of each | `m3-aws-secrets` |

The Dockerfiles of the base images are in `components/`. The Dockerfiles of a cloud's images are
in `deploy/<cloud>/images/`. `m3-neorc` is in `examples/extensions/neorc/`, since a deployment runs
neorc as neorc's own documentation says.

## Adapters per cloud

| port | base | AWS | GCP | Azure |
|---|---|---|---|---|
| neorc's database | PostgreSQL, or SQLite on one host | PostgreSQL on RDS | PostgreSQL on Cloud SQL | PostgreSQL on Azure Database |
| `SecretSource` | files; Vault | Secrets Manager | Secret Manager | Key Vault |
| the model's route in `cred-proxy` | the Anthropic API | Bedrock, with Envoy's AWS request signing | Vertex AI | Microsoft Foundry |
| OpenShell's compute driver | `docker`, `kubernetes`, `vm` | EKS | GKE | AKS |

- PostgreSQL is configuration: the database's URL. A cloud needs no code for it.
- OpenShell's compute driver is configuration. A cloud needs no code for it.
- A route of `cred-proxy` is Envoy configuration. Bedrock's signing is a filter of Envoy.

## Open

- **Adapters of the worker alone.** No queue's adapters exist yet. SQS and Redis come when a
  deployment runs the worker without neorc.
- **GCP and Azure.** Their adapters come when a deployment needs them.
- **The runner's end.** neorc's worker stops its process without calling the handlers' code, so
  the `fabric-openshell` runner leaves its sandbox and its provider on the gateway. `close_runner`
  ends them, once neorc's worker has a hook for its stop.
