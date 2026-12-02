# The neorc worker

neorc runs m3-factory's tasks. This component holds what neorc needs from m3-factory: the flow of
a code task, the handler of its one task, and the worker that serves the flow's queue.

```
flows/m3_code_task.yaml   the flow: one task, on the queue m3-code, with the handler m3_tasks:code_task
flows/queues.toml         declares m3-code as a worker queue, at the flows' upload
neorc-code/m3_tasks.py    the code location: the handlers code_task and review_task, which call m3_worker_neorc
src/m3_worker_neorc/      the package: the code task, the review task, a follow-up, and the command m3-worker-neorc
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
| `runner` | a runner the worker offers, or empty for its default, `M3_RUNNER`; "+ Code Task" sends it empty |

The handler builds a code task's inputs from them (docs/architecture/components.md, "The tasks"),
and hands the task to the runner it names. The runner's result becomes the neorc task's result,
and the run's output. The runner's error fails the neorc task, with the error.

The result holds the drafts, `pull_requests`, each with its repository, branch and link, and the
agent's `response`. On a harness that keeps its state, it also holds the harness's `session`.

## A follow-up

A step of a flow of one's own may follow an earlier step: both handlers take `follows`, an
earlier step's result, as `follows: tasks.<step>`.

```yaml
  fix_up:
    queue: m3-code
    handler: m3_tasks:code_task
    params:
      run_id: neorc.flow_run_id
      # ... the code task's inputs, as above
      follows: tasks.code_task
```

- `code_task` continues the branch of the earlier task's draft in its repository, and keeps that
  draft: the worker pushes onto the branch, without force. A result without a draft for the
  repository leaves the task a branch of its own.
- Both handlers resume the earlier task's `session` when the harness is the session's. Another
  harness, or a result without a session, starts a session anew.
- A session lives in the sandbox of the worker that ran it. A follow-up that another worker
  takes, or that comes after its worker restarted, fails with `session_not_found`: a deployment
  with several code workers routes a follow-up to the same one, or leaves the session out.
- A value that is no task's result fails the task, with `FollowsRefusedError`.
- `m3_code_task` names no `follows`: its runs start alone.

## A review task

The handler `m3_tasks:review_task` serves the flows of extensions (docs/architecture/extensions.md).
It reads a pull request, and answers: a review, or the answer to a runner's question.

| input | holds |
|---|---|
| `run_id` | the run's id, from `neorc.flow_run_id` |
| `pull_request` | the link of the pull request |
| `deadline` | when the task ends, as a datetime |
| `runner` | a runner the worker offers, or empty for its default |
| `prompt`, `harness`, `reasoning_effort`, `model_provider`, `model` | optional: the question, the harness and the model; a runner of one's own may set them itself |
| `follows` | optional: an earlier step's result, whose session the review resumes ("A follow-up") |

The handler builds a review task's inputs from them, and leaves out each empty value. The
runner's result is the neorc task's result, and its error fails the task.

## Settings

| variable | holds |
|---|---|
| `NEORC_MANAGER_ADDRESS` | the address of neorc's manager |
| `M3_NEORC_TOKEN_FILE` | a file with the secret of the worker's neorc caller, whose role holds `neorc/queues/m3-code:work`; or `NEORC_API_TOKEN` with the secret |
| `NEORC_ALLOW_INSECURE_HTTP` | `1` to send the secret over plain HTTP to a host that is not this one, on a network nobody else reads |
| `M3_NEORC_CODE_LOCATION` | the handlers, `/app/neorc-code` by default |
| `M3_NEORC_QUEUE` | the queue, `m3-code` by default |
| `M3_RUNNER` | the default runner, `fabric-openshell` by default, or `receipt`, or a runner of your own: a name the worker offers, or an import path, `module:attribute` |
| `M3_RUNNERS` | the image's own runners, beside the built-in ones, as `name=module:attribute`, split by commas: a task's `runner` may name them |
| `M3_RUNNER_PACKS` | a folder of packs, whose runners a task's `runner` may name: each `<pack>/runners/runners.toml` lists its pack's, and `<pack>/runners/` goes on the import path. `extensions/Dockerfile` sets it |
| `M3_FABRIC_OPENSHELL_SETTINGS_FILE` | the settings of the `fabric-openshell` runner (docs/architecture/components.md, "Settings") |
| `M3_FACTORY_WORKER_MAX_CONCURRENCY` | the most tasks the worker runs at once, 1 by default |

- The arguments of `m3-worker-neorc` go on to `neorc worker start`, such as `--poll-timeout`.
  `--concurrency` is refused: `M3_FACTORY_WORKER_MAX_CONCURRENCY` sets it.
- The process makes each runner at the first task that names it, and keeps it. A wrong setting
  of the runner fails that task, and the next task tries again.
- A task names a runner the worker offers alone, never an import path. Another name fails it.
- A deployment's own code worker replaces this one, with runners of its own in `M3_RUNNERS`, and
  `extensions/Dockerfile` adds every pack's runners on top of it
  (docs/architecture/extensions.md, "The code worker").
- `M3_FACTORY_WORKER_MAX_CONCURRENCY` goes to `neorc worker start` as `--concurrency`. The
  runner keeps as many workspaces in its sandbox, one for each task at once.

## What m3-factory needs of a neorc deployment

neorc's own deployment brings its manager, its scheduler, its database, its identity provider
and its people's roles. m3-factory adds a queue, a flow and three callers to it.

- The queue `m3-code` and the flow `m3_code_task` reach the manager with one upload. The upload
  declares the queue first, from `flows/queues.toml`:

      NEORC_API_TOKEN=<m3-ci's secret> neorc flows upload components/worker-neorc/flows

- Each caller has a secret of its own, under `[callers.<name>]` in the manager's
  `oneberth.toml`. The deployment's `roles.toml` gives each caller a role with these
  permissions:

| caller | sends its secret from | permissions |
|---|---|---|
| `m3-ci` | `NEORC_API_TOKEN`, in CI | `neorc/flows:upload`, `neorc/queues:declare` |
| `m3-worker` | `M3_NEORC_TOKEN_FILE`, in this worker | `neorc/queues/m3-code:work` |
| `m3-console` | `M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE`, in the console | `neorc/runs:start`, `neorc/runs:read`, `neorc/queues:read` |

The worker exits at start while `m3-code` is undeclared. The upload comes first.

Build the worker's images from the repository's root:

    docker build -f components/worker/Dockerfile -t m3-worker .
    docker build -f components/worker-neorc/Dockerfile -t m3-worker-neorc .

The Compose project of the tests does all of it on one host (examples/extensions/compose.yaml).

## Try it without a deployment

neorc runs the flow in one process, with the stand-in runner:

    M3_RUNNER=receipt uv run neorc run components/worker-neorc/neorc-code \
        --flows-dir components/worker-neorc/flows --flow m3_code_task --inputs '{
          "repository": "acme/web", "base_branch": "main", "prompt": "Add a health check.",
          "harness": "nvidia.fabric.claude", "reasoning_effort": "",
          "model_provider": "anthropic", "model": "claude-opus-5-5",
          "deadline": {"$datetime": "2100-01-01T00:00:00+00:00"}}'

It prints `task received` with the run's id, then the run's output, `"received"`.
