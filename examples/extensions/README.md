# m3-factory on Docker

m3-factory and neorc on one host, with Docker Compose: a folder of extension packs, `packs/`,
with the packs `sec-triage` and `multi-review`, the deployment's own code worker, and all it
takes to run them
([docs/architecture/extensions.md](../../docs/architecture/extensions.md)).

`sec-triage` triages a pull request for security. Claude Haiku decides whether it touches
authentication, authorization, roles, sessions, tokens, secrets or cryptography. Then Claude
Fable, at extra-high effort, reviews it for security when it does, and Claude Opus, at medium
effort, when it does not. The run ends with a report of the findings, in Markdown.

| part | what |
|---|---|
| `code-worker/` | the deployment's own code worker, `FROM m3-worker-neorc`, for every pack and every instance: here, it adds `stand-in-agent`, a runner that answers in a question's schema without a gateway |
| `packs/sec-triage/runners/` | sec-triage's runners, `sec-triage`, `sec-review` and `sec-review-deep`, which ask the agent one question in a JSON Schema and run no tests; `runners.toml` lists them |
| `packs/sec-triage/workers/sec-triage-functions/` | a worker without an agent, `FROM m3-worker-basic`: `pick-reviewer` turns the triage into the reviewer's runner, and `report` writes the report |
| `packs/sec-triage/flows/` | `sec_triage`: triage, pick_reviewer, review and report; and `queues.toml` |
| `packs/sec-triage/ui/` | the screen "Security triage", which takes a pull request's link |
| `packs/multi-review/` | several reviewers of a pull request in parallel, and their findings merged by majority vote; `review_with_report` then waits for a person to acknowledge the report, on an external queue: its [README](packs/multi-review/README.md) |
| `agent.yaml`, `openshell/`, `make-sandbox.sh` | the real agent: Claude Code in an OpenShell sandbox |
| `neorc/` | neorc's image for this host, and its manager's settings |
| `test.env` | the fixed secrets of the tests |
| `.env` | your tokens, which git ignores |

## Run it

This folder runs alone, with one Compose file: build every image, then run them.

    ./build.sh
    docker compose --env-file test.env up

| address | what |
|---|---|
| `http://127.0.0.1:8081/ui/#/x/sec-triage/triage` | the screen "Security triage"; sign in as `ada`, password `ada` |
| `http://127.0.0.1:8420` | neorc's manager and its UI, with each run's report; sign in as `ada`, password `ada` |
| `http://127.0.0.1:8000` | oneberth's shell, over both |

- `compose.yaml` builds nothing, and pulls none of m3-factory's images: it runs what `build.sh`
  built.
- **Without an agent**, sec-triage's runners ask `stand-in-agent`, which answers in their schemas:
  a pull request of an odd number touches authentication, and Fable's review blocks it; one of
  an even number goes to Opus, which finds nothing. "+ Code Task" runs on the stand-in `receipt`.
- **With the agent.** `agent.yaml` goes on top of `compose.yaml`. sec-triage's runners then ask
  Claude in the code worker's OpenShell sandbox, and "+ Code Task" runs there, as "A real
  agent" says.
- A change to a pack builds again: `./build.sh`, then `docker compose --env-file test.env up`.
- `M3_FACTORY_DIR` names the checkout of m3-factory, `../..` by default: `build.sh` builds its
  base images, and the upload of the flows reads m3-factory's own there.
- `tests/extensions/run.sh` runs all of it, and checks each run. `tests/e2e/run.sh` and
  `tests/browser/run.sh` run the same project, for "+ Code Task" and My Runs.

## A real agent

`.env` holds two tokens:

    GITHUB_TOKEN=...              pushes to the repositories and opens pull requests
    CLAUDE_CODE_OAUTH_TOKEN=...   a Claude subscription, from `claude setup-token`

    ./build.sh
    M3_REPOSITORIES=owner/name ./make-sandbox.sh
    docker compose -f compose.yaml -f agent.yaml --env-file test.env --env-file .env up

- `make-sandbox.sh` builds the sandbox image, and writes `worker/settings.toml`. The worker takes
  tasks on the repositories of `M3_REPOSITORIES` alone.
- The gateway makes each sandbox as a container of this host, through the Docker socket, which
  gives it root on the host. It takes Docker 28 or later: Docker 26, as Debian packages it,
  refuses the gateway's copies into a container whose user is `uid:gid`. Docker's own packages
  are at https://docs.docker.com/engine/install/.
