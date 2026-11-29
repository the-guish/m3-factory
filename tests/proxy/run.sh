#!/bin/sh
# The journey of a task's credentials, on the real images of cred-proxy and cred-authz.
#
# The script builds both images and starts them on a Docker network without a way out. On that
# network, upstream.py answers to the names of Anthropic, OpenAI, GitHub and the tools server,
# with certificates from a CA made here. journey.py then makes the worker's and the agent's
# requests.
#
# Needs Docker alone. One variable changes the run, as in tests/e2e/run.sh:
#
#     M3_E2E_BUILD_ARGS    more arguments for `docker build`, such as --build-context
#
#     tests/proxy/run.sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
here=$root/tests/proxy
tools=python:3.12-trixie   # holds python, git and openssl
name=m3-proxy-test-$$
work=$(mktemp -d)
chmod 755 "$work"

cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        for part in upstream authz proxy; do
            printf '\n--- the log of %s\n' "$part"
            docker logs "$name-$part" 2>&1 | tail -n 40 || true
        done
    fi
    docker rm -f "$name-upstream" "$name-authz" "$name-proxy" >/dev/null 2>&1 || true
    docker network rm "$name" >/dev/null 2>&1 || true
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 1' INT TERM

echo "Building the images."
# shellcheck disable=SC2086  # the extra arguments split on purpose
docker build --quiet ${M3_E2E_BUILD_ARGS:-} --tag m3-cred-proxy "$root/components/cred-proxy" \
    >/dev/null
# shellcheck disable=SC2086
docker build --quiet ${M3_E2E_BUILD_ARGS:-} --tag m3-cred-authz \
    --file "$root/components/cred-authz/Dockerfile" "$root" >/dev/null

echo "Making the CA, the certificates and the secrets."
docker run --rm --user "$(id -u):$(id -g)" --volume "$work:/work" --workdir /work "$tools" sh -euc '
    openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=m3 test CA" \
        -keyout ca.key -out ca.crt 2>/dev/null
    certificate() {
        mkdir "$1"
        openssl req -newkey rsa:2048 -nodes -subj "/CN=$1" \
            -keyout "$1/tls.key" -out "$1.csr" 2>/dev/null
        printf "subjectAltName=%s\nbasicConstraints=CA:FALSE\n" "$2" > "$1.ext"
        openssl x509 -req -in "$1.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -days 2 \
            -extfile "$1.ext" -out "$1/tls.crt" 2>/dev/null
        cp ca.crt "$1/ca.crt"
    }
    certificate proxy DNS:cred-proxy
    certificate authz DNS:cred-authz
    # GitHub serves its API under a wildcard name.
    certificate upstream \
        "DNS:api.anthropic.com,DNS:api.openai.com,DNS:github.com,DNS:*.github.com,DNS:tools"

    mkdir secrets client
    printf "sk-ant-stand-in-key\n" > secrets/anthropic-api-key
    printf "sk-openai-stand-in-key\n" > secrets/openai-api-key
    openssl genrsa -out secrets/github-app-private-key 2048 2>/dev/null
    openssl rand -hex 32 > client/worker-token
    printf "worker %s\n" "$(printf %s "$(cat client/worker-token)" | sha256sum | cut -d" " -f1)" \
        > tokens
    cp ca.crt client/ca.crt
    # The servers run as users of their own, and these keys live as long as the test.
    chmod -R a+rX .
'

echo "Starting the servers."
# An internal network has no way out: the names of Anthropic, OpenAI and GitHub resolve to the
# stand-in alone.
docker network create --internal "$name" >/dev/null
docker run --detach --name "$name-upstream" --network "$name" \
    --network-alias api.anthropic.com --network-alias api.openai.com \
    --network-alias github.com --network-alias api.github.com --network-alias tools \
    --volume "$here/upstream.py:/upstream.py:ro" --volume "$work/upstream:/etc/m3/tls:ro" \
    "$tools" python /upstream.py >/dev/null
# SSL_CERT_FILE makes the test's CA the root that cred-authz trusts for GitHub's API.
docker run --detach --name "$name-authz" --network "$name" --network-alias cred-authz \
    --volume "$work/authz:/etc/m3/tls:ro" --volume "$work/secrets:/run/secrets:ro" \
    --volume "$work/tokens:/etc/m3/tokens:ro" \
    --env M3_AUTHZ_TOKENS_FILE=/etc/m3/tokens --env M3_GITHUB_APP_ID=1234 \
    --env SSL_CERT_FILE=/etc/m3/tls/ca.crt \
    m3-cred-authz >/dev/null
# The test's CA also takes the place of the public roots in Envoy.
docker run --detach --name "$name-proxy" --network "$name" --network-alias cred-proxy \
    --volume "$work/proxy:/etc/m3/tls:ro" \
    --volume "$work/ca.crt:/etc/ssl/certs/ca-certificates.crt:ro" \
    m3-cred-proxy >/dev/null

echo "The journey:"
docker run --rm --network "$name" \
    --volume "$here/journey.py:/journey.py:ro" --volume "$work/client:/client:ro" \
    "$tools" python /journey.py

echo "Without cred-authz:"
docker stop "$name-authz" >/dev/null
status=$(docker run --rm --network "$name" --volume "$work/client:/client:ro" "$tools" \
    curl --silent --output /dev/null --write-out '%{http_code}' --cacert /client/ca.crt \
    --header 'x-task-token: any' https://cred-proxy:8443/anthropic/v1/messages)
if [ "$status" != 503 ]; then
    echo "FAIL a request without cred-authz got $status, and not 503"
    exit 1
fi
echo "- a request gets 503"

echo "The access log of cred-proxy:"
# Envoy writes its access log every ten seconds, and as it stops.
docker stop "$name-proxy" >/dev/null
docker logs "$name-proxy" 2>/dev/null | grep '^{' > "$work/access.log"
# Envoy logs each request with its task, route, method, path and status.
logged() {
    wanted=$1
    shift
    lines=$(cat "$work/access.log")
    for field in "$@"; do
        lines=$(printf '%s\n' "$lines" | grep -F -- "$field" || true)
    done
    if [ -z "$lines" ]; then
        printf 'FAIL no line for %s holds: %s\n' "$wanted" "$*"
        exit 1
    fi
    printf -- '- %s\n' "$wanted"
}
logged "a request to Anthropic" '"task":"task-1"' '"route":"anthropic"' '"method":"POST"' \
    '"path":"/anthropic/v1/messages?beta=true"' '"status":200'
logged "a request to OpenAI" '"task":"task-1"' '"route":"openai"' '"method":"POST"' \
    '"path":"/openai/v1/responses"' '"status":200'
logged "a push" '"task":"task-1"' '"route":"git"' '"method":"POST"' \
    '"path":"/git/github.com/acme/widgets.git/git-receive-pack"' '"status":200'
logged "a refusal, with its task" '"task":"task-1"' '"route":"github-api"' \
    '"path":"/github-api/repos/acme/other/pulls"' '"status":403'
if grep -F -f "$work/client/worker-token" "$work/access.log" >/dev/null; then
    echo "FAIL the access log holds a token"
    exit 1
fi

echo "The proxy's journey passed."
