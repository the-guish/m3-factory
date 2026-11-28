#!/bin/sh
# The journey of a task through the images: an admin publishes tasks, the worker receives them,
# and the admin claims their results. A person publishes one more through the console, and reads
# its result there. It runs four services of the local Compose project: the task queue, its
# PostgreSQL, the console, and a worker with the receipt runner (tests/e2e/compose.yaml).
#
#     tests/e2e/run.sh
#
# It needs Docker with Compose, and curl. Two variables change the run:
#
#     M3_QUEUE_PORT        the host's port for the task queue, 18080 by default
#     M3_CONSOLE_PORT      the host's port for the console, 18081 by default
#     M3_E2E_BUILD_ARGS    more arguments for `docker build`, such as --build-context
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"

export M3_QUEUE_PORT="${M3_QUEUE_PORT:-18080}"
export M3_CONSOLE_PORT="${M3_CONSOLE_PORT:-18081}"
console="http://127.0.0.1:$M3_CONSOLE_PORT"
export M3_FACTORY_WORKER_MAX_CONCURRENCY=2
url="http://127.0.0.1:$M3_QUEUE_PORT"

# The Compose project, with the worker of tests/e2e/compose.yaml: the receipt runner.
compose() {
    docker compose --project-name m3-factory-e2e --project-directory deploy/compose \
        --file deploy/compose/compose.yaml --file tests/e2e/compose.yaml "$@"
}

# The services of these journeys. The project's others serve an agent's task.
services='postgres task-queue worker console'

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
        compose logs --no-color 2>&1 | tail -n 60 || true
    fi
    compose down --volumes --timeout 10 >/dev/null 2>&1 || true
    if [ "$status" -eq 0 ]; then
        printf '\nPASS the journey of a task through the console, the task queue and the worker\n'
    fi
    exit "$status"
}
trap finish EXIT

# POST as a role. Prints the response's body, then its status on a last line.
post() {
    token=$1
    path=$2
    shift 2
    curl --silent --show-error --max-time 60 --request POST "$url$path" \
        --header "Authorization: Bearer $token" --write-out '\n%{http_code}' "$@"
}

status_of() {
    printf '%s\n' "$1" | tail -n 1
}

body_of() {
    printf '%s\n' "$1" | sed '$d'
}

publish() {
    answer=$(post "$admin" /tasks --header 'Content-Type: application/json' --data "$1")
    [ "$(status_of "$answer")" = 201 ] || fail "POST /tasks answered $answer"
    body_of "$answer" | sed -n 's/.*"id":"\([^"]*\)".*/\1/p'
}

# Claims one result, checks that it belongs to a published task and says "received", and
# acknowledges it.
claim_result() {
    answer=$(post "$admin" '/results/claim?wait=30')
    [ "$(status_of "$answer")" = 200 ] || fail "POST /results/claim answered $answer"
    body=$(body_of "$answer")
    task=$(printf '%s' "$body" | sed -n 's/.*"task_id":"\([^"]*\)".*/\1/p')
    case " $published " in
    *" $task "*) ;;
    *) fail "the result $body belongs to no published task" ;;
    esac
    case $body in
    *'"outcome":{"result":"received","error":null}'*) ;;
    *) fail "the result $body is not the worker's" ;;
    esac
    answer=$(post "$admin" "/results/$task/ack")
    [ "$(status_of "$answer")" = 204 ] || fail "POST /results/$task/ack answered $answer"
    printf 'result of %s: received, and acknowledged\n' "$task"
}

# Reads the task through the console until it is in the state given, up to 30 seconds, and
# checks that it holds the worker's result.
read_through_console() {
    tries=0
    while :; do
        answer=$(curl --silent --show-error --max-time 30 "$console/api/tasks/$1" \
            --write-out '\n%{http_code}')
        [ "$(status_of "$answer")" = 200 ] || fail "the console's GET /api/tasks/$1 answered $answer"
        case $(body_of "$answer") in
        *"\"state\":\"$2\""*) break ;;
        esac
        tries=$((tries + 1))
        [ "$tries" -lt 30 ] || fail "the task $1 is not $2 after 30 seconds: $answer"
        sleep 1
    done
    case $(body_of "$answer") in
    *'"outcome":{"result":"received","error":null}'*) ;;
    *) fail "the console read $answer, without the worker's result" ;;
    esac
    printf 'the console reads %s: %s, with the result received\n' "$1" "$2"
}

