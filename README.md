# m3-factory
All rights reserved: see [LICENSE](LICENSE) and [docs/legal/licensing.md](docs/legal/licensing.md).
Contributions follow [CONTRIBUTING.md](CONTRIBUTING.md).

## Run it locally

Every component runs in Docker Compose: the task queue, its PostgreSQL, the console, and a
worker that runs an agent's tasks in an OpenShell sandbox, behind `cred-proxy`.

    deploy/compose/make-secrets.sh
    deploy/compose/make-certs.sh
    M3_REPOSITORIES=owner/name deploy/compose/make-sandbox.sh
    docker compose --project-directory deploy/compose up --build

- `make-secrets.sh` makes the tokens and the database's password. `make-certs.sh` makes a local
  CA with the certificates of `cred-proxy` and `cred-authz`.
- `make-sandbox.sh` builds the sandbox image, and writes the worker's settings for the
  repositories of `M3_REPOSITORIES`. Run it again after a change to the image.
- `cred-authz` reads its keys from `deploy/compose/secrets/keys/`, one file each:
  `anthropic-api-key`, `openai-api-key` and `github-app-private-key`. `M3_GITHUB_APP_ID` holds the
  GitHub App's id, in `deploy/compose/.env`.
- The OpenShell gateway mounts the Docker socket, and starts each sandbox as a container of this
  host. `cred-proxy` and the gateway answer on the host's loopback, where a sandbox reaches them.

The task queue, its PostgreSQL, the console and a worker run alone too, with the `receipt` runner
in the place of an agent:

    deploy/compose/make-secrets.sh
    docker compose --project-directory deploy/compose \
        --file deploy/compose/compose.yaml --file tests/e2e/compose.yaml \
        up --build postgres task-queue worker console

An admin publishes a task, and that worker prints `task received` with its id:

    curl -X POST http://127.0.0.1:8080/tasks \
        -H "Authorization: Bearer $(cat deploy/compose/secrets/admin-token)" \
        -H 'Content-Type: application/json' \
        -d '{"inputs": {"kind": "example"}, "deadline": "2100-01-01T00:00:00Z"}'

The admin then claims the result, and acknowledges it with the task's id:

    curl -X POST 'http://127.0.0.1:8080/results/claim?wait=30' \
        -H "Authorization: Bearer $(cat deploy/compose/secrets/admin-token)"
    curl -X POST http://127.0.0.1:8080/results/<id>/ack \
        -H "Authorization: Bearer $(cat deploy/compose/secrets/admin-token)"

The console serves on http://127.0.0.1:8081, and publishes tasks with the admin's token. Its
other screens show fixed data for now ([components/console/README.md](components/console/README.md)).

[docs/architecture/components.md](docs/architecture/components.md) describes the components and
the task queue's endpoints.
