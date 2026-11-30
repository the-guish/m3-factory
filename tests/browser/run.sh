#!/bin/sh
# A person's journey in the console, in a real browser: the person starts a code task on the
# "+ Code Task" screen, and the neorc worker runs it. The person finds the run in My Runs, opens
# it in neorc's UI, and signs in at Keycloak as ada. It runs the Compose project of the tests:
# neorc's manager and scheduler, Keycloak, the upload of the flows, the neorc worker and the
# console.
#
# The sign-in needs the two fixed addresses of examples/docker/neorc/oneberth.toml. The manager
# takes the host's port 8420, and Keycloak the port 8080. Both ports must be free.
#
#     tests/browser/run.sh
#
# It needs Docker with Compose, uv, and Playwright's Chromium:
#
#     uv sync && uv run playwright install chromium
#
# The script's arguments go to pytest, such as --headed or --tracing retain-on-failure. Variables
# change the run:
#
#     M3_CONSOLE_PORT      the host's port for the console, 28081 by default
#     M3_E2E_BUILD_ARGS    more arguments for `docker build`, such as --build-context
#     M3_E2E_NO_BUILD      1 to run the images already built, under their tags
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"

export M3_NEORC_PORT=8420 M3_KEYCLOAK_PORT=8080
export M3_CONSOLE_PORT="${M3_CONSOLE_PORT:-28081}"
console="http://127.0.0.1:$M3_CONSOLE_PORT"

compose() {
    docker compose --project-name m3-factory-browser --project-directory examples/docker \
        --env-file examples/docker/test.env "$@"
}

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
if [ "${M3_E2E_NO_BUILD:-}" != 1 ]; then
    # shellcheck disable=SC2086  # the extra arguments split on purpose
    docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f examples/docker/neorc/Dockerfile -t m3-neorc .
    # shellcheck disable=SC2086
    docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/worker/Dockerfile -t m3-worker .
    # shellcheck disable=SC2086
    docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/worker-neorc/Dockerfile \
        -t m3-worker-neorc .
    # shellcheck disable=SC2086
    docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/console/Dockerfile -t m3-console .
fi

step "start neorc's manager, scheduler and Keycloak, upload the flows, start the worker and console"
compose up --detach --no-build --wait

step 'a person starts a code task in the browser, the worker runs it, and ada sees it in neorc'
# The scheduler's secret reads runs: the test checks the run's end with it.
M3_NEORC_TOKEN=$(sed -n 's/^NEORC_CALLER_SCHEDULER_SECRET=//p' examples/docker/test.env) \
    M3_NEORC_URL="http://127.0.0.1:$M3_NEORC_PORT" \
    uv run pytest tests/browser/browser_journey.py --base-url "$console" "$@"
