# Extensions on Docker

A folder of extension packs, `packs/`, with one pack, `sec-triage`, the deployment's own code
worker, and all it takes to run them on one host ([docs/architecture/extensions.md](../../docs/architecture/extensions.md)).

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
  Claude in the code worker's OpenShell sandbox, and "+ Code Task" runs there. The gateway, its
  providers, the sandbox and the worker's settings are `examples/docker`'s. `M3_REPOSITORIES`
  names the pull requests' repositories, and `../docker/.env` holds `GITHUB_TOKEN` and
  `CLAUDE_CODE_OAUTH_TOKEN`:

      (cd ../docker && M3_REPOSITORIES=owner/name ./make-sandbox.sh)
      docker compose -f compose.yaml -f agent.yaml --env-file test.env --env-file ../docker/.env up
- A change to a pack builds again: `./build.sh`, then `docker compose --env-file test.env up`.
- `M3_FACTORY_DIR` names the checkout of m3-factory, `../..` by default: `build.sh` builds its
  base images, and the upload of the flows reads m3-factory's own there.
- `tests/extensions/run.sh` runs all of it, and checks each run.

## The builds

`build.sh` builds m3-factory's base images, the local neorc of `examples/docker`, the code worker,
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
