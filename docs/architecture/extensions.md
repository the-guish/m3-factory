# Extensions

A deployment extends m3-factory with packs of its own: workers that run other tasks, the flows
that schedule them, and screens of the console that start them. A pack is a folder, and the
deployment's images hold it. It is the deployment's own code: it runs with the rights of the
worker and of the console it is built into.

`examples/extensions/` holds one pack, `sec-triage`, and a deployment's own code worker, and
`tests/extensions/run.sh` runs them. sec-triage triages a pull request for security on Claude
Haiku, and has it reviewed for security on Claude Fable or Claude Opus, as the triage decides.

## A folder of packs

```
extensions/
  build.sh                      builds every image
  code-worker/                  the deployment's own code worker, for every pack and instance
    Dockerfile                  FROM m3-worker-neorc, with what every pack shares
    build.sh
    runners/                    the deployment's runners, beside the built-in ones
  packs/                        the packs, each a folder that holds all of its own
    sec-triage/                 a pack: its name is lowercase letters, digits and '-'
      runners/                  the pack's runners, for the code worker
        runners.toml            lists them: name = "module:attribute"
        sec_triage.py
      workers/
        sec-triage-functions/   a worker without an agent, on the queue sec-triage-functions
          Dockerfile            FROM m3-worker-basic
          build.sh
          executables/          its tasks, in any language
      flows/
        queues.toml             declares the pack's queues
        *.yaml                  the pack's neorc flows
      ui/
        manifest.json           the pack's screens
        *.ts                    their modules, in TypeScript
    another-pack/
```

- **A worker serves the queue of its folder's name.** `workers/sec-triage-functions/` serves
  `sec-triage-functions`.
  A queue has one pack's worker alone, and the pack's `flows/queues.toml` declares it.
- **A pack holds all of its own**: its runners, workers, flows and screens. `build.sh` loops over
  `packs/`: a pack's runners need no change to `code-worker/`, so a host with many packs holds
  the same `code-worker/` as one with a single pack.
- **There is one code worker**, and it replaces m3-factory's. `code-worker/` is the deployment's
  own, with what every pack and every instance shares, and the build adds each pack's
  `runners/` on top of it. The packs' flows and screens start code tasks on those runners.
- Every part is optional. A pack of flows alone runs on the workers of other packs, or on
  m3-factory's own.

## Workers

A worker is an image, built from its folder with its `Dockerfile`. It starts from one of two
images of m3-factory.

| base image | holds | a task of it is |
|---|---|---|
| `m3-worker-basic` | neorc's worker alone: no Fabric, no OpenShell | an executable of `executables/`, or a Python handler |
| `m3-worker-neorc` | neorc's worker, with m3-factory's runners and the code task | a code task of `m3_code_task`, on the runner it names |

Both start `neorc worker start` with the image's code location, `/app/neorc-code`, on the queue
of `M3_NEORC_QUEUE`, with the secret of the file of `M3_NEORC_TOKEN_FILE`.

### A worker without an agent

```dockerfile
FROM m3-worker-basic
COPY executables/ /app/neorc-code/executables/
```

