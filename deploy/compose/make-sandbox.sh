#!/bin/sh
# Makes what the worker's runner names on this host, in files that git ignores:
#
#     the image m3-sandbox      built from components/sandbox/Dockerfile
#     worker/settings.toml      the settings of the fabric-openshell runner
#
# OpenShell takes a sandbox image by its id, and no moving tag. So the settings name the id of
# the image as it is now: run the script again after a change to the image.
#
#     M3_REPOSITORIES       the repositories that the sandbox keeps a clone of, split by commas,
#                           such as owner/name,owner/other; the script needs one at least
#     M3_SANDBOX_IMAGE      an image built already, in place of m3-sandbox
#     M3_WORKER_DIR         the folder of the settings, worker/ by default
#     M3_GATEWAY_PORT       the gateway's port, 17670 by default, as in compose.yaml
#     M3_CRED_PROXY_PORT    the host's port for cred-proxy, 8443 by default, as in compose.yaml
#     M3_E2E_BUILD_ARGS     more arguments for `docker build`, such as --build-context
set -eu

cd "$(dirname "$0")"

repositories=${M3_REPOSITORIES:?set M3_REPOSITORIES to the repositories of the tasks, such as owner/name,owner/other}
image=${M3_SANDBOX_IMAGE:-}
if [ -z "$image" ]; then
    image=m3-sandbox
    # shellcheck disable=SC2086  # the extra arguments split on purpose
    docker build --quiet ${M3_E2E_BUILD_ARGS:-} -f ../../components/sandbox/Dockerfile \
        -t "$image" ../.. >/dev/null
    printf 'Built the image %s.\n' "$image"
fi
id=$(docker image inspect --format '{{.Id}}' "$image")

folder=${M3_WORKER_DIR:-worker}
proxy="https://host.openshell.internal:${M3_CRED_PROXY_PORT:-8443}"
listed=$(printf '%s' "$repositories" | sed 's/[^,][^,]*/"&"/g; s/,/, /g')
mkdir -p "$folder"
cat >"$folder/settings.toml" <<TOML
# The settings of the worker's fabric-openshell runner. make-sandbox.sh wrote this file.
# docs/architecture/components.md, "Settings", describes each field.
policy_file = "/etc/m3/openshell/sandbox-policy.yaml"
repositories = [$listed]

[connection]
gateway = "http://openshell-gateway:${M3_GATEWAY_PORT:-17670}"

[sandbox]
# The image $image, by its id.
image = "$id"
task_discovery_paths = ["/opt/opencode/node_modules/nemo-fabric-adapters-opencode"]

[credentials]
url = "https://cred-authz:8443"
token_file = "/run/m3/worker-token"
ca_file = "/etc/m3/tls/ca.crt"

# A sandbox reaches cred-proxy on the host's loopback, by the name of the gateway's host.
[github]
url = "$proxy/git/github.com"
api_url = "$proxy/github-api"

[git]
user_name = "m3-factory"
user_email = "m3-factory@example.com"

[harnesses."nvidia.fabric.claude"]
settings = { permission_mode = "bypassPermissions" }

[harnesses."nvidia.fabric.claude".models.anthropic]
api_key_env = "TASK_TOKEN_KEY"
base_url = "$proxy/anthropic"

[harnesses."nvidia.fabric.codex".models.openai]
api_key_env = "TASK_TOKEN"
base_url = "$proxy/openai/v1"
TOML
printf 'Wrote %s/settings.toml, for the image %s.\n' "$folder" "$id"
