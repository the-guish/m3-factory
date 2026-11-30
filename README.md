# m3-factory
m3-factory is under the [Apache License 2.0](LICENSE): see
[docs/legal/licensing.md](docs/legal/licensing.md).
Contributions follow [CONTRIBUTING.md](CONTRIBUTING.md).

## The Compose project of the tests

m3-factory runs in the cloud. `examples/docker/` holds the Compose project of the tests: neorc's
manager and scheduler, Keycloak, the upload of the flows, the neorc worker and the console. The
tests start it on one host, and a person starts it the same way. The neorc worker's image starts
from the worker's, which Compose does not build:

    docker build -f components/worker/Dockerfile -t m3-worker .
    docker compose --project-directory examples/docker --env-file examples/docker/test.env up --build

The console serves on http://127.0.0.1:8081. Its "+ Code Task" offers the repositories, their
branches, the agents and their models of `examples/docker/catalog.toml`, and starts a run of the
neorc flow `m3_code_task` on the manager. The neorc worker runs the run's one task, and prints
`task received` with the run's id: the worker there has the stand-in runner.

The console's API starts one the same way:

    curl -X POST http://127.0.0.1:8081/api/code-tasks \
        -H 'Content-Type: application/json' \
        -d '{"repository": "acme/web", "base_branch": "main", "prompt": "Add a health check.",
             "harness": "nvidia.fabric.claude", "model_provider": "anthropic",
             "model": "claude-opus-5-5", "reasoning_effort": "high", "time_limit_minutes": 60}'

neorc's manager answers on http://127.0.0.1:8420. The scheduler's secret, in
`examples/docker/test.env`, reads a run:

    secret=$(sed -n 's/^NEORC_CALLER_SCHEDULER_SECRET=//p' examples/docker/test.env)
    curl http://127.0.0.1:8420/neorc/runs/<run id> -H "Authorization: Bearer $secret"

The console's link "Open the run in neorc" opens the run in neorc's UI. Click "Sign in" there, and
sign in at the Keycloak of the tests as `ada`, with the password `ada`. Keycloak is part of the
tests alone. A deployment of neorc brings its own identity provider.

The console's My Runs, Queues and Tasks read neorc's manager over HTTP. Workers stays empty
([components/console/README.md](components/console/README.md)).

[docs/architecture/components.md](docs/architecture/components.md) describes the components, and
[docs/architecture/ports-and-adapters.md](docs/architecture/ports-and-adapters.md) the neorc
worker and the worker alone. [components/worker-neorc/README.md](components/worker-neorc/README.md)
lists what m3-factory needs of a neorc deployment.
