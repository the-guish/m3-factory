# m3-factory
m3-factory is under the [Apache License 2.0](LICENSE): see
[docs/legal/licensing.md](docs/legal/licensing.md).
Contributions follow [CONTRIBUTING.md](CONTRIBUTING.md).

## The Compose project of the tests

m3-factory runs in the cloud. `examples/extensions/` holds the Compose project of the tests:
neorc's manager and scheduler, Keycloak, the upload of the flows, the code worker with the
extensions' packs, their workers, and the console. The tests start it on one host, and a person
starts it the same way. Its `build.sh` builds every image first:

    cd examples/extensions
    ./build.sh
    docker compose --env-file test.env up

The console serves on http://127.0.0.1:8081: sign in at the Keycloak of the tests as `ada`, with
the password `ada`. Its "+ Code Task" offers the repositories, their branches, the agents and
their models of `examples/extensions/catalog.toml`, and starts a run of the neorc flow
`m3_code_task` on the manager. The code worker runs the run's one task, and prints
`task received` with the task's id and the run's id: the worker there has the stand-in runner.
`examples/extensions/README.md` adds the real agent.

A program calls the console's API with a caller's secret, such as the tests' `m3-tests`:

    secret=$(sed -n 's/^M3_CONSOLE_CALLER_M3_TESTS_SECRET=//p' examples/extensions/test.env)
    curl -X POST http://127.0.0.1:8081/api/code-tasks \
        -H "Authorization: Bearer $secret" -H 'Content-Type: application/json' \
        -d '{"repository": "example/web", "base_branch": "main", "branch": "m3/health-check",
             "prompt": "Add a health check.",
             "harness": "nvidia.fabric.claude", "model_provider": "anthropic",
             "model": "claude-opus-5-5", "reasoning_effort": "high", "time_limit_minutes": 60}'

neorc's manager answers on http://127.0.0.1:8420. The scheduler's secret, in
`examples/extensions/test.env`, reads a run:

    secret=$(sed -n 's/^NEORC_CALLER_SCHEDULER_SECRET=//p' examples/extensions/test.env)
    curl http://127.0.0.1:8420/neorc/runs/<run id> -H "Authorization: Bearer $secret"

The console's link "Open the run in neorc" opens the run in neorc's UI. Click "Sign in" there, and
sign in at the Keycloak of the tests as `ada`, with the password `ada`. Keycloak is part of the
tests alone. A deployment of neorc brings its own identity provider.

The console's My Runs, My Queue, Queues and Tasks read neorc's manager over HTTP. Workers stays empty
([components/console/README.md](components/console/README.md)).

[docs/architecture/components.md](docs/architecture/components.md) describes the components, and
[docs/architecture/ports-and-adapters.md](docs/architecture/ports-and-adapters.md) the neorc
worker and the worker alone. [components/worker-neorc/README.md](components/worker-neorc/README.md)
lists what m3-factory needs of a neorc deployment.
