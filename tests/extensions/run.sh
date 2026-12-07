#!/bin/sh
# The journey of the extensions' packs through the images: examples/extensions, with its packs
# sec-triage and multi-review. Its build.sh builds every image, as a deployment would, and its
# compose.yaml runs them: the code worker with the packs' runners, the functions worker with the
# packs' functions, the upload of every flow, and the console with the packs' screens. The
# runners ask the stand-in agent. Then, through the console's API:
#
# - a pull request that touches security is triaged, and reviewed by sec-review-deep, on Fable;
# - any other is reviewed by sec-review, on Opus;
# - three reviewers review a pull request in parallel, and their findings merge into groups,
#   graded by majority vote; the report then waits on an external queue until it is acknowledged;
# - the one code worker runs the three reviews at once: their tasks overlap;
# - the run's output is the report, which the pack's function wrote on the functions worker;
# - a run that the caller starts for a person is that person's at neorc, and in My Runs;
# - My Queue lists the report that waits on review-ack, on multi-review's screen ack, and the
#   console completes it for a person, once;
# - a runner the code worker does not offer fails the task;
# - the console starts no flow that a screen does not name;
#
# and in Chromium, a person triages a pull request on the screen "Security triage", and edits
# the reviewers of a review on the screen "Review with report". The journey runs without
# Keycloak.
#
#     tests/extensions/run.sh
#
# It needs Docker with Compose, curl, uv, and Playwright's Chromium:
#
#     uv sync && uv run playwright install chromium
#
# The script's arguments go to pytest. Variables change the run:
#
#     M3_NEORC_PORT        the host's port for neorc's manager, 38420 by default
#     M3_CONSOLE_PORT      the host's port for the console, 38081 by default
#     M3_KEYCLOAK_PORT     the host's port for Keycloak, 38080 by default
#     M3_SHELL_PORT        the host's port for oneberth's shell, 38000 by default
#     M3_BUILD_ARGS        more arguments for `docker build`, as build.sh reads them
#     M3_E2E_NO_BUILD      1 to run the images already built, under their tags
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"

export M3_NEORC_PORT="${M3_NEORC_PORT:-38420}"
export M3_CONSOLE_PORT="${M3_CONSOLE_PORT:-38081}"
export M3_KEYCLOAK_PORT="${M3_KEYCLOAK_PORT:-38080}"
export M3_SHELL_PORT="${M3_SHELL_PORT:-38000}"
# Each stand-in reviewer takes 2 seconds, so the journey sees whether the reviews overlap.
export STAND_IN_REVIEW_SECONDS=2
console="http://127.0.0.1:$M3_CONSOLE_PORT"
manager="http://127.0.0.1:$M3_NEORC_PORT"
extensions="$root/examples/extensions"

