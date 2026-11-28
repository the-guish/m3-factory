# m3-factory
All rights reserved: see [LICENSE](LICENSE) and [docs/legal/licensing.md](docs/legal/licensing.md).
Contributions follow [CONTRIBUTING.md](CONTRIBUTING.md).

## Run it locally

The task queue, its PostgreSQL and a worker run in Docker Compose:

    deploy/compose/make-secrets.sh
    docker compose --project-directory deploy/compose up --build

An admin publishes a task, and the worker prints `task received` with its id:

    curl -X POST http://127.0.0.1:8080/tasks \
        -H "Authorization: Bearer $(cat deploy/compose/secrets/admin-token)" \
        -H 'Content-Type: application/json' \
        -d '{"inputs": {"kind": "example"}, "deadline": "2100-01-01T00:00:00Z"}'

The admin then claims the result, and acknowledges it with the task's id:

    curl -X POST 'http://127.0.0.1:8080/results/claim?wait=30' \
        -H "Authorization: Bearer $(cat deploy/compose/secrets/admin-token)"
    curl -X POST http://127.0.0.1:8080/results/<id>/ack \
        -H "Authorization: Bearer $(cat deploy/compose/secrets/admin-token)"

[docs/architecture/components.md](docs/architecture/components.md) describes the components and
the task queue's endpoints.
