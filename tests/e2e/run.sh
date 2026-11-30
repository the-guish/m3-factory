#!/bin/sh
# The journey of a code task through the images: a person starts one with the console's
# "+ Code Task", the console starts a run of the neorc flow m3_code_task on neorc's manager,
# and the neorc worker runs the run's one task. My Runs then lists the run. It runs the Compose
# project of the tests: neorc's manager and scheduler, the upload of the flows, the neorc worker
# with the receipt runner, and the console. The journey runs without Keycloak: neorc's callers
# need no identity provider.
#
#     tests/e2e/run.sh
#
# It needs Docker with Compose, and curl. Variables change the run:
#
#     M3_NEORC_PORT        the host's port for neorc's manager, 18420 by default
#     M3_CONSOLE_PORT      the host's port for the console, 18081 by default
#     M3_KEYCLOAK_PORT     the host's port for Keycloak, 18080 by default
#     M3_E2E_BUILD_ARGS    more arguments for `docker build`, such as --build-context
#     M3_E2E_NO_BUILD      1 to run the images already built, under their tags
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"

export M3_NEORC_PORT="${M3_NEORC_PORT:-18420}"
export M3_CONSOLE_PORT="${M3_CONSOLE_PORT:-18081}"
export M3_KEYCLOAK_PORT="${M3_KEYCLOAK_PORT:-18080}"
console="http://127.0.0.1:$M3_CONSOLE_PORT"
manager="http://127.0.0.1:$M3_NEORC_PORT"

compose() {
    docker compose --project-name m3-factory-e2e --project-directory examples/docker \
        --env-file examples/docker/test.env "$@"
}

step() {
    printf '\n== %s\n' "$1"
}

fail() {
    printf 'FAIL %s\n' "$1" >&2
    exit 1
}

finish() {
    status=$?
    if [ "$status" -ne 0 ]; then
        step 'the services said'
        compose logs --no-color 2>&1 | tail -n 80 || true
    fi
    compose down --volumes --timeout 10 >/dev/null 2>&1 || true
    if [ "$status" -eq 0 ]; then
        printf '\nPASS the journey of a code task through the console, neorc and the worker\n'
    fi
    exit "$status"
}
trap finish EXIT

status_of() {
    printf '%s\n' "$1" | tail -n 1
}

body_of() {
    printf '%s\n' "$1" | sed '$d'
}

# The console's POST /api/code-tasks with this body. Prints the body, then the status.
code_task() {
    curl --silent --show-error --max-time 30 --request POST "$console/api/code-tasks" \
        --header 'Content-Type: application/json' --write-out '\n%{http_code}' --data "$1"
}

CODE_TASK='{"repository": "acme/web", "base_branch": "release/1.x",
    "prompt": "Add a health endpoint at /healthz, with a test.",
    "harness": "nvidia.fabric.claude", "model_provider": "anthropic",
    "model": "claude-opus-5-5", "reasoning_effort": "high", "time_limit_minutes": 60}'

# Starts a code task through the console, and prints the run's id.
start_code_task() {
    answer=$(code_task "$CODE_TASK")
    [ "$(status_of "$answer")" = 201 ] || fail "the console's POST /api/code-tasks answered $answer"
    body_of "$answer" | sed -n 's/.*"run_id":"\([^"]*\)".*/\1/p'
}

# Reads the run with the scheduler's secret until it has succeeded, up to 60 seconds, and checks
# that its output is the receipt runner's result.
run_succeeds() {
    tries=0
    while :; do
        answer=$(curl --silent --show-error --max-time 30 "$manager/neorc/runs/$1" \
            --header "Authorization: Bearer $scheduler" --write-out '\n%{http_code}')
        [ "$(status_of "$answer")" = 200 ] || fail "GET /neorc/runs/$1 answered $answer"
        case $(body_of "$answer") in
        *'"status":"succeeded"'*) break ;;
        *'"status":"failed"'* | *'"status":"cancelled"'*) fail "the run $1 ended: $answer" ;;
        esac
        tries=$((tries + 1))
        [ "$tries" -lt 60 ] || fail "the run $1 has not succeeded after 60 seconds: $answer"
        sleep 1
    done
    case $(body_of "$answer") in
    *'"output":"received"'*) ;;
    *) fail "the run $1 holds no output of the worker: $answer" ;;
    esac
    printf 'the run %s succeeded, with the output "received"\n' "$1"
}