compose() {
    docker compose --project-name m3-factory-extensions --project-directory "$extensions" \
        --env-file "$extensions/test.env" "$@"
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

# The console's POST /api/flows/<flow>/runs with these inputs, for the person that a third
# argument names: the caller m3-tests then calls for that user, with oneberth-access's header.
# Prints the body, then the status.
start_run() {
    curl --silent --show-error --max-time 30 --request POST "$console/api/flows/$1/runs" \
        --header "Authorization: Bearer $caller" ${3:+--header} ${3:+"Oneberth-User: $3"} \
        --header 'Content-Type: application/json' --write-out '\n%{http_code}' \
        --data "{\"inputs\": $2}"
}

# The console's GET /api/my-runs, as the caller m3-tests, or for the person that an argument names.
my_runs() {
    curl --silent --show-error --fail --max-time 30 "$console/api/my-runs" \
        --header "Authorization: Bearer $caller" ${1:+--header} ${1:+"Oneberth-User: $1"}
}

# Starts a run through the console, for the person of a third argument, and prints its id.
started() {
    answer=$(start_run "$1" "$2" "${3:-}")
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

# The id of the run's task in the console's My Queue, once it waits there, up to 60 seconds, as
# the console's caller m3-tests. Fails unless the task opens on multi-review's screen ack, and its
# review holds the group G1.
waiting_acknowledgement() {
    tries=0
    while :; do
        task=$(curl --silent --show-error --fail --max-time 30 "$console/api/my-queue" \
            --header "Authorization: Bearer $caller" |
            python3 -I -c 'import json, sys
listed = json.load(sys.stdin)
assert listed["queues"] == [
    {"name": "review-ack", "declared": True},
    {"name": "review-triage", "declared": True},
], listed["queues"]
for t in listed["tasks"]:
    if t["run_id"] == sys.argv[1]:
        assert t["screen_url"] == "#/x/multi-review/ack?task=" + t["id"], t
        assert "/ui/#/queues/review-ack?window=1y&task=" in t["task_url"], t
        print(t["id"])' "$1") || fail "My Queue lists the task of the run $1 without its screen"
        [ -z "$task" ] || break
        tries=$((tries + 1))
        [ "$tries" -lt 60 ] || fail "My Queue lists no task of the run $1"
        sleep 1
    done
    printf '%s\n' "$task"
}

# Completes the task of the first argument with the result of the second, through the console, as
# its caller m3-tests for the person ada-of-the-journey, as the screen ack does. Prints the status.
complete() {
    curl --silent --show-error --max-time 30 --request POST "$console/api/tasks/$1/complete" \
        --header "Authorization: Bearer $caller" --header "Oneberth-User: ada-of-the-journey" \
        --header 'Content-Type: application/json' \
        --output /dev/null --write-out '%{http_code}' --data "{\"result\": $2}"
}

# Fails unless the reviews of the sub-flow multi_review of the run overlap: the code worker
# started every review before it finished any.
reviews_overlap() {
    runs=$(curl --silent --show-error --fail --max-time 30 "$manager/neorc/runs/$1/sub-runs" \
        --header "Authorization: Bearer $scheduler") || return 1
    ids=$(printf '%s' "$runs" | python3 -I -c 'import json, sys
runs = json.load(sys.stdin)["runs"]
print(*(r["id"] for r in runs if r["flow"] == "multi_review"), sep="\n")') || return 1
    for review in $ids; do
        tasks=$(curl --silent --show-error --fail --max-time 30 "$manager/neorc/runs/$review/tasks" \
            --header "Authorization: Bearer $scheduler") || return 1
        printf '%s' "$tasks" | python3 -I -c 'import json, sys
tasks = json.load(sys.stdin)["tasks"]
reviews = [t for t in tasks if t["address"]["step"] == "review" and t["finished_at"]]
assert len(reviews) == 3, [(t["address"], t["status"]) for t in tasks]
last_start = max(t["started_at"] for t in reviews)
first_end = min(t["finished_at"] for t in reviews)
assert last_start < first_end, [(t["started_at"], t["finished_at"]) for t in reviews]
print(last_start, first_end)' || return 1
    done
}

# The error of the run's one task.
task_error() {
    curl --silent --show-error --max-time 30 "$manager/neorc/runs/$1/tasks" \
        --header "Authorization: Bearer $scheduler"
}

step "build every image with the packs' build.sh"
if [ "${M3_E2E_NO_BUILD:-}" != 1 ]; then
    "$extensions/build.sh"
fi

# The scheduler's secret reads flows and runs: the journey checks the manager's side with it.
scheduler=$(sed -n 's/^NEORC_CALLER_SCHEDULER_SECRET=//p' "$extensions/test.env")
[ -n "$scheduler" ] || fail "examples/extensions/test.env holds no scheduler's secret"
# The console's caller m3-tests: the journey calls the console's API with its secret, as
# examples/extensions/console/oneberth.toml names it. Nobody signs in at Keycloak here.
caller=$(sed -n 's/^M3_CONSOLE_CALLER_M3_TESTS_SECRET=//p' "$extensions/test.env")
[ -n "$caller" ] || fail "examples/extensions/test.env holds no secret of the console's caller m3-tests"

step "start neorc, upload every pack's flows, start the workers and the console"
compose up --detach --wait --scale keycloak=0
printf 'the services are up, and the uploads of the flows ended\n'

step "the manager holds sec_triage, on the code worker's queue and the functions worker's"
answer=$(curl --silent --show-error "$manager/neorc/flows/sec_triage" \
    --header "Authorization: Bearer $scheduler" --write-out '\n%{http_code}')
[ "$(status_of "$answer")" = 200 ] || fail "GET /neorc/flows/sec_triage answered $answer"
for queue in m3-code m3-functions; do
    case $(body_of "$answer") in
    *"\"$queue\""*) ;;
    *) fail "the flow sec_triage names no queue $queue: $answer" ;;
    esac
done
printf 'the flow sec_triage, on the queues m3-code and m3-functions\n'

step "the console lists sec-triage's screen, and serves its module"
screens=$(curl --silent --show-error --fail --header "Authorization: Bearer $caller" \
    "$console/api/extensions")
case $screens in
*'"id":"triage"'*'"flows":["sec_triage"]'*) ;;
*) fail "the console lists no screen triage of sec_triage: $screens" ;;
esac
curl --silent --show-error --fail --output /dev/null "$console/extensions/sec-triage/triage.js" ||
    fail "the console serves no sec-triage/triage.js"