A flow names an executable by its path, `executables/pick-reviewer`. neorc's worker writes the
task's inputs to its standard input as one JSON object, and reads its result from its standard
output as one JSON value. An exit code other than 0 fails the task, and standard error says why
(neorc's `docs/specs/workers-and-manager.md`, "Executables").

```yaml
steps:
  pick_reviewer:
    queue: sec-triage-functions
    handler: executables/pick-reviewer
    params:
      triage: tasks.triage
```

- The image has Python 3.12. An executable in another language installs its runtime in the
  `Dockerfile`.
- An executable runs with the worker's environment, which holds the worker's neorc secret. It
  is the deployment's own code, as the worker is.
- A Python handler goes in `/app/neorc-code/` as a module, as for a coding worker.

### The code worker

A deployment has one code worker, on the queue `m3-code`, and it replaces m3-factory's. It is
two layers.

**The deployment's own**, `code-worker/`: an image `FROM m3-worker-neorc`, with what every pack
and every instance shares, such as system packages, certificates, settings or a runner of the
deployment's own. The example adds `stand-in-agent`, which answers a question in its schema
without a gateway:

```dockerfile
FROM m3-worker-neorc
COPY runners/ /app/runners/
ENV PYTHONPATH=/app/runners \
    M3_RUNNERS=stand-in-agent=stand_in_agent:StandInAgent
```

**Each pack's runners**, in the pack's own `runners/`, which `runners.toml` lists:

```toml
[runners]
sec-triage = "sec_triage:SecTriage"
sec-review = "sec_triage:SecReview"
sec-review-deep = "sec_triage:DeepSecReview"
```

m3-factory's `components/worker-neorc/extensions/Dockerfile` builds the code worker `FROM` the
deployment's own, with the folder of packs as the build context `extensions`. It copies each
pack's `runners/` to `/app/packs/<pack>/runners/`, and sets `M3_RUNNER_PACKS=/app/packs`. The
worker puts each of those folders on the import path, and offers their runners.

    docker build -f components/worker-neorc/extensions/Dockerfile \
        --build-arg BASE=m3-code-worker-own --build-context extensions=extensions/packs \
        -t m3-code-worker components/worker-neorc/extensions

- **A pack offers names of its own.** A name that another pack, the deployment or an installed
  package offers, or a module that another pack holds, stops the worker's runners from loading,
  and the build refuses it. A pack names its modules after itself: `sec_triage`.
- A pack without `runners/` brings none. Without a folder of packs, the code worker is the
  deployment's own.

It runs m3-factory's own handler, `m3_tasks:code_task`, and needs no handler of its own. **Each
code task names its runner**, in the flow's input `runner`:

| `runner` | runs the task on |
|---|---|
| `""` | the worker's default, `M3_RUNNER`: "+ Code Task" runs there |
| `fabric-openshell`, `receipt` | m3-factory's built-in runners, and any other package's under `m3.runners` |
| a name of `M3_RUNNERS` | a runner of the deployment's own, `name=module:attribute`, split by commas |
| a name of a pack's `runners.toml` | a runner of that pack |

- A run's inputs come from whoever starts it, so a task names a runner of that list alone, never
  an import path. Any other name fails the task: `runner=os:system: this worker offers no such
  runner. It offers: fabric-openshell, receipt, sec-review, sec-review-deep, sec-triage, ...`
- A runner is a `Runner` class or an `async` function of a task and its deadline
  ([ports-and-adapters.md](ports-and-adapters.md), "A runner of your own").
- "+ Code Task" sends `""`, and runs on the default. A pack's flow names the code worker's
  runners for its own tasks.

m3-factory's code worker has two handlers, and a flow of a pack may use either:

| handler | a task of it |
|---|---|
| `m3_tasks:code_task` | changes a repository, and opens draft pull requests: the flow `m3_code_task` |
| `m3_tasks:review_task` | reads a pull request, and answers: a review, or the answer to the runner's question |

`review_task` takes the pull request, the deadline and the runner, and optionally a question, a
harness, an effort and a model, which a runner of one's own may set itself. Its task runs
nothing of the pull request's but what its agent chooses to.

Both take `follows`, an earlier step's result, as `follows: tasks.<step>`: a code task continues
that task's branch, and both resume its harness's session (components.md, "A follow-up").

### Structured answers

A runner of one's own asks the agent one question, and takes the answer in a JSON Schema alone.
It gives the review task two fields of the worker's (components.md, "The tasks"):

- `prompt`: the question, in place of a full review;
- `answer_schema`: a JSON Schema of draft 2020-12, for the answer.

With a schema, the agent changes no file and runs nothing of the pull request's: no tests, no
scripts. The worker hands it the schema, refuses an answer that does not fit, says where it does
not, and asks once more in the same session. A second answer off the schema fails the task.

sec-triage's runners (`packs/sec-triage/runners/sec_triage.py`) work so. Each holds its question, a
pydantic model of its answer, whose JSON Schema it sends, and its model:

| runner | asks | on |
|---|---|---|
| `sec-triage` | does the pull request touch authentication, authorization, roles, sessions, tokens, secrets or cryptography? | Claude Haiku 5.5 |
| `sec-review` | a review for security alone: a verdict, and findings with file, line, severity and fix | Claude Opus 5.5, medium effort |
| `sec-review-deep` | the same review | Claude Fable 5.2, extra-high effort |

The flow `sec_triage` chains them: `triage` on `sec-triage`; `pick_reviewer`, an executable of the
pack, which turns the triage into a runner's name, `sec-review-deep` for a pull request that
touches security and `sec-review` for any other; `review`, which takes that name as its runner;
and `report`, an executable that writes the report in Markdown, the run's output. A step's
result is the next step's parameter: the flow needs no switch.

The runners ask the agent that `SEC_TRIAGE_AGENT` names: `fabric-openshell` in a deployment, or
`stand-in-agent`, the deployment's own runner of `code-worker/`, which answers in their schemas
with no gateway, for local runs and the tests.

- The code worker runs the agent as m3-factory's own does: it takes the same settings,
  `M3_FABRIC_OPENSHELL_SETTINGS_FILE` and the rest (components/worker-neorc/README.md).

## Flows

`flows/` is uploaded as it is, with `neorc flows upload`, by a caller whose role holds
`neorc/flows:upload` and `neorc/queues:declare`. The upload declares the queues of
`queues.toml` first.

- Each worker's caller has a role with `neorc/queues/<queue>:work`, for its queue alone.
- The console's caller holds `neorc/runs:start`, which starts a run of any flow, and reads with
  `neorc/runs:read` and `neorc/queues:read`.

## Screens

A screen is a page of the console that starts runs of the pack's flows. It goes beyond neorc's
forms: any control, lists that depend on each other, values computed in the browser.

```json
{
  "screens": [
    { "id": "triage", "title": "Security triage", "module": "triage.ts",
      "flows": ["sec_triage"], "styles": ["sec-triage.css"] }
  ]
}
```

- `id` is lowercase letters, digits and `-`, and `title` names the screen on the console's rail.
- `module` is an ES module of `ui/`. A `.ts` file is served as the `.js` that its build makes.
- `flows` are the flows the screen may start. **The console starts no other flow for it.**
- `styles` are CSS files of `ui/`, loaded with the screen.
- `menu`, `true` by default, puts the screen on the console's menu. A screen with `false` opens
  from a link alone, such as a task's screen from My Queue, and may start no flow: its `flows`
  may be left out.

The module exports `mount`. The console calls it with an empty element and the console's host,
and calls the function it returns, if any, when the person leaves the screen:

```ts
import type { ConsoleHost } from "m3-console";

export function mount(root: HTMLElement, host: ConsoleHost): () => void {
  const form = document.createElement("form");
  // ... the form's controls ...
  const submit = async (event: SubmitEvent) => {
    event.preventDefault();
    const run = await host.startRun("sec_triage", {
      pull_request: "https://github.com/example/web/pull/7",
      deadline: host.datetime(Date.now() + 3_600_000),
      triage_runner: "sec-triage",
    });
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
| `params` | the query of the screen's route, such as `task` |
| `user` | the person signed in, `name` and `email`, or `null` without sign-in |
| `task(id)` | `GET /api/tasks/<id>`: a task with its inputs |
| `completeTask(id, result)` | `POST /api/tasks/<id>/complete`: completes a pending task of My Queue for the person |

- The console's page allows no inline script and no inline `style` attribute. A screen draws
  with DOM calls, and styles with its CSS files and `element.style`.
- A screen's module and its imports load from the console's own origin, under
  `/extensions/<pack>/`. A screen may import other modules of its pack, as `./form.ts`.
- neorc's manager checks the inputs against the flow, whoever starts the run.

### A task's screen

A task of an external queue waits for a person. The console's My Queue lists such tasks, and
opens each in neorc's UI, unless its flow names a screen of the pack for it, with the fixed param
`m3_screen` of the task's step:

```yaml
acknowledge:
  queue: review-ack
  handler: Read the multi review of the pull request, then acknowledge it.
  params:
    review: flows.review
  fixed_params:
    m3_screen: x/multi-review/ack
```

- `m3_screen` is the screen's route in the console, `x/<pack>/<screen>`. My Queue opens
  `#/x/<pack>/<screen>?task=<id>`, and the screen reads the task's id in `host.params.task`.
- The screen is one of the pack's manifest, off the menu, with `"menu": false`.
- It reads the task with `host.task(id)`, and completes it with `host.completeTask(id, result)`.
  The console completes a task of My Queue's queues alone, for the person signed in
  (components/console/README.md, "My Queue").
- A task with a screen may drop neorc's form: neorc then takes any result, and its own UI offers
  a text field for it. The screen decides the result.
- multi-review's `ui/ack.ts` is one: the pull request, the merged findings, and Acknowledge.

### The build

The console's image compiles every pack's `ui/`, when the build has the folder of packs as the
build context `extensions`:

    docker build -f components/console/Dockerfile --build-context extensions=extensions/packs \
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
  code-worker/
    build.sh                    builds the deployment's own code worker
    Dockerfile
  packs/<pack>/workers/<queue>/
    build.sh                    builds this worker's image, under the name IMAGE gives it
    Dockerfile
```

`examples/extensions/build.sh` and each worker's `build.sh` there are samples: copy them beside
your packs, and adapt them. The packs' `build.sh` builds, in order:

1. m3-factory's base images, from the checkout in `M3_FACTORY_DIR`: `m3-worker`,
   `m3-worker-neorc` and `m3-worker-basic`.
2. `m3-neorc`, neorc's manager and scheduler for the local Compose project. A deployment runs
   neorc as neorc's own documentation says, so this image stays local.
3. The code worker: the deployment's own, by running `code-worker/build.sh` with
   `IMAGE=m3-code-worker-own`; then every pack's `runners/` on top of it, with
   `components/worker-neorc/extensions/Dockerfile`, as `<prefix>m3-code-worker:<tag>`.
4. The console, with every pack's `ui/`, as `<prefix>m3-console-extensions:<tag>`.
5. Each worker of the packs, by running its own `build.sh` with
   `IMAGE=<prefix>m3-ext-<queue>:<tag>`.

It lists the deployment's images last: the code worker's, the console's and each pack worker's.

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

`examples/extensions/compose.yaml` runs m3-factory with the folder's packs on one host, alone:
neorc's manager and scheduler, Keycloak, the upload of every flow, the code worker with every
pack's runners, a worker per queue of the packs, the console with the packs' screens, and
oneberth's shell. **It
builds nothing**: it runs the images that `build.sh` built, under the names of the same
`M3_IMAGE_PREFIX` and `M3_IMAGE_TAG`, and pulls none of them.

    cd examples/extensions
    ./build.sh
    docker compose --env-file test.env up

The folder holds all it runs, and is the Compose project of the tests too:

| file | holds |
|---|---|
| `compose.yaml` | the services; `worker`, the code worker, and `ext-<queue>` for each worker of the packs |
| `neorc/oneberth.toml`, `neorc/roles.toml` | neorc's callers and roles: m3-factory's, and `worker-<queue>` for each worker, whose role works its queue alone |
| `test.env` | the secrets of every caller, for the tests alone |
| `keycloak/realm.json`, `catalog.toml`, `shell.toml` | Keycloak's realm, the lists of "+ Code Task", the shell's rail |

A worker of your own takes four lines in three files: its service in `compose.yaml`, its caller in
`oneberth.toml`, its role in `roles.toml`, and its secret in `test.env`.
`tests/test_extensions_example.py` checks that they agree with the folders of `workers/`.

The code worker there has the stand-in runner `receipt` as its default, and sec-triage's runners
ask the stand-in agent. `examples/extensions/agent.yaml`, on top of the Compose file, names the
real agent for both, with its OpenShell gateway, the sandbox of `make-sandbox.sh` and the worker's
settings, with the pull requests' repositories in them.

## A deployment

A deployment runs the packs' images that `build.sh` built and its pipeline pushed, as
`compose.yaml` runs them on one host:

| on one host | in a deployment |
|---|---|
| `worker`, on `m3-code-worker` | the code worker, on the same image, in place of m3-factory's |
| `ext-<queue>`, on `m3-ext-<queue>` | a worker process per queue, on the same image, with `M3_NEORC_QUEUE`, `NEORC_MANAGER_ADDRESS` and `M3_NEORC_TOKEN_FILE` |
| `console`, on `m3-console-extensions` | the console, on the same image |
| a caller and a role per worker, in `neorc/oneberth.toml` and `neorc/roles.toml` | the same, in the neorc deployment's |
| `flows-upload` | `neorc flows upload packs/<pack>/flows` for each pack, in CI, as `m3-ci` |
| the stand-in runner | `M3_RUNNER` and the settings of the agent, as for m3-factory's worker |

## Open

- **A screen's runs.** A screen starts runs, and reads none. The console's My Runs lists them
  with the person's other runs. The console's caller holds `neorc/runs:read`, so a run's state on
  a screen takes a route of the console's API.
- **Steps of the agent's run.** A runner of one's own replaces the whole run of an agent, or
  wraps it. The clone, the executables, the agent and the drafts are not parts it can call.
- **One build per change.** A pack's change rebuilds its images, and a new flow or handler
  restarts its worker: neorc's worker checks its handlers at start.
