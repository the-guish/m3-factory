#!/bin/sh
# A person's journey in the console, in a real browser: the person submits a task on the Submit
# task screen, and sees its result on the task's page. It runs four services of the local
# Compose project: the task queue, its PostgreSQL, the console, and a worker with the receipt
# runner (tests/e2e/compose.yaml).
#
#     tests/browser/run.sh
#
# It needs Docker with Compose, uv, and Playwright's Chromium:
#
#     uv sync && uv run playwright install chromium
#
# The script's arguments go to pytest, such as --headed or --tracing retain-on-failure. Three
# variables change the run:
#
#     M3_QUEUE_PORT        the host's port for the task queue, 28080 by default
#     M3_CONSOLE_PORT      the host's port for the console, 28081 by default
#     M3_E2E_BUILD_ARGS    more arguments for `docker build`, such as --build-context
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"

export M3_QUEUE_PORT="${M3_QUEUE_PORT:-28080}"
export M3_CONSOLE_PORT="${M3_CONSOLE_PORT:-28081}"
console="http://127.0.0.1:$M3_CONSOLE_PORT"

# The Compose project, with the worker of tests/e2e/compose.yaml: the receipt runner.
compose() {
    docker compose --project-name m3-factory-browser --project-directory deploy/compose \
        --file deploy/compose/compose.yaml --file tests/e2e/compose.yaml "$@"
}

# The services of these journeys. The project's others serve an agent's task.
services='postgres task-queue worker console'

step() {
    printf '\n== %s\n' "$1"
}

finish() {
    status=$?
    if [ "$status" -ne 0 ]; then
        step 'the services said'
        compose logs --no-color 2>&1 | tail -n 60 || true
    fi
    compose down --volumes --timeout 10 >/dev/null 2>&1 || true
    if [ "$status" -eq 0 ]; then
        printf '\nPASS the journey of a person in the console, in a browser\n'
    fi
    exit "$status"
}
trap finish EXIT

step 'build the images'
# shellcheck disable=SC2086  # the extra arguments split on purpose
docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/task-queue/Dockerfile -t m3-task-queue .
# shellcheck disable=SC2086
docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/worker/Dockerfile -t m3-worker .
# shellcheck disable=SC2086
docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/console/Dockerfile -t m3-console .

step 'start the task queue, its PostgreSQL, a worker and the console'
deploy/compose/make-secrets.sh
# shellcheck disable=SC2086  # the services split on purpose
compose up --detach --no-build --wait $services

step 'a person submits a task in the browser, and sees its result'
uv run pytest tests/browser/browser_journey.py --base-url "$console" "$@"
