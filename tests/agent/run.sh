#!/bin/sh
# The journey of an agent's task, on the whole local Compose project: a person submits the task
# in the console, in a real browser; the worker runs it in an OpenShell sandbox; the harness
# reaches its model through cred-proxy; and the person sees the task's result on its page.
#
# Stand-ins take the place of what the project does not own (tests/agent/compose.yaml):
#
# - tests/proxy/upstream.py answers to the names of Anthropic and GitHub, with certificates of
#   the local CA. Its Anthropic answers to the API key of cred-authz alone.
# - tests/agent/claude takes the place of Claude Code in the sandbox image. It calls the
#   Messages API as Claude Code does, and answers {"Anthropic API": "ok"} for a 200.
#
# So the task's result says "ok" only when OpenShell put the sandbox's token in the place of its
# placeholder, and cred-proxy the API key in the place of the token.
#
#     tests/agent/run.sh
#
# It needs Docker with Compose, uv, and Playwright's Chromium (tests/browser/run.sh). The
# script's arguments go to pytest. These variables change the run:
#
#     M3_QUEUE_PORT, M3_CONSOLE_PORT          the host's ports, 38080 and 38081 by default
#     M3_GATEWAY_PORT, M3_CRED_PROXY_PORT     the host's ports, 37670 and 38443 by default
#     M3_TOOLS_IMAGE       an image with python, git and openssl, python:3.12-trixie by default
#     M3_E2E_BUILD_ARGS    more arguments for `docker build`, such as --build-context
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"

export M3_QUEUE_PORT="${M3_QUEUE_PORT:-38080}"
export M3_CONSOLE_PORT="${M3_CONSOLE_PORT:-38081}"
export M3_GATEWAY_PORT="${M3_GATEWAY_PORT:-37670}"
export M3_CRED_PROXY_PORT="${M3_CRED_PROXY_PORT:-38443}"
export M3_TOOLS_IMAGE="${M3_TOOLS_IMAGE:-python:3.12-trixie}"
console="http://127.0.0.1:$M3_CONSOLE_PORT"
project=m3-factory-agent

# What this run makes for itself: the stand-ins' keys and certificate, the worker's settings,
# and the gateway's configuration.
work=$(mktemp -d)
chmod 755 "$work"
export M3_AGENT_WORK="$work"
export M3_WORKER_DIR="$work/worker"
export M3_KEYS_DIR="$work/keys"
export M3_GATEWAY_CONFIG="$work/gateway.toml"

compose() {
    docker compose --project-name "$project" --project-directory deploy/compose \
        --file deploy/compose/compose.yaml --file tests/agent/compose.yaml "$@"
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
        compose logs --no-color 2>&1 | grep -v '^postgres-' | tail -n 80 || true
    fi
    # The worker stops first, and ends its sandbox on the gateway.
    compose stop --timeout 30 worker >/dev/null 2>&1 || true
    compose down --volumes --timeout 10 >/dev/null 2>&1 || true
    # A sandbox that outlived its worker is a container of this host, under the gateway's label.
    left=$(docker ps --all --quiet --filter "label=openshell.ai/sandbox-namespace=$project" 2>/dev/null || true)
    if [ -n "$left" ]; then
        # shellcheck disable=SC2086  # the ids split on purpose
        docker rm --force $left >/dev/null 2>&1 || true
    fi
    rm -rf "$work"
    if [ "$status" -eq 0 ]; then
        printf '\nPASS the journey of an agent'"'"'s task, from the console to the sandbox and back\n'
    fi
    exit "$status"
}
trap finish EXIT
trap 'exit 1' INT TERM

build() {
    # shellcheck disable=SC2086  # the extra arguments split on purpose
    docker build --quiet ${M3_E2E_BUILD_ARGS:-} "$@" >/dev/null
}

step 'build the images'
build -f components/task-queue/Dockerfile -t m3-task-queue .
build -f components/worker/Dockerfile -t m3-worker .
build -f components/console/Dockerfile -t m3-console .
build -f components/cred-authz/Dockerfile -t m3-cred-authz .
build -t m3-cred-proxy components/cred-proxy
build -f deploy/compose/openshell/cli.Dockerfile -t m3-openshell-cli deploy/compose/openshell
build -f components/sandbox/Dockerfile -t m3-sandbox .
# The sandbox of this journey: the real image, with the stand-in for Claude Code.
build -f tests/agent/sandbox.Dockerfile -t m3-agent-sandbox tests/agent

step 'make the secrets, the local CA, and what the stand-ins hold'
deploy/compose/make-secrets.sh
deploy/compose/make-certs.sh
docker run --rm --user "$(id -u):$(id -g)" --volume "$work:/work" --workdir /work \
    --volume "$root/deploy/compose/certs:/certs:ro" "$M3_TOOLS_IMAGE" sh -euc '
    # The stand-in answers to the names of Anthropic, OpenAI and GitHub, under the local CA.
    mkdir upstream keys
    openssl req -newkey rsa:2048 -nodes -subj "/CN=upstream" \
        -keyout upstream/tls.key -out upstream.csr 2>/dev/null
    printf "subjectAltName=%s\nbasicConstraints=CA:FALSE\n" \
        "DNS:api.anthropic.com,DNS:api.openai.com,DNS:github.com,DNS:*.github.com" > upstream.ext
    openssl x509 -req -in upstream.csr -CA /certs/ca.crt -CAkey /certs/ca.key \
        -CAcreateserial -CAserial upstream.srl -days 2 -extfile upstream.ext \
        -out upstream/tls.crt 2>/dev/null
    # The keys of cred-authz: the one that the stand-in Anthropic answers to, and an App key.
    printf "sk-ant-stand-in-key\n" > keys/anthropic-api-key
    printf "sk-openai-stand-in-key\n" > keys/openai-api-key
    openssl genrsa -out keys/github-app-private-key 2048 2>/dev/null
    chmod -R a+rX .
'
# A gateway of its own label, so its sandboxes are this run's alone on the host.
sed "s/^sandbox_label = .*/sandbox_label = \"$project\"/" deploy/compose/openshell/gateway.toml \
    >"$M3_GATEWAY_CONFIG"
M3_SANDBOX_IMAGE=m3-agent-sandbox M3_REPOSITORIES=acme/widgets deploy/compose/make-sandbox.sh

step 'start the whole project, with the stand-ins'
compose up --detach --no-build --wait

step 'a person submits the environment healthcheck in the browser, and sees its result'
uv run pytest tests/agent/agent_journey.py --base-url "$console" "$@"

step 'cred-proxy logged the sandbox'"'"'s request to Anthropic'
# Envoy writes its access log every ten seconds, and as it stops.
compose stop cred-proxy >/dev/null 2>&1
compose logs --no-color --no-log-prefix cred-proxy 2>/dev/null | grep '^{' >"$work/access.log" || true
grep -F '"route":"anthropic"' "$work/access.log" | grep -F '"method":"POST"' |
    grep -F '"path":"/anthropic/v1/messages"' | grep -F '"status":200' >"$work/anthropic.log" ||
    fail 'the access log holds no request to Anthropic with 200'
grep -q '"task":"m3-' "$work/anthropic.log" || fail 'the request to Anthropic names no sandbox'
printf 'POST /anthropic/v1/messages: 200, for the sandbox of the worker\n'
grep -F '"route":"git"' "$work/access.log" | grep -qF '"status":200' ||
    fail 'the access log holds no clone through cred-proxy'
printf 'the clone of acme/widgets: 200\n'
