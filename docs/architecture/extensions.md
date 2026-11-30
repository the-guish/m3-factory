# Extensions

A deployment extends m3-factory with packs of its own: workers that run other tasks, the flows
that schedule them, and screens of the console that start them. A pack is a folder, and the
deployment's images hold it. It is the deployment's own code: it runs with the rights of the
worker and of the console it is built into.

`examples/extensions/` holds one pack, `acme`, and `tests/extensions/run.sh` runs it.

## A folder of packs

```
extensions/
  acme/                         a pack: its name is lowercase letters, digits and '-'
    workers/
      acme-tools/               a worker without an agent, on the queue acme-tools
        Dockerfile              FROM m3-worker-basic
        executables/            its tasks, in any language
      acme-coder/               a coding worker, on the queue acme-coder
        Dockerfile              FROM m3-worker-neorc
        runners/                a runner of acme's own
        neorc-code/             the handlers of acme's flows
    flows/
      queues.toml               declares the pack's queues
      *.yaml                    the pack's neorc flows
    ui/
      manifest.json             the pack's screens
      *.ts                      their modules, in TypeScript
  another-pack/
```

- **A worker serves the queue of its folder's name.** `workers/acme-tools/` serves `acme-tools`.
  A queue has one pack's worker alone, and the pack's `flows/queues.toml` declares it.
- Every part is optional. A pack of flows alone runs on the workers of other packs, or on
  m3-factory's own.

## Workers

A worker is an image, built from its folder with its `Dockerfile`. It starts from one of two
images of m3-factory.

| base image | holds | a task of it is |
|---|---|---|
| `m3-worker-basic` | neorc's worker alone: no Fabric, no OpenShell | an executable of `executables/`, or a Python handler |
| `m3-worker-neorc` | neorc's worker, with m3-factory's runners and the code task | a Python handler, which may hand a task to a runner |

Both start `neorc worker start` with the image's code location, `/app/neorc-code`, on the queue
of `M3_NEORC_QUEUE`, with the secret of the file of `M3_NEORC_TOKEN_FILE`.

### A worker without an agent

```dockerfile
FROM m3-worker-basic
COPY executables/ /app/neorc-code/executables/
```

