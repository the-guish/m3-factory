#!/bin/sh
# The journey of the extensions' packs through the images: examples/extensions, with its pack
# acme, on the Compose project of the tests. scripts/extensions-compose.py writes the overlay:
# a worker per folder of workers/, the upload of every pack's flows, and the console with every
# pack's screens. Then, through the console's API:
#
# - acme's tools worker runs the executable of acme_word_count, and its result is the run's;
# - acme's coding worker runs acme_code_task on acme's runner, over the stand-in runner;
# - acme's runner refuses a short prompt, and the run fails with its reason;
# - the console starts no flow that a screen does not name;
#
# and in Chromium, a person counts the words of a text on the screen "Word count". The journey
# runs without Keycloak.
#
#     tests/extensions/run.sh
#
# It needs Docker with Compose, curl, Python 3.11 or later, uv, and Playwright's Chromium:
#
#     uv sync && uv run playwright install chromium
#
# The script's arguments go to pytest. Variables change the run:
#
#     M3_NEORC_PORT        the host's port for neorc's manager, 38420 by default
#     M3_CONSOLE_PORT      the host's port for the console, 38081 by default
#     M3_KEYCLOAK_PORT     the host's port for Keycloak, 38080 by default
#     M3_E2E_BUILD_ARGS    more arguments for `docker build`, such as --build-context
#     M3_E2E_NO_BUILD      1 to run the images already built, under their tags
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"

export M3_NEORC_PORT="${M3_NEORC_PORT:-38420}"
export M3_CONSOLE_PORT="${M3_CONSOLE_PORT:-38081}"
export M3_KEYCLOAK_PORT="${M3_KEYCLOAK_PORT:-38080}"
console="http://127.0.0.1:$M3_CONSOLE_PORT"
manager="http://127.0.0.1:$M3_NEORC_PORT"
extensions="$root/examples/extensions"

compose() {
    docker compose --project-name m3-factory-extensions --project-directory examples/docker \
        -f examples/docker/compose.yaml -f "$extensions/.generated/compose.yaml" \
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
    if [ "$status" -ne 0 ] && [ -f "$extensions/.generated/compose.yaml" ]; then
        step 'the services said'
        compose logs --no-color 2>&1 | tail -n 80 || true
    fi
    if [ -f "$extensions/.generated/compose.yaml" ]; then
        compose down --volumes --timeout 10 >/dev/null 2>&1 || true
    fi
    if [ "$status" -eq 0 ]; then
        printf '\nPASS the journey of the extensions through the console, neorc and their workers\n'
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

# The console's POST /api/flows/<flow>/runs with these inputs. Prints the body, then the status.
start_run() {
    curl --silent --show-error --max-time 30 --request POST "$console/api/flows/$1/runs" \
        --header 'Content-Type: application/json' --write-out '\n%{http_code}' \
        --data "{\"inputs\": $2}"
}

# Starts a run through the console, and prints its id.
started() {
    answer=$(start_run "$1" "$2")
    [ "$(status_of "$answer")" = 201 ] || fail "the console's POST /api/flows/$1/runs answered $answer"
    body_of "$answer" | sed -n 's/.*"run_id":"\([^"]*\)".*/\1/p'
}

# Reads the run with the scheduler's secret until it has ended, up to 60 seconds, and prints it.
ended() {
    tries=0
    while :; do
        answer=$(curl --silent --show-error --max-time 30 "$manager/neorc/runs/$1" \
            --header "Authorization: Bearer $scheduler" --write-out '\n%{http_code}')
        [ "$(status_of "$answer")" = 200 ] || fail "GET /neorc/runs/$1 answered $answer"
        case $(body_of "$answer") in
        *'"status":"active"'* | *'"status":"pending"'*) ;;
        *) break ;;
        esac
        tries=$((tries + 1))
        [ "$tries" -lt 60 ] || fail "the run $1 has not ended after 60 seconds: $answer"
        sleep 1
    done
    body_of "$answer"
}

# The error of the run's one task.
task_error() {
    curl --silent --show-error --max-time 30 "$manager/neorc/runs/$1/tasks" \
        --header "Authorization: Bearer $scheduler"
}

step 'write the overlay of the packs'
python3 scripts/extensions-compose.py "$extensions"

step 'build the images'
if [ "${M3_E2E_NO_BUILD:-}" != 1 ]; then
    # shellcheck disable=SC2086  # the extra arguments split on purpose
    docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f examples/docker/neorc/Dockerfile -t m3-neorc .
    # shellcheck disable=SC2086
    docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f components/worker/Dockerfile -t m3-worker .
    # The neorc worker, the basic worker, the console with the packs' screens, and each
    # pack's workers, in the order of their base images.
    compose build --quiet
