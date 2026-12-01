#!/bin/sh
# A person's journey in the console, in a real browser: the person starts a code task on the
# "+ Code Task" screen, and the neorc worker runs it. The person finds the run in My Runs, opens
# it in neorc's UI, and signs in at Keycloak as ada. It runs the Compose project of
# examples/extensions, as its build.sh builds it: neorc's manager and scheduler, Keycloak, the
# upload of the flows, the code worker and the console. The browser calls the console as its
# caller m3-tests.
#
# The sign-in needs the two fixed addresses of examples/extensions/neorc/oneberth.toml. The
# manager takes the host's port 8420, and Keycloak the port 8080. Both ports must be free.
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
#     M3_SHELL_PORT        the host's port for oneberth's shell, 28000 by default
#     M3_E2E_BUILD_ARGS    more arguments for `docker build`, such as --platform linux/amd64
#     M3_E2E_NO_BUILD      1 to run the images already built, under their tags
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"

export M3_NEORC_PORT=8420 M3_KEYCLOAK_PORT=8080
export M3_CONSOLE_PORT="${M3_CONSOLE_PORT:-28081}"
export M3_SHELL_PORT="${M3_SHELL_PORT:-28000}"
console="http://127.0.0.1:$M3_CONSOLE_PORT"
extensions="$root/examples/extensions"

compose() {
    docker compose --project-name m3-factory-browser --project-directory "$extensions" \
        --env-file "$extensions/test.env" "$@"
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

step "build the images with examples/extensions/build.sh"
if [ "${M3_E2E_NO_BUILD:-}" != 1 ]; then
    M3_BUILD_ARGS="${M3_E2E_BUILD_ARGS:-}" "$extensions/build.sh"
fi

step "start neorc's manager, scheduler and Keycloak, upload the flows, start the worker and console"
compose up --detach --wait

step 'a person starts a code task in the browser, the worker runs it, and ada sees it in neorc'
# The scheduler's secret reads runs: the test checks the run's end with it. The console's caller
# m3-tests' secret goes to the console alone.
M3_NEORC_TOKEN=$(sed -n 's/^NEORC_CALLER_SCHEDULER_SECRET=//p' "$extensions/test.env") \
    M3_CONSOLE_CALLER_SECRET=$(sed -n 's/^M3_CONSOLE_CALLER_M3_TESTS_SECRET=//p' "$extensions/test.env") \
    M3_NEORC_URL="http://127.0.0.1:$M3_NEORC_PORT" \
    uv run pytest tests/browser/browser_journey.py --base-url "$console" "$@"
