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
#     M3_GIT_USER_NAME, M3_GIT_USER_EMAIL
#                         who the agent's commits are from, m3-factory by default; the
#                         environment or .env holds them
#
# With an OPENROUTER_API_KEY in .env, the settings add Codex and OpenCode, on the models of
# OpenRouter, and the gateway's provider m3-openrouter. With the M3_CHATGPT_ACCESS_TOKEN that
# chatgpt.sh writes, they add Codex on the ChatGPT plan, and the gateway's provider m3-chatgpt. The
# script reads whether .env holds a key, and writes no key.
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
openrouter=no
if [ -f .env ] && grep -q '^OPENROUTER_API_KEY=..*' .env; then
    providers="$providers, \"m3-openrouter\""
    openrouter=yes
fi
chatgpt=no
if [ -f .env ] && grep -q '^M3_CHATGPT_ACCESS_TOKEN=..*' .env; then
    providers="$providers, \"m3-chatgpt\""
    chatgpt=yes
    account=$(sed -n 's/^M3_CHATGPT_ACCOUNT_ID=//p' .env)
    plan=$(sed -n 's/^M3_CHATGPT_PLAN=//p' .env)
    if [ -z "$account" ] || [ -z "$plan" ]; then
        printf '.env holds M3_CHATGPT_ACCESS_TOKEN with no account or plan: run ./chatgpt.sh token\n' >&2
        exit 1
    fi
fi
# Who the agent's commits are from. A person's own name and address go in the environment or .env,
# which git ignores, and none in this file.
from_env() {
    value=${1:-}
    [ -n "$value" ] || value=$(sed -n "s/^$2=//p" .env 2>/dev/null | head -n 1 | tr -d "\"'")
    printf '%s' "${value:-$3}"
}
git_name=$(from_env "${M3_GIT_USER_NAME:-}" M3_GIT_USER_NAME m3-factory)
git_email=$(from_env "${M3_GIT_USER_EMAIL:-}" M3_GIT_USER_EMAIL m3-factory@users.noreply.github.com)
case "$git_name$git_email" in
    *'"'* | *'\'*)
        printf 'M3_GIT_USER_NAME and M3_GIT_USER_EMAIL hold no quote and no backslash.\n' >&2
        exit 1
        ;;
esac
# With M3_GIT_SIGNING_KEY in .env, the worker signs the agent's commits: signing.yaml gives the
# worker the key as a secret, and the settings name the file.
signing=
if [ -f .env ] && grep -q '^M3_GIT_SIGNING_KEY=..*' .env; then
    signing='signing_key_file = "/run/secrets/git-signing-key"'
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
# a placeholder of each, and the gateway swaps it on its way to GitHub, Anthropic, OpenRouter or
# ChatGPT.
providers = [$providers]
task_discovery_paths = ["/opt/opencode/node_modules/nemo-fabric-adapters-opencode"]

# git and the worker's API calls reach GitHub straight, with the placeholder of GITHUB_TOKEN.
[github]
url = "https://github.com"
api_url = "https://api.github.com"
git_auth_header = "Authorization: Basic"
token_env = "GITHUB_TOKEN"

[git]
user_name = "$git_name"
user_email = "$git_email"
$signing

[harnesses."nvidia.fabric.claude"]
settings = { permission_mode = "bypassPermissions" }

# No key: Claude Code signs in with the subscription of CLAUDE_CODE_OAUTH_TOKEN.
[harnesses."nvidia.fabric.claude".models.anthropic]
TOML
if [ "$openrouter" = yes ] || [ "$chatgpt" = yes ]; then
    cat >>worker/settings.toml <<'TOML'

# Codex runs every command without its own sandbox, as Claude Code does with bypassPermissions:
# OpenShell's sandbox holds them all.
[harnesses."nvidia.fabric.codex"]
settings = { sandbox = "danger-full-access" }
TOML
fi
if [ "$chatgpt" = yes ]; then
    cat >>worker/settings.toml <<TOML

# No key: Codex signs in to the ChatGPT plan from its auth.json, which the sandbox's
# m3-codex-chatgpt-sign-in writes before each run, with the placeholder of M3_CHATGPT_ACCESS_TOKEN.
# The gateway swaps it on its way to chatgpt.com.
[harnesses."nvidia.fabric.codex".models.openai]
sign_in_exec = ["m3-codex-chatgpt-sign-in", "$account", "$plan"]
TOML
    printf 'The settings add Codex on the ChatGPT plan of .env.\n'
fi
if [ "$openrouter" = yes ]; then
    cat >>worker/settings.toml <<'TOML'

# Codex and OpenCode reach the models of OpenRouter, with the placeholder of OPENROUTER_API_KEY,
# which the gateway swaps on its way to openrouter.ai. Codex speaks OpenAI's Responses API there,
# and OpenCode its chat completions.
[harnesses."nvidia.fabric.codex".models.openrouter]
api_key_env = "OPENROUTER_API_KEY"
base_url = "https://openrouter.ai/api/v1"

[harnesses."nvidia.fabric.opencode".models.openrouter]
api_key_env = "OPENROUTER_API_KEY"
base_url = "https://openrouter.ai/api/v1"
TOML
    printf 'The settings add Codex and OpenCode, for the OPENROUTER_API_KEY of .env.\n'
fi
printf 'Wrote worker/settings.toml, for the image %s.\n' "$id"
