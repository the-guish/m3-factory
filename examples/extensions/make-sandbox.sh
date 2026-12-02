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
#     M3_GATEWAY_PORT     the gateway's port, 17670 by default, as in agent.yaml
#
# With a CURSOR_API_KEY in .env, the settings add Cursor's harness, m3.cursor, and the gateway's
# provider m3-cursor, which cursor-token-keeper makes of a session's token. The script reads
# whether .env holds a key, and writes no key.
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
providers='"m3-github", "m3-claude"'
cursor=no
if [ -f .env ] && grep -q '^CURSOR_API_KEY=..*' .env; then
    providers="$providers, \"m3-cursor\""
    cursor=yes
fi
mkdir -p worker
cat >worker/settings.toml <<TOML
# The settings of the worker's fabric-openshell runner. make-sandbox.sh wrote this file.
# docs/architecture/components.md, "Settings", describes each field.
policy_file = "/etc/m3/openshell/sandbox-policy.yaml"
repositories = [$listed]

[connection]
gateway = "http://openshell-gateway:${M3_GATEWAY_PORT:-17670}"

[sandbox]
# The image $image, by its id.
image = "$id"
# The gateway's providers of the tokens of .env, which openshell-setup makes. The sandbox holds
# a placeholder of each, and the gateway swaps it on its way to GitHub or Anthropic.
providers = [$providers]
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
if [ "$cursor" = yes ]; then
    cat >>worker/settings.toml <<'TOML'

# Cursor's CLI runs every command and tool, as Claude Code does with bypassPermissions. It reads
# the placeholder of a session's token, which the gateway swaps on its way to Cursor.
[harnesses."m3.cursor"]
settings = { force = true }

[harnesses."m3.cursor".models.cursor]
api_key_env = "CURSOR_AUTH_TOKEN"
TOML
    printf 'The settings add Cursor, for the CURSOR_API_KEY of .env.\n'
fi
printf 'Wrote worker/settings.toml, for the image %s.\n' "$id"
