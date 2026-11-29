# The neorc worker

neorc runs m3-factory's tasks. This component holds what neorc needs from m3-factory: the flow of
a code task, the handler of its one task, and the worker that serves the flow's queue.

```
flows/m3_code_task.yaml   the flow: one task, on the queue m3-code, with the handler m3_tasks:code_task
flows/queues.toml         declares m3-code as a worker queue, at the flows' upload
neorc-code/m3_tasks.py    the code location: the handler, which calls m3_worker_neorc
src/m3_worker_neorc/      the package: the code task, and the command m3-worker-neorc
Dockerfile                m3-worker-neorc, from m3-worker
```

## A code task

The console's "+ Code Task" starts a run of the flow with the code task's values
(components/console/README.md). neorc's scheduler publishes the run's one task on `m3-code`, and
the neorc worker receives it, claims it, and calls the handler with the run's inputs:

| input | holds |
|---|---|
| `run_id` | the run's id, from `neorc.flow_run_id`: it names the task and its branch, `m3/task-<run id>` |
| `repository`, `base_branch` | the repository, as `owner/name`, and the branch the agent starts from |
| `prompt` | the task's description |
| `harness` | the id of the harness's Fabric adapter, such as `nvidia.fabric.claude` |
| `reasoning_effort` | one of the harness's effort values, or empty for its default |
| `model_provider`, `model` | the model, as NeMo Fabric names it |
| `deadline` | when the run ends, as a datetime |

The handler builds a code task's inputs from them (docs/architecture/components.md, "The tasks"),
and hands the task to the worker's `Runner`. The runner's result becomes the neorc task's result,
and the run's output. The runner's error fails the neorc task, with the error.

## Settings

| variable | holds |
|---|---|
| `NEORC_MANAGER_ADDRESS` | the address of neorc's manager |
| `M3_NEORC_TOKEN_FILE` | a file with the worker's neorc token, of the role `neorc/worker` on `m3-code`; or `NEORC_API_TOKEN` with the token |
| `NEORC_ALLOW_INSECURE_HTTP` | `1` to send the token over plain HTTP to a host that is not this one, on a network nobody else reads |
| `M3_NEORC_CODE_LOCATION` | the handlers, `/app/neorc-code` by default |
| `M3_NEORC_QUEUE` | the queue, `m3-code` by default |
| `M3_RUNNER` | the runner, `fabric-openshell` by default, or `receipt` |
| `M3_FABRIC_OPENSHELL_SETTINGS_FILE` | the settings of the `fabric-openshell` runner (docs/architecture/components.md, "Settings") |

- The arguments of `m3-worker-neorc` go on to `neorc worker start`, such as `--poll-timeout`.
- The process makes its runner at its first task, and keeps it. A wrong setting of the runner
  fails that task, and the next task tries again.
- neorc's worker runs one task at a time.

## Deploy it

1. Declare the queue, and make the worker's token, as neorc's README says:

       neorc queues declare m3-code --kind worker
       neorc tokens create m3-worker-1 --role neorc/worker --resource m3-code

2. Upload the flows with a token of the role `neorc/ci`, as CI would:

       neorc flows upload components/worker-neorc/flows

3. Build the images, and start the worker with its token and the manager's address:

       docker build -f components/worker/Dockerfile -t m3-worker .
       docker build -f components/worker-neorc/Dockerfile -t m3-worker-neorc .

The local Compose project does all three (deploy/compose/compose.yaml).

## Try it without a deployment

neorc runs the flow in one process, with the stand-in runner:

    M3_RUNNER=receipt uv run neorc run components/worker-neorc/neorc-code \
        --flows-dir components/worker-neorc/flows --flow m3_code_task --inputs '{
          "repository": "acme/web", "base_branch": "main", "prompt": "Add a health check.",
          "harness": "nvidia.fabric.claude", "reasoning_effort": "",
          "model_provider": "anthropic", "model": "claude-opus-5-5",
          "deadline": {"$datetime": "2100-01-01T00:00:00+00:00"}}'

It prints `task received` with the run's id, then the run's output, `"received"`.