- The console lists the repositories that `GITHUB_TOKEN` pushes to. Pick one of
  `M3_REPOSITORIES`, and a model of Claude Code.
- The sandbox outlives a restart of the gateway, with the providers. `openshell-setup` then
  fails with "provider already exists": delete the sandbox, and start again.

### Cursor

The same worker and sandbox run Cursor's CLI, on m3-factory's Fabric adapter `m3.cursor`
(`components/fabric-cursor/`). Cursor is optional. It takes a key in `.env`:

    CURSOR_API_KEY=...            a Cursor API key, from Cursor's dashboard

- `make-sandbox.sh` reads whether `.env` holds the key. With the key, it adds the harness
  `m3.cursor` and the provider `m3-cursor` to `worker/settings.toml`. Run it again after adding or
  removing the key.
- `openshell-setup` imports the profile `openshell/cursor.yaml`.
- `cursor-token-keeper` alone holds the key. It trades the key for a Cursor session's token, makes
  the provider `m3-cursor` of the token, and gives the gateway a new token before the last one
  ends. The worker waits for its first token.
- "+ Code Task" offers Cursor, with the models of `catalog.toml`. A model's name is one that
  `cursor-agent models` lists, and Cursor runs it only when the key's plan includes it.
- The CLI runs with `--force`, as Claude Code runs with `bypassPermissions`: every command and
  tool runs.

### The tokens

Only OpenShell's gateway holds the tokens. The worker and the agent hold placeholders.

- `openshell-setup` imports the profiles `openshell/github.yaml` and `openshell/claude.yaml`,
  and makes the providers `m3-github` and `m3-claude` of the tokens.
- The sandbox gets both providers. Its `GITHUB_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` hold
  placeholders.
- The gateway swaps a placeholder for its token on a request to its service alone: GitHub's
  token for `github.com` and `api.github.com`, Claude's for `api.anthropic.com`, Cursor's session
  token for `api2.cursor.sh` and `api3.cursor.sh`. A placeholder sent elsewhere gets a 403.
- The Cursor API key never enters the sandbox, nor its placeholder. Cursor answers a trade of the
  key with a real token in the response's body, so `cursor-token-keeper` makes the trade, outside
  the sandbox. The sandbox's `CURSOR_AUTH_TOKEN` holds a placeholder of the session's token.
- git sends `x-access-token:<placeholder>` in Basic, and the gateway swaps it inside. The
  worker's API calls send it as a Bearer.
- The sandbox's `fabric-agent-ctl` writes the Claude placeholder in Claude Code's credentials
  file, since Fabric's adapter hands Claude Code no `CLAUDE_CODE_OAUTH_TOKEN`.
- The console reads `GITHUB_TOKEN` itself, to list the repositories.

## The builds

`build.sh` builds m3-factory's base images, the local neorc of `neorc/Dockerfile`, the code worker,
the console with every pack's `ui/`, and then each worker of the packs with the worker's own
`build.sh`. The code worker is two builds: the deployment's own, with `code-worker/build.sh`,
and then every pack's `runners/` on top of it, with m3-factory's
`components/worker-neorc/extensions/Dockerfile`. A worker's
`build.sh` tags the image that `IMAGE` names: `m3-ext-<queue>`, with `M3_IMAGE_PREFIX` before it
and `M3_IMAGE_TAG` after.

A deployment builds the same images under its registry's names, and its own pipeline pushes the
packs' images that `build.sh` lists last:

    M3_IMAGE_PREFIX=registry.example/team/ M3_IMAGE_TAG=1.4.0 examples/extensions/build.sh

## A folder of your own

Copy this folder, replace `packs/sec-triage/` with packs of your own, and set `M3_FACTORY_DIR` to
your checkout of m3-factory. A pack holds all of its own: its runners, flows, screens and
workers; `build.sh` loops over `packs/`. `code-worker/` holds what every pack shares. A pack's
runners go in its `runners/`, which `runners.toml` lists. Each worker's folder
names its queue, holds a `build.sh` adapted from the samples, and the pack's `flows/queues.toml`
declares the queue. A new worker takes its service in `compose.yaml`, its caller in
`neorc/oneberth.toml`, its role in `neorc/roles.toml` and its secret in `test.env`.