worker_received() {
    compose logs --no-color worker 2>&1 | grep -q "task received $1" ||
        fail "the worker printed no 'task received $1'"
    printf 'the worker printed: task received %s\n' "$1"
}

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

# The scheduler's secret reads flows and runs: the journey checks the manager's side with it.
scheduler=$(sed -n 's/^NEORC_CALLER_SCHEDULER_SECRET=//p' examples/docker/test.env)
[ -n "$scheduler" ] || fail "examples/docker/test.env holds no scheduler's secret"

step "start neorc's manager and scheduler, upload the flows, start the neorc worker and the console"
compose up --detach --no-build --wait --scale keycloak=0
printf 'the services are up, and the upload of the flows ended\n'

step "the manager holds the flow, and answers a known secret alone"
answer=$(curl --silent --show-error "$manager/neorc/flows/m3_code_task" \
    --header "Authorization: Bearer $scheduler" --write-out '\n%{http_code}')
[ "$(status_of "$answer")" = 200 ] || fail "GET /neorc/flows/m3_code_task answered $answer"
case $(body_of "$answer") in
*'"m3-code"'*) ;;
*) fail "the flow names no queue m3-code: $answer" ;;
esac
answer=$(curl --silent --output /dev/null --write-out '%{http_code}' \
    "$manager/neorc/flows/m3_code_task" --header 'Authorization: Bearer a-secret-nobody-holds')
[ "$answer" = 401 ] || fail "an unknown secret got $answer"
printf 'the flow m3_code_task, on the queue m3-code; an unknown secret: 401\n'

step "the console offers its lists, and refuses a value off them"
headers=$(curl --silent --show-error --fail --location --dump-header - --output /dev/null "$console/")
printf '%s' "$headers" | grep -qi '^content-security-policy: default-src .self.' ||
    fail "the console's UI came without its Content-Security-Policy"
curl --silent --show-error --fail "$console/api/code-task/options" | grep -q '"acme/web"' ||
    fail "the console's lists hold no acme/web"
answer=$(code_task "$(printf '%s' "$CODE_TASK" | sed 's/release\/1.x/develop/')")
[ "$(status_of "$answer")" = 422 ] || fail "a branch off the list got $answer"
printf 'GET /api/code-task/options: the catalog; a branch off the list: 422\n'

step 'a person starts a code task through the console, and the worker runs it'
run=$(start_code_task)
[ -n "$run" ] || fail 'the console returned no run'
printf 'the console started the run %s\n' "$run"
run_succeeds "$run"
worker_received "$run"

step "My Runs lists the run, under the starter that neorc's manager records"
# Nobody signs in to this console: its caller m3-console started the run, and stands for whoever
# asks.
answer=$(curl --silent --show-error --fail --max-time 30 "$manager/neorc/runs/$run" \
    --header "Authorization: Bearer $scheduler")
case $answer in
*'"started_by":{"kind":"service","id":"m3-console"'*) ;;
*) fail "the manager records another starter of the run $run: $answer" ;;
esac
listed=$(curl --silent --show-error --fail --max-time 30 "$console/api/my-runs")
case $listed in
*'"starter":{"kind":"service","id":"m3-console"}'*"\"id\":\"$run\""*'"status":"succeeded"'*) ;;
*) fail "GET /api/my-runs lists no succeeded run $run of m3-console: $listed" ;;
esac
active=$(curl --silent --show-error --fail --max-time 30 "$console/api/my-runs?status=active")
case $active in
*"\"id\":\"$run\""*) fail "GET /api/my-runs?status=active lists the ended run $run: $active" ;;
esac
printf 'GET /api/my-runs: the run %s, succeeded, started by m3-console\n' "$run"

step "a run outlives the manager's restart: its database holds it"
compose stop worker >/dev/null 2>&1
stopped=$(docker inspect --format '{{.State.ExitCode}}' "$(compose ps --all --quiet worker)")
[ "$stopped" = 0 ] || fail "the stopped worker exited with $stopped"
printf 'the worker stopped with 0\n'
run=$(start_code_task)
printf 'the console started the run %s, with no worker\n' "$run"
compose restart neorc-manager >/dev/null 2>&1
compose up --detach --no-build --wait --scale keycloak=0 >/dev/null 2>&1
printf "restarted the manager, and started the worker\n"
run_succeeds "$run"
worker_received "$run"