fi

# The scheduler's secret reads flows and runs: the journey checks the manager's side with it.
scheduler=$(sed -n 's/^NEORC_CALLER_SCHEDULER_SECRET=//p' examples/docker/test.env)
[ -n "$scheduler" ] || fail "examples/docker/test.env holds no scheduler's secret"

step "start neorc, upload every pack's flows, start the workers and the console"
compose up --detach --no-build --wait --scale keycloak=0
printf 'the services are up, and the uploads of the flows ended\n'

step "the manager holds acme's flows, on acme's queues"
for flow in acme_word_count:acme-tools acme_code_task:acme-coder; do
    answer=$(curl --silent --show-error "$manager/neorc/flows/${flow%%:*}" \
        --header "Authorization: Bearer $scheduler" --write-out '\n%{http_code}')
    [ "$(status_of "$answer")" = 200 ] || fail "GET /neorc/flows/${flow%%:*} answered $answer"
    case $(body_of "$answer") in
    *"\"${flow##*:}\""*) ;;
    *) fail "the flow ${flow%%:*} names no queue ${flow##*:}: $answer" ;;
    esac
    printf 'the flow %s, on the queue %s\n' "${flow%%:*}" "${flow##*:}"
done

step "the console lists acme's screens, and serves their modules"
screens=$(curl --silent --show-error --fail "$console/api/extensions")
for screen in word-count quick-fix; do
    case $screens in
    *"\"id\":\"$screen\""*) ;;
    *) fail "the console lists no screen $screen: $screens" ;;
    esac
    curl --silent --show-error --fail --output /dev/null "$console/extensions/acme/$screen.js" ||
        fail "the console serves no acme/$screen.js"
done
printf 'GET /api/extensions: word-count, quick-fix; their modules: 200\n'

step 'the console starts no flow that a screen does not name'
answer=$(start_run m3_code_task '{}')
[ "$(status_of "$answer")" = 404 ] || fail "m3_code_task through a screen's route got $answer"
printf 'POST /api/flows/m3_code_task/runs: 404\n'

step "acme's tools worker counts the words, with its executable"
run=$(started acme_word_count '{"text": "one two three\nfour"}')
printf 'the console started the run %s\n' "$run"
answer=$(ended "$run")
case $answer in
*'"status":"succeeded"'*'"output":{"words":4,"lines":2}'* | *'"output":{"words":4,"lines":2}'*'"status":"succeeded"'*) ;;
*) fail "the run $run did not count four words: $answer" ;;
esac
printf 'the run %s succeeded, with {"words": 4, "lines": 2}\n' "$run"

step "acme's coding worker runs a code task on acme's runner"
deadline=$(date -u -d '+30 minutes' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v+30M +%Y-%m-%dT%H:%M:%SZ)
code_task() {
    printf '{"repository": "acme/web", "base_branch": "main", "prompt": "%s", "deadline": {"$datetime": "%s"}}' \
        "$1" "$deadline"
}
run=$(started acme_code_task "$(code_task 'Fix the typo in the README.')")
answer=$(ended "$run")
case $answer in
*'"status":"succeeded"'*) ;;
*) fail "the run $run did not succeed: $answer" ;;
esac
case $answer in
*'"output":{"checked_by":"acme","run":"received"}'*) ;;
*) fail "the run $run holds no output of acme's runner: $answer" ;;
esac
compose logs --no-color ext-acme-coder 2>&1 | grep -q "task received $run" ||
    fail "acme's coding worker printed no 'task received $run'"
printf 'the run %s succeeded, with {"checked_by": "acme", "run": "received"}\n' "$run"

step "acme's runner refuses a short prompt"
run=$(started acme_code_task "$(code_task 'Fix it')")
answer=$(ended "$run")
case $answer in
*'"status":"failed"'*) ;;
*) fail "the run $run did not fail: $answer" ;;
esac
task_error "$run" | grep -q 'acme asks for 3 words at least' ||
    fail "the run $run failed without acme's reason: $(task_error "$run")"
printf 'the run %s failed: prompt: acme asks for 3 words at least\n' "$run"

step 'a person counts the words of a text on the screen "Word count", in Chromium'
M3_NEORC_TOKEN=$scheduler M3_NEORC_URL=$manager \
    uv run pytest tests/extensions/browser_extensions.py --base-url "$console" "$@"
