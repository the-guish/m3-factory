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

From the repository's root:

    python3 scripts/extensions-compose.py examples/extensions
    docker build -f components/worker/Dockerfile -t m3-worker .
    docker compose --project-directory examples/docker -f examples/docker/compose.yaml \
        -f examples/extensions/.generated/compose.yaml --env-file examples/docker/test.env \
        up --build

| address | what |
|---|---|
| `http://127.0.0.1:8081/ui/#/x/acme/word-count` | the screen "Word count" |
| `http://127.0.0.1:8081/ui/#/x/acme/quick-fix` | the screen "Quick fix" |
| `http://127.0.0.1:8420` | neorc's manager and its UI; sign in as `ada`, password `ada` |

- The coding worker has the stand-in runner, `receipt`: a code task's run ends with
  `{"checked_by": "acme", "run": "received"}`.
- A change to a pack writes the overlay again, and rebuilds: `up --build`.
- `tests/extensions/run.sh` runs all of it, and checks each run.

## A folder of your own

Copy the layout of `acme/` into a folder of your own, and give the script that folder. A worker's
folder names its queue, and the pack's `flows/queues.toml` declares it.
