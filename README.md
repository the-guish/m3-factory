# m3-factory
All rights reserved: see [LICENSE](LICENSE) and [docs/legal/licensing.md](docs/legal/licensing.md).
Contributions follow [CONTRIBUTING.md](CONTRIBUTING.md).

## Run it locally

neorc's manager and scheduler, the neorc worker and the console run in Docker Compose. The neorc
worker's image starts from the worker's, which Compose does not build:

    docker build -f components/worker/Dockerfile -t m3-worker .
    docker compose --project-directory deploy/compose up --build

The console serves on http://127.0.0.1:8081. Its "+ Code Task" offers the repositories, their
branches, the agents and their models of `deploy/compose/catalog.toml`, and starts a run of the
neorc flow `m3_code_task` on the manager. The neorc worker runs the run's one task, and prints
`task received` with the run's id: the worker there has the stand-in runner.

The console's API starts one the same way:

    curl -X POST http://127.0.0.1:8081/api/code-tasks \
        -H 'Content-Type: application/json' \
        -d '{"repository": "acme/web", "base_branch": "main", "prompt": "Add a health check.",
             "harness": "nvidia.fabric.claude", "model_provider": "anthropic",
             "model": "claude-opus-5-5", "reasoning_effort": "high", "time_limit_minutes": 60}'

neorc's manager answers on http://127.0.0.1:8420. The setup leaves a token per process in the
volume `neorc`; the scheduler's reads a run:

    docker compose --project-directory deploy/compose exec neorc-manager cat /data/tokens/scheduler
    curl http://127.0.0.1:8420/neorc/runs/<run id> -H "Authorization: Bearer <that token>"

The console's other screens show fixed data for now
([components/console/README.md](components/console/README.md)).

[docs/architecture/components.md](docs/architecture/components.md) describes the components, and
[docs/architecture/ports-and-adapters.md](docs/architecture/ports-and-adapters.md) the neorc
worker and the worker alone.
