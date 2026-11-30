# Extensions on Docker

A folder of extension packs, with one pack, `acme`, run on the Compose project of
`examples/docker/` ([docs/architecture/extensions.md](../../docs/architecture/extensions.md)).

| part | what |
|---|---|
| `acme/workers/acme-tools/` | a worker without an agent, `FROM m3-worker-basic`, whose executable `word-count` counts the words of a text |
| `acme/workers/acme-coder/` | a coding worker, `FROM m3-worker-neorc`, whose runner `acme_runner:CheckedCodeRunner` refuses a short prompt and runs the others on the worker's runner |
| `acme/flows/` | `acme_word_count` on `acme-tools`, `acme_code_task` on `acme-coder`, and `queues.toml` |
| `acme/ui/` | the screens "Word count" and "Quick fix", in TypeScript |

## Run it

From the repository's root, build every image, write the overlay that runs them, and run it:

    examples/extensions/build.sh
    python3 scripts/extensions-compose.py examples/extensions
    docker compose --project-directory examples/docker -f examples/docker/compose.yaml \
        -f examples/extensions/.generated/compose.yaml --env-file examples/docker/test.env \
        up --no-build

| address | what |
|---|---|
| `http://127.0.0.1:8081/ui/#/x/acme/word-count` | the screen "Word count" |
| `http://127.0.0.1:8081/ui/#/x/acme/quick-fix` | the screen "Quick fix" |
| `http://127.0.0.1:8420` | neorc's manager and its UI; sign in as `ada`, password `ada` |

- The coding worker has the stand-in runner, `receipt`: a code task's run ends with
  `{"checked_by": "acme", "run": "received"}`.
- A change to a pack builds again, and writes the overlay again.
- `tests/extensions/run.sh` runs all of it, and checks each run.

## The builds

`build.sh` builds m3-factory's base images, the local neorc of `examples/docker`, the console
with every pack's `ui/`, and then each worker with the worker's own `build.sh`. A worker's
`build.sh` tags the image that `IMAGE` names: `m3-ext-<queue>`, with `M3_IMAGE_PREFIX` before it
and `M3_IMAGE_TAG` after.

A deployment builds the same images under its registry's names, and its own pipeline pushes the
packs' images that `build.sh` lists last:

    M3_IMAGE_PREFIX=registry.example/acme/ M3_IMAGE_TAG=1.4.0 examples/extensions/build.sh

## A folder of your own

Copy `build.sh` and the layout of `acme/` into a folder of your own, and set `M3_FACTORY_DIR` to
your checkout of m3-factory. Each worker's folder names its queue, holds a `build.sh` adapted
from the samples, and the pack's `flows/queues.toml` declares the queue.