printf 'GET /api/extensions: triage, of sec_triage; its module: 200\n'

step 'the console answers nobody who has not signed in'
status=$(curl --silent --output /dev/null --write-out '%{http_code}' "$console/api/queues")
[ "$status" = 401 ] || fail "GET /api/queues without a session or a secret answered $status"
printf 'GET /api/queues, with no session and no secret: 401\n'

step 'the console starts no flow that a screen does not name'
answer=$(start_run m3_code_task '{}')
[ "$(status_of "$answer")" = 404 ] || fail "m3_code_task through a screen's route got $answer"
printf 'POST /api/flows/m3_code_task/runs: 404\n'

deadline=$(date -u -d '+30 minutes' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v+30M +%Y-%m-%dT%H:%M:%SZ)
triage() {
    printf '{"pull_request": "%s", "deadline": {"$datetime": "%s"}, "triage_runner": "%s"}' \
        "$1" "$deadline" "${2:-sec-triage}"
}

step 'a pull request that touches security gets the deep review, on Fable'
run=$(started sec_triage "$(triage https://github.com/example/web/pull/7)")
printf 'the console started the run %s\n' "$run"
answer=$(ended "$run")
for expected in '"status":"succeeded"' '"touches_security":true' \
    '"reviewed_by":{"model":"claude-fable-5-2","effort":"xhigh"}' '"verdict":"block"' \
    'Session token compared in variable time'; do
    case $answer in
    *"$expected"*) ;;
    *) fail "the run $run holds no $expected: $answer" ;;
    esac
done
printf 'the run %s succeeded: touches security, reviewed by claude-fable-5-2 at xhigh, block\n' "$run"

step 'any other pull request gets the review on Opus'
run=$(started sec_triage "$(triage https://github.com/example/web/pull/8)")
answer=$(ended "$run")
for expected in '"status":"succeeded"' '"touches_security":false' \
    '"reviewed_by":{"model":"claude-opus-5-5","effort":"medium"}' '"verdict":"no_issues"'; do
    case $answer in
    *"$expected"*) ;;
    *) fail "the run $run holds no $expected: $answer" ;;
    esac
done
printf 'the run %s succeeded: touches nothing, reviewed by claude-opus-5-5 at medium\n' "$run"

step "the console reads neorc's queues and the run's tasks, over HTTP"
queues=$(curl --silent --show-error --fail --header "Authorization: Bearer $caller" \
    "$console/api/queues")
for queue in m3-code m3-functions; do
    case $queues in
    *"\"name\":\"$queue\""*) ;;
    *) fail "GET /api/queues lists no queue $queue: $queues" ;;
    esac
done
listed=$(curl --silent --show-error --fail --header "Authorization: Bearer $caller" \
    "$console/api/tasks")
task=$(printf '%s\n' "$listed" |
    sed -n "s/.*\"id\":\"\([^\"]*\)\",\"run_id\":\"$run\".*/\1/p")
[ -n "$task" ] || fail "GET /api/tasks lists no task of the run $run: $listed"
answer=$(curl --silent --show-error --fail --header "Authorization: Bearer $caller" \
    "$console/api/tasks/$task")
for expected in "\"run_id\":\"$run\"" '"status":"succeeded"' \
    'https://github.com/example/web/pull/8'; do
    case $answer in
    *"$expected"*) ;;
    *) fail "GET /api/tasks/$task holds no $expected: $answer" ;;
    esac
done
printf 'GET /api/queues: m3-code, m3-functions; GET /api/tasks/%s: succeeded, with its inputs\n' \
    "$task"