A flow names an executable by its path, `executables/word-count`. neorc's worker writes the
task's inputs to its standard input as one JSON object, and reads its result from its standard
output as one JSON value. An exit code other than 0 fails the task, and standard error says why
(neorc's `docs/specs/workers-and-manager.md`, "Executables").

```yaml
steps:
  count:
    queue: acme-tools
    handler: executables/word-count
    params:
      text: inputs.text
```

- The image has Python 3.12. An executable in another language installs its runtime in the
  `Dockerfile`.
- An executable runs with the worker's environment, which holds the worker's neorc secret. It
  is the deployment's own code, as the worker is.
- A Python handler goes in `/app/neorc-code/` as a module, as for a coding worker.

### A coding worker

```dockerfile
FROM m3-worker-neorc
COPY runners/ /app/runners/
ENV PYTHONPATH=/app/runners
COPY neorc-code/ /app/neorc-code/
```

The handler is defined in the code location, as neorc requires. It builds the task's inputs from
the flow's, and hands the task to a runner with `run_task`:

```python
from m3_worker_neorc import run_task
from m3_worker_neorc.code_task import CodeTaskFailedError, code_task_inputs


async def code_task(run_id, repository, base_branch, prompt, deadline):
    inputs = code_task_inputs(
        repository=repository,
        base_branch=base_branch,
        prompt=prompt,
        harness="nvidia.fabric.claude",
        reasoning_effort="",
        model_provider="anthropic",
        model="claude-sonnet-5-5",
    )
    return await run_task(
        inputs,
        run_id=run_id,
        deadline=deadline,
        runner="acme_runner:CheckedCodeRunner",
        failed=CodeTaskFailedError,
    )
```

- The runner is a `Runner` class or an `async` function of a task and its deadline, named by an
  import path or an entry point ([ports-and-adapters.md](ports-and-adapters.md), "A runner of
  your own").
- acme's runner holds the runner of `M3_RUNNER`, the agent of `fabric-openshell`, and hands it the
  tasks that keep acme's rules. A handler that names no runner gets `M3_RUNNER`'s.
- The coding worker runs the agent as m3-factory's own worker does: it takes the same settings,
  `M3_FABRIC_OPENSHELL_SETTINGS_FILE` and the rest (components/worker-neorc/README.md).

## Flows

`flows/` is uploaded as it is, with `neorc flows upload`, by a caller whose role holds
`neorc/flows:upload` and `neorc/queues:declare`. The upload declares the queues of
`queues.toml` first.

- Each worker's caller has a role with `neorc/queues/<queue>:work`, for its queue alone.
- The console's caller holds `neorc/runs:start`, which starts a run of any flow.

## Screens

A screen is a page of the console that starts runs of the pack's flows. It goes beyond neorc's
forms: any control, lists that depend on each other, values computed in the browser.

```json
{
  "screens": [
    { "id": "word-count", "title": "Word count", "module": "word-count.ts",
      "flows": ["acme_word_count"], "styles": ["acme.css"] }
  ]
}
```

- `id` is lowercase letters, digits and `-`, and `title` names the screen on the console's rail.
- `module` is an ES module of `ui/`. A `.ts` file is served as the `.js` that its build makes.
- `flows` are the flows the screen may start. **The console starts no other flow for it.**
- `styles` are CSS files of `ui/`, loaded with the screen.

The module exports `mount`. The console calls it with an empty element and the console's host,
and calls the function it returns, if any, when the person leaves the screen:

```ts
import type { ConsoleHost } from "m3-console";

export function mount(root: HTMLElement, host: ConsoleHost): () => void {
  const form = document.createElement("form");
  // ... the form's controls ...
  const submit = async (event: SubmitEvent) => {
    event.preventDefault();
    const run = await host.startRun("acme_word_count", { text: "..." });
    // run.run_id, run.status, run.run_url; host.runLink(run) links to it in neorc's UI
  };
  form.addEventListener("submit", submit);
  root.append(form);
  return () => form.removeEventListener("submit", submit);
}
```

`components/console/extensions/m3-console.d.ts` declares the host:

| member | does |
|---|---|
| `screen` | the screen, as its manifest lists it |
| `startRun(flow, inputs)` | `POST /api/flows/<flow>/runs`, and the run; rejects with the console's refusal |
| `datetime(when)` | a datetime input, in neorc's form `{"$datetime": "..."}` |
| `toast(message)` | a short message at the bottom of the page |
| `runLink(run)` | a link to the run in neorc's UI, or `null` |

- The console's page allows no inline script and no inline `style` attribute. A screen draws
  with DOM calls, and styles with its CSS files and `element.style`.
- A screen's module and its imports load from the console's own origin, under
  `/extensions/<pack>/`. A screen may import other modules of its pack, as `./form.ts`.
- neorc's manager checks the inputs against the flow, whoever starts the run.

### The build

The console's image compiles every pack's `ui/`, when the build has the folder of packs as the
build context `extensions`:

    docker build -f components/console/Dockerfile --build-context extensions=extensions \
        -t m3-console .

- TypeScript 5.9.3 compiles each pack apart, strict, against `m3-console.d.ts`, and refuses to
  emit on an error. `components/console/extensions/build.sh` does it.
- Every other file of `ui/` is copied as it is: the manifest, CSS, images, JavaScript.
- Without the context, the image holds no screen.
- A manifest the console cannot read stops the console at start, with the reason.

## Images

Every image of the packs is built once, by the packs' own scripts, and the same images run on one
host and in a deployment. A deployment then runs them as the local Compose project does, on its
cloud's services.

```
extensions/
  build.sh                      builds every image, in order
  <pack>/workers/<queue>/
    build.sh                    builds this worker's image, under the name IMAGE gives it
    Dockerfile
```

`examples/extensions/build.sh` and each worker's `build.sh` there are samples: copy them beside
your packs, and adapt them. The packs' `build.sh` builds, in order:

1. m3-factory's base images, from the checkout in `M3_FACTORY_DIR`: `m3-worker`,
   `m3-worker-neorc` and `m3-worker-basic`.
2. `m3-neorc`, neorc's manager and scheduler for the local Compose project. A deployment runs
   neorc as neorc's own documentation says, so this image stays local.
3. The console, with every pack's `ui/`, as `<prefix>m3-console-extensions:<tag>`.
4. Each worker, by running its own `build.sh` with `IMAGE=<prefix>m3-ext-<queue>:<tag>`.

It lists the packs' images last: the console's and each worker's.

| variable | does |
|---|---|
| `M3_FACTORY_DIR` | the checkout of m3-factory; `../..` of the sample by default |
| `M3_IMAGE_PREFIX` | put before each image's name, such as `registry.example/team/` |
| `M3_IMAGE_TAG` | each image's tag, `latest` by default |
| `M3_BUILD_ARGS` | more arguments for `docker build`, such as `--platform linux/amd64` |

- **A worker's `build.sh` is the pack's own.** It builds the image any way it likes, with build
  arguments, secrets or more contexts, as long as it tags the image that `IMAGE` names. The
  sample runs `docker build` on the worker's folder.
- **`build.sh` builds, and pushes nothing.** A deployment's own pipeline logs in to its registry
  and pushes the packs' images, under the names that `M3_IMAGE_PREFIX` and `M3_IMAGE_TAG` gave
  them.
- The base images stay local: each worker's image holds its base's layers, so a deployment pulls
  the packs' images alone.

## Running the packs on one host

`scripts/extensions-compose.py` writes a Compose overlay for `examples/docker`, from a folder of
packs. It needs Python 3.11 or later alone. **It builds nothing**: it runs the images that the
packs' `build.sh` built, under the names of the same `M3_IMAGE_PREFIX` and `M3_IMAGE_TAG`.

    examples/extensions/build.sh
    python3 scripts/extensions-compose.py examples/extensions
    docker compose --project-directory examples/docker -f examples/docker/compose.yaml \
        -f examples/extensions/.generated/compose.yaml --env-file examples/docker/test.env \
        up --no-build

It writes `<folder>/.generated/`, which git ignores:

- **A service per worker**, `ext-<queue>`, on the image `<prefix>m3-ext-<queue>:<tag>`.
- **A caller and a role per worker**, `worker-<queue>`, added to `examples/docker`'s
  `oneberth.toml` and `roles.toml`, with a secret made at the first writing and kept after.
- **The upload of every pack's flows**, as `m3-ci`, after m3-factory's own.
- **The console**, on `<prefix>m3-console-extensions:<tag>`.

A coding worker there has the stand-in runner `receipt`, as `examples/docker`'s worker has.
`M3_EXTENSIONS_RUNNER=fabric-openshell` names the agent, with the settings that
`examples/docker/agent.yaml` gives m3-factory's worker.

A folder that cannot run stops the script with every fault: a queue that no `queues.toml`
declares, two workers on one queue, a worker without a `build.sh`, a pack's name.

## A deployment

A deployment runs the packs' images that `build.sh` built and its pipeline pushed, as the overlay
runs them on one host:

| on one host | in a deployment |
|---|---|
| `ext-<queue>`, on `m3-ext-<queue>` | a worker process per queue, on the same image, with `M3_NEORC_QUEUE`, `NEORC_MANAGER_ADDRESS` and `M3_NEORC_TOKEN_FILE` |
| `console`, on `m3-console-extensions` | the console, on the same image |
| a caller and a role per worker, in the overlay's `oneberth.toml` and `roles.toml` | the same, in the neorc deployment's |
| `extensions-upload` | `neorc flows upload <pack>/flows` for each pack, in CI, as `m3-ci` |
| the stand-in runner | `M3_RUNNER` and the settings of the agent, as for m3-factory's worker |

## Open

- **A screen's runs.** A screen starts runs, and reads none: the console's caller holds
  `neorc/runs:start` alone. A run's state on a screen takes `neorc/runs:read`.
- **Steps of the agent's run.** A runner of one's own replaces the whole run of an agent, or
  wraps it. The clone, the executables, the agent and the drafts are not parts it can call.
- **One build per change.** A pack's change rebuilds its images, and a new flow or handler
  restarts its worker: neorc's worker checks its handlers at start.