worker_received() {
    compose logs --no-color worker 2>&1 | grep -q "task received $1" ||
        fail "the worker printed no 'task received $1'"
    printf 'the worker printed: task received %s\n' "$1"
}

step 'build the images'
# shellcheck disable=SC2086  # the extra arguments split on purpose
docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/task-queue/Dockerfile -t m3-task-queue .
# shellcheck disable=SC2086
docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/worker/Dockerfile -t m3-worker .
# shellcheck disable=SC2086
docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/console/Dockerfile -t m3-console .

step 'start the task queue, its PostgreSQL, a worker and the console'
deploy/compose/make-secrets.sh
admin=$(cat deploy/compose/secrets/admin-token)
worker=$(cat deploy/compose/secrets/worker-token)
# shellcheck disable=SC2086  # the services split on purpose
compose up --detach --no-build --wait $services

step 'the spec is served'
curl --silent --show-error --fail "$url/openapi.json" | grep -q '"/tasks/claim"' ||
    fail 'GET /openapi.json holds no /tasks/claim'
printf 'GET /openapi.json: 200\n'

step 'each role has its endpoints alone'
answer=$(post "$worker" /results/claim)
[ "$(status_of "$answer")" = 403 ] || fail "a worker on /results/claim got $answer"
answer=$(post "$admin" /tasks/claim)
[ "$(status_of "$answer")" = 403 ] || fail "an admin on /tasks/claim got $answer"
answer=$(post 'a-token-nobody-holds' /tasks/claim)
[ "$(status_of "$answer")" = 401 ] || fail "an unknown token got $answer"
printf 'another role: 403, an unknown token: 401\n'

step 'three tasks go to the worker and come back'
published=''
for kind in code review note; do
    task=$(publish "{\"inputs\": {\"kind\": \"$kind\"}, \"deadline\": \"2100-01-01T00:00:00Z\"}")
    [ -n "$task" ] || fail 'POST /tasks returned no id'
    printf 'published %s\n' "$task"
    published="$published $task"
done
for task in $published; do
    claim_result
done
for task in $published; do
    worker_received "$task"
done
answer=$(post "$admin" /results/claim)
[ "$(status_of "$answer")" = 204 ] || fail "an acknowledged result came again: $answer"
printf 'an acknowledged result is handed over no more\n'

step 'a person publishes a task through the console, and reads its result there'
headers=$(curl --silent --show-error --fail --location --dump-header - --output /dev/null "$console/")
printf '%s' "$headers" | grep -qi '^content-security-policy: default-src .self.' ||
    fail "the console's UI came without its Content-Security-Policy"
printf 'GET /: the UI, under its Content-Security-Policy\n'
answer=$(curl --silent --show-error --max-time 30 --request POST "$console/api/tasks" \
    --header 'Content-Type: application/json' --write-out '\n%{http_code}' \
    --data '{"inputs": {"kind": "from the console", "nested": {"n": 1}}, "deadline": "2100-01-01T00:00:00Z"}')
[ "$(status_of "$answer")" = 201 ] || fail "the console's POST /api/tasks answered $answer"
task=$(body_of "$answer" | sed -n 's/.*"id":"\([^"]*\)".*/\1/p')
[ -n "$task" ] || fail 'the console returned no id'
printf 'published %s through the console\n' "$task"
published="$published $task"
read_through_console "$task" finished
claim_result
worker_received "$task"
read_through_console "$task" delivered
answer=$(curl --silent --show-error --max-time 30 "$console/api/tasks/claim" --write-out '\n%{http_code}')
[ "$(status_of "$answer")" = 404 ] || fail "the console read an id that is no UUID: $answer"
printf 'GET /api/tasks/claim: 404, since a task id is a UUID\n'

step 'a task outlives the task queue: PostgreSQL holds it'
compose stop worker >/dev/null 2>&1
stopped=$(docker inspect --format '{{.State.ExitCode}}' "$(compose ps --all --quiet worker)")
[ "$stopped" = 0 ] || fail "the stopped worker exited with $stopped"
printf 'the worker stopped with 0\n'
task=$(publish '{"inputs": {"kind": "kept"}, "deadline": "2100-01-01T00:00:00Z"}')
published="$published $task"
printf 'published %s, with no worker\n' "$task"
compose restart task-queue >/dev/null 2>&1
# shellcheck disable=SC2086
compose up --detach --no-build --wait $services >/dev/null 2>&1
printf 'restarted the task queue, and started the worker\n'
claim_result
worker_received "$task"
