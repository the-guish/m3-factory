#!/bin/sh
# Makes what the worker's fabric-openshell runner names, in files that git ignores:
#
#     the image m3-sandbox      built from components/sandbox/Dockerfile
#     worker/settings.toml      the settings of the runner
#
# OpenShell takes a sandbox image by its id, and no moving tag. So the settings name the id of
# the image as it is now: run the script again after a change to the image.
#
#     M3_REPOSITORIES     the repositories that the sandbox keeps a clone of, split by commas,
#                         such as owner/name,owner/other; the script needs one at least
#     M3_SANDBOX_IMAGE    an image built already, in place of m3-sandbox
#     M3_GATEWAY_PORT     the gateway's port, 17670 by default, as in compose.yaml
set -eu

cd "$(dirname "$0")"

repositories=${M3_REPOSITORIES:?set M3_REPOSITORIES to the repositories of the tasks, such as owner/name,owner/other}
image=${M3_SANDBOX_IMAGE:-}
if [ -z "$image" ]; then
    image=m3-sandbox
    docker build --quiet -f ../../components/sandbox/Dockerfile -t "$image" ../.. >/dev/null
    printf 'Built the image %s.\n' "$image"
fi
id=$(docker image inspect --format '{{.Id}}' "$image")
listed=$(printf '%s' "$repositories" | sed 's/[^,][^,]*/"&"/g; s/,/, /g')
mkdir -p worker
cat >worker/settings.toml <<TOML
# The settings of the worker's fabric-openshell runner. make-sandbox.sh wrote this file.
# docs/architecture/components.md, "Settings", describes each field.
policy_file = "/etc/m3/openshell/sandbox-policy.yaml"
repositories = [$listed]

[connection]
# The gateway shares the network of its Docker daemon, openshell-docker.
gateway = "http://openshell-docker:${M3_GATEWAY_PORT:-17670}"

[sandbox]
# The image $image, by its id.
image = "$id"
# The gateway's providers of the tokens of .env, which openshell-setup makes. The sandbox holds
# a placeholder of each, and the gateway swaps it on its way to GitHub or Anthropic.
providers = ["m3-github", "m3-claude"]
task_discovery_paths = ["/opt/opencode/node_modules/nemo-fabric-adapters-opencode"]

# git and the worker's API calls reach GitHub straight, with the placeholder of GITHUB_TOKEN.
[github]
url = "https://github.com"
api_url = "https://api.github.com"
git_auth_header = "Authorization: Basic"
token_env = "GITHUB_TOKEN"

[git]
user_name = "m3-factory"
user_email = "m3-factory@users.noreply.github.com"

[harnesses."nvidia.fabric.claude"]
settings = { permission_mode = "bypassPermissions" }

# No key: Claude Code signs in with the subscription of CLAUDE_CODE_OAUTH_TOKEN.
[harnesses."nvidia.fabric.claude".models.anthropic]
TOML
printf 'Wrote worker/settings.toml, for the image %s.\n' "$id"
