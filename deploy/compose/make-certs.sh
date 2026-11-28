#!/bin/sh
# Makes the local CA of the Compose project, and what the CA signs, in files that git ignores:
#
#     certs/ca.crt, certs/ca.key    the local CA
#     certs/cred-proxy/             the certificate of cred-proxy, its key, and the CA
#     certs/cred-authz/             the certificate of cred-authz, its key, and the CA
#
# It also builds the image m3-openshell-supervisor: OpenShell's supervisor, with the CA among
# its roots (openshell/supervisor.Dockerfile).
#
# The script keeps the CA it finds, and builds the image again. Delete certs/ to make a new CA.
# openssl runs in a container, so the host needs Docker alone. Two variables change the run:
#
#     M3_TOOLS_IMAGE       an image that holds openssl, python:3.12-slim by default
#     M3_E2E_BUILD_ARGS    more arguments for `docker build`, such as --build-context
set -eu

cd "$(dirname "$0")"

if [ ! -e certs/ca.crt ]; then
    mkdir -p certs
    docker run --rm --user "$(id -u):$(id -g)" --volume "$PWD/certs:/certs" --workdir /certs \
        "${M3_TOOLS_IMAGE:-python:3.12-slim}" sh -euc '
        openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=m3-factory local CA" \
            -keyout ca.key -out ca.crt 2>/dev/null
        certificate() {
            mkdir "$1"
            openssl req -newkey rsa:2048 -nodes -subj "/CN=$1" \
                -keyout "$1/tls.key" -out "$1.csr" 2>/dev/null
            printf "subjectAltName=%s\nbasicConstraints=CA:FALSE\n" "$2" > "$1.ext"
            openssl x509 -req -in "$1.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -days 825 \
                -extfile "$1.ext" -out "$1/tls.crt" 2>/dev/null
            cp ca.crt "$1/ca.crt"
            rm "$1.csr" "$1.ext"
        }
        # A sandbox calls cred-proxy by the name that OpenShell gives the gateway host.
        certificate cred-proxy DNS:cred-proxy,DNS:host.openshell.internal
        certificate cred-authz DNS:cred-authz
        # The supervisor image takes the CA alone, and never its key.
        mkdir supervisor && cp ca.crt supervisor/ca.crt
        # The servers run as users of their own.
        chmod -R a+rX . && chmod go-rwx ca.key
    '
    printf 'Made certs/.\n'
else
    printf 'certs/ is already here; its CA is kept.\n'
fi

# shellcheck disable=SC2086  # the extra arguments split on purpose
docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f openshell/supervisor.Dockerfile \
    -t m3-openshell-supervisor certs/supervisor >/dev/null
printf 'Built the image m3-openshell-supervisor.\n'
