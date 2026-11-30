# A runner of your own

A flow of one's own, `acme_word_count`, whose one task runs on a runner of one's own. The runner
counts the words of a text. A real one calls an API, runs a script, or starts an agent of its
own (docs/architecture/ports-and-adapters.md, "A runner of your own").

```
runners/acme_runner.py        the runner: async def count_words(task, deadline) -> Outcome
neorc-code/acme_tasks.py      the handler, which names the runner: acme_runner:count_words
flows/acme_word_count.yaml    the flow: one task, on the queue acme
flows/queues.toml             declares acme as a worker queue, at the flows' upload
Dockerfile                    acme-worker, from m3-worker-neorc
```

## Build it

From the repository's root, after `m3-worker` and `m3-worker-neorc`:

    docker build -f examples/custom-runner/Dockerfile -t acme-worker .

- The runner is a module in `/app/runners`, which `PYTHONPATH` names. A runner in a package of
  its own registers under `m3.runners`, and the Dockerfile installs it with `uv pip install`.
- The handler joins m3-factory's own in `/app/neorc-code`. neorc runs a handler defined in its
  code location alone, so the handler is a file there, not a package.
- The image's worker serves the queue `acme` (`M3_NEORC_QUEUE`). The code task keeps its own
  worker, on `m3-code`.

## What the neorc deployment needs

- The upload of the flows declares the queue, and stores the flow:

      NEORC_API_TOKEN=<m3-ci's secret> neorc flows upload examples/custom-runner/flows

- The caller of this worker has a role with `neorc/queues/acme:work`, in the deployment's
  `roles.toml`. Its secret reaches the worker as `M3_NEORC_TOKEN_FILE` does for m3-factory's.
- The flow has no screen in the console. neorc's UI starts its runs, or a script with a token.

`tests/test_custom_runner_example.py` runs the flow on neorc's cluster, in the test's process.
