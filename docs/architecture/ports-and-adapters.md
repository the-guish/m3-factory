# Ports and adapters

The task queue and the worker reach queues, runs and secrets through ports. A port is an
abstract base class of `m3-core`, and an adapter implements it.

- The base images hold the adapters that name no cloud. A cloud's adapters live in packages of
  their own.
- An image for a cloud starts from a base image, and adds that cloud's packages.

## The lock and the doorbell

The task queue's API is the lock. The API holds each task's state, lease and result. A lease has
an id, and the API takes a heartbeat or a result from the lease's holder alone.

A delivery is a doorbell. A delivery tells workers that a task may be free, and every worker then
claims the task through the API. A duplicate or a lost message changes no task.

## The ports

### In the worker

| port | methods | base adapter |
|---|---|---|
| `TaskSource` | `next(wait) -> Lease \| None` | `http`: long-polls `POST /tasks/claim`, which finds a task and leases it in one call |
| `TaskApi` | `claim(task_id) -> Lease \| None`, `heartbeat(lease)`, `report(lease, outcome)` | `m3`: the task queue's HTTP API |
| `Runner` | `run(task, deadline) -> Outcome`, `close()` | `fabric-openshell`: NeMo Fabric, in the worker's OpenShell sandbox |

The worker's loop is the same for every source: `next`, then the heartbeats, then `Runner.run`,
then `report`.

- The worker closes its `Runner` as it stops. The `fabric-openshell` runner then ends its sandbox.

### In the task queue

| port | methods | base adapter |
|---|---|---|
| `Delivery` | `announce(task_id)` | `inprocess`: wakes the long polls of `POST /tasks/claim` |

The task queue keeps its tasks, their leases and their results in PostgreSQL, with no port.
Replicas of the task queue share the database.

- The `inprocess` delivery wakes the long polls of its own replica. A long poll of another
  replica finds the task within a second, as it looks at the database again.

### In `cred-authz`

| port | methods | base adapter |
|---|---|---|
| `SecretSource` | `get(name) -> str` | `file`: one file per secret, in a folder |

## A task through SQS

1. The task queue stores a published task, then announces its id with `SqsDelivery`.
2. The worker's `SqsTaskSource` receives the message, waiting up to 20 seconds.
3. The source calls `POST /tasks/{id}/claim`. A `200` returns the lease. A `409` or a `404`
   means that another worker holds the task, or that the task has ended.
4. The source deletes the message after the claim, whatever its answer.
5. The worker runs the task and reports its result to the API, as with any source.

Two cases make the task queue announce a task again:

- **A lapsed lease.** The task returns to `queued`, and the delivery announces it.
- **A lost message.** A sweeper announces again each task left `queued` past a set age.

A Redis adapter follows the same steps, with a Redis list or stream in place of the SQS queue.

## Packages

One package holds both sides of a delivery: the worker's source and the task queue's delivery.
The message's format then lives in one place.

| package | holds | folder |
|---|---|---|
| `m3-core` | the models (`Task`, `Lease`, `Outcome`), the ports, the adapter loader | `components/core/` |
| `m3-task-queue` | the task queue, with `inprocess` and its PostgreSQL store | `components/task-queue/` |
| `m3-worker` | the worker, with `http`, `m3` and the runners `fabric-openshell` and `receipt` | `components/worker/` |
| `m3-cred-authz` | `cred-authz`, with `file` | `components/cred-authz/` |
| `m3-redis` | `RedisDelivery`, `RedisTaskSource` | `components/adapters/redis/` |
| `m3-sqs` | `SqsDelivery`, `SqsTaskSource` | `components/adapters/sqs/` |
| `m3-aws-secrets` | `SecretSource` on AWS Secrets Manager | `components/adapters/aws-secrets/` |

Redis names no cloud. `m3-redis` stays a package of its own, so the base images hold the least
code.

## Choosing an adapter

Each adapter registers under an entry-point group of its port:

| port | entry-point group | variable |
|---|---|---|
| `TaskSource` | `m3.task_sources` | `M3_TASK_SOURCE`, `http` by default |
| `Delivery` | `m3.deliveries` | `M3_DELIVERY`, `inprocess` by default |
| `SecretSource` | `m3.secret_sources` | `M3_SECRET_SOURCE`, `file` by default |
| `Runner` | `m3.runners` | `M3_RUNNER`, `fabric-openshell` by default |

- An adapter reads its own settings from variables, such as `M3_SQS_QUEUE_URL`.
- A name without an installed adapter stops the process at start. The error lists the installed
  adapters.
- An adapter for a cloud takes its identity from the cloud SDK's default chain, such as EKS Pod
  Identity. `m3-core` holds no code for identities.

## Images

| image | from | adds |
|---|---|---|
| `m3-task-queue` | a Python base image | `m3-core`, `m3-task-queue` |
| `m3-worker` | a Python base image | `m3-core`, `m3-worker`, NeMo Fabric's SDK with its OpenShell provider, OpenShell's SDK |
| `m3-sandbox` | a Python base image | Fabric's runtime server, the three harnesses with their Fabric adapters, git and curl |
| `m3-worker-neorc` | `m3-worker` | `neorc-core`, and the code location of the neorc handlers |
| `m3-cred-authz` | a Python base image | `m3-core`, `m3-cred-authz` |
| `m3-cred-proxy` | Envoy's image | `envoy.yaml` and its Lua filter |
| `m3-task-queue-aws`, `m3-worker-aws`, `m3-cred-authz-aws` | the base image of each | `m3-sqs`, `m3-aws-secrets` |

The Dockerfiles of the base images are in `components/`. The Dockerfiles of a cloud's images are
in `deploy/<cloud>/images/`.

## The neorc worker

The neorc worker runs neorc's own loop, with the `Runner` as a handler. neorc then keeps the
leases, the heartbeats, the startup checks and the refused tokens.

The image `m3-worker-neorc` holds a code location with one module:

```python
# neorc-code/m3_tasks.py
from m3_worker.fabric import FabricOpenShellRunner
from m3_worker.tasks import from_inputs

runner = FabricOpenShellRunner.from_env()


async def code_task(repositories, prompt, harness, model, deadline):
    task = from_inputs(
        {
            "kind": "code",
            "repositories": repositories,
            "prompt": prompt,
            "harness": harness,
            "model": model,
        }
    )
    outcome = await runner.run_task(task, deadline)
    return outcome.to_json()
```

- A neorc flow names the handler `m3_tasks:code_task`.
- neorc accepts a handler defined in its code location alone. `code_task` is defined there, and
  calls the `Runner` inside its body.
- The `Runner` depends on `m3-core` and on the SDKs of Fabric and OpenShell alone. The worker's
  loop and the task queue's client stay out of it.
- The `Runner` keeps the worker's sandbox between two tasks. So the module makes one `Runner`, and
  every handler calls it.

## Adapters per cloud

| port | base | AWS | GCP | Azure |
|---|---|---|---|---|
| `TaskSource` and `Delivery` | `http` and `inprocess`; Redis | SQS | Pub/Sub | Service Bus |
| the task queue's database | PostgreSQL | PostgreSQL on RDS | PostgreSQL on Cloud SQL | PostgreSQL on Azure Database |
| `SecretSource` | files; Vault | Secrets Manager | Secret Manager | Key Vault |
| the model's route in `cred-proxy` | the Anthropic API | Bedrock, with Envoy's AWS request signing | Vertex AI | Microsoft Foundry |
| OpenShell's compute driver | `docker`, `kubernetes`, `vm` | EKS | GKE | AKS |

- PostgreSQL is configuration: the database's URL. A cloud needs no code for it.
- OpenShell's compute driver is configuration. A cloud needs no code for it.
- A route of `cred-proxy` is Envoy configuration. Bedrock's signing is a filter of Envoy.

## Open

- **The sweeper's age.** The age before a queued task is announced again needs a first run on SQS.
- **GCP and Azure.** Their adapters come when a deployment needs them.