step "a person's run is theirs at neorc, and in My Runs"
# The caller m3-tests calls for a person, as the console does for the person signed in.
person=ada-of-the-journey
theirs=$(started sec_triage "$(triage https://github.com/example/web/pull/8)" "$person")
answer=$(ended "$theirs")
case $answer in
*"\"started_by\":{\"kind\":\"user\",\"id\":\"$person\""*) ;;
*) fail "the manager records another starter of the run $theirs: $answer" ;;
esac
listed=$(my_runs "$person")
case $listed in
*"\"starter\":{\"kind\":\"user\",\"id\":\"$person\"}"*"\"id\":\"$theirs\""*) ;;
*) fail "GET /api/my-runs of $person lists no run $theirs: $listed" ;;
esac
case $listed in
*"\"id\":\"$run\""*) fail "GET /api/my-runs of $person lists the run $run of m3-tests: $listed" ;;
esac
# The caller alone is no person: its runs are those that the console started as m3-console.
listed=$(my_runs)
case $listed in
*'"starter":{"kind":"service","id":"m3-console"}'*"\"id\":\"$run\""*) ;;
*) fail "GET /api/my-runs of m3-tests lists no run $run: $listed" ;;
esac
case $listed in
*"\"id\":\"$theirs\""*) fail "GET /api/my-runs of m3-tests lists the run $theirs of $person: $listed" ;;
esac
printf 'the run %s, started by the user %s; GET /api/my-runs: theirs alone, and m3-tests has its own\n' \
    "$theirs" "$person"

step 'three reviewers review a pull request, one agent merges their findings, and a person acknowledges the report'
reviewers='[{\"model\": \"haiku\", \"effort\": \"medium\"}, {\"model\": \"sonnet\", \"effort\": \"medium\"}, {\"model\": \"opus\", \"effort\": \"medium\"}]'
run=$(started review_with_report "$(printf '{"pull_request": "%s", "reviewers": "%s", "instructions": "", "deadline": {"$datetime": "%s"}}' \
    https://github.com/example/web/pull/9 "$reviewers" "$deadline")")
task=$(waiting_acknowledgement "$run")
done_status=$(complete "$task" '{"status": "acknowledged", "completed_by": {"name": "Ada of the journey", "email": "ada@example.org"}}')
[ "$done_status" = 200 ] || fail "POST /api/tasks/$task/complete answered $done_status"
again=$(complete "$task" '{"status": "acknowledged"}')
[ "$again" = 409 ] || fail "a second completion of the task $task answered $again"
answer=$(ended "$run")
case $(task_error "$run") in
*'"result":{"status":"acknowledged","completed_by":{"name":"Ada of the journey"'*) ;;
*) fail "neorc holds no acknowledgement by Ada for the run $run: $(task_error "$run")" ;;
esac
for expected in '"status":"succeeded"' '"reviewer-3":{"harness":"nvidia.fabric.claude","model":"opus","effort":"medium","findings":2}' \
    '"key":"G1","title":"Session token compared in variable time","description":' \
    '"severity":"blocker","links":{"reviewer-1":{"finding":1,"severity":"high"}' \
    '"consolidated_by":{"harness":"nvidia.fabric.claude","model":"opus","effort":"medium"}'; do
    case $answer in
    *"$expected"*) ;;
    *) fail "the run $run holds no $expected: $answer" ;;
    esac
done
printf 'the run %s succeeded: 3 reviews, G1 a blocker by majority, consolidated by opus; %s, then %s acknowledged it\n' \
    "$run" "My Queue listed it with the screen ack, and the console for a person" "$task"
overlap=$(reviews_overlap "$run") || fail "the reviews of the run $run did not run at once, or neorc did not list them"
[ -n "$overlap" ] || fail "neorc holds no multi_review run under the run $run"
printf 'the 3 reviews ran at once: the last started at %s, before the first ended at %s\n' $overlap

step "a runner the code worker does not offer fails the task"
run=$(started sec_triage "$(triage https://github.com/example/web/pull/7 os:system)")
answer=$(ended "$run")
case $answer in
*'"status":"failed"'*) ;;
*) fail "the run $run did not fail: $answer" ;;
esac
task_error "$run" | grep -q 'runner=os:system: this worker offers no such runner' ||
    fail "the run $run failed without the worker's refusal: $(task_error "$run")"
printf 'the run %s failed: runner=os:system: this worker offers no such runner\n' "$run"

step 'a person triages a pull request on the screen "Security triage", in Chromium'
M3_NEORC_TOKEN=$scheduler M3_NEORC_URL=$manager \
    M3_CONSOLE_CALLER_SECRET=$caller \
    uv run pytest tests/extensions/browser_extensions.py --base-url "$console" "$@"
