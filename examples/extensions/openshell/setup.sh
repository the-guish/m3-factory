#!/bin/sh
# Gives the gateway what the sandbox's credentials need: the provider profiles, and a provider for
# each token of .env. The sandbox gets placeholders of them, and the gateway swaps each on its way
# to its service. The worker never holds a token.
#
#     M3_GATEWAY_URL           the gateway's address, such as http://openshell-gateway:17670
#     M3_PROFILES              the folder of github.yaml, claude.yaml, openrouter.yaml and
#                              chatgpt.yaml
#     GITHUB_TOKEN             the GitHub token
#     CLAUDE_CODE_OAUTH_TOKEN  the Claude subscription's OAuth token
#     OPENROUTER_API_KEY       optional: an OpenRouter API key, for Codex and OpenCode
#     M3_CHATGPT_ACCESS_TOKEN  optional: the access token of a ChatGPT plan, for Codex, which
#                              chatgpt.sh writes
set -eu

: "${GITHUB_TOKEN:?set GITHUB_TOKEN in examples/extensions/.env}"
: "${CLAUDE_CODE_OAUTH_TOKEN:?set CLAUDE_CODE_OAUTH_TOKEN in examples/extensions/.env}"

openshell() {
    command openshell --gateway-endpoint "$M3_GATEWAY_URL" "$@"
}

# The gateway starts beside this script, and has no health check of its own.
tries=0
until openshell provider profile list --global >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -ge 60 ]; then
        printf 'the gateway at %s did not answer\n' "$M3_GATEWAY_URL" >&2
        exit 1
    fi
    sleep 1
done

for name in github claude openrouter chatgpt; do
    profile="$M3_PROFILES/$name.yaml"
    id=$(sed -n 's/^id: *//p' "$profile")
    openshell provider profile lint -f "$profile"
    # A profile that the gateway holds already is updated, at the version that it holds.
    held=$(openshell provider profile export "$id" --global 2>/dev/null |
        sed -n 's/^resource_version: *//p')
    if [ -n "$held" ]; then
        copy=/tmp/$name.yaml
        cp "$profile" "$copy"
        printf 'resource_version: %s\n' "$held" >>"$copy"
        openshell provider profile update "$id" -f "$copy" --global
    else
        openshell provider profile import -f "$profile" --global
    fi
done

# The providers are made again, with the tokens of this start. --credential names a variable,
# so no token is on a command line.
openshell provider delete m3-github m3-claude m3-openrouter m3-chatgpt >/dev/null 2>&1 || true
openshell provider create --name m3-github --type m3-github --global-profile \
    --credential GITHUB_TOKEN
openshell provider create --name m3-claude --type m3-claude --global-profile \
    --credential CLAUDE_CODE_OAUTH_TOKEN
printf 'the gateway holds the providers m3-github and m3-claude\n'
# Codex and OpenCode are optional: without a key, the gateway holds no provider of OpenRouter.
if [ -n "${OPENROUTER_API_KEY:-}" ]; then
    openshell provider create --name m3-openrouter --type m3-openrouter --global-profile \
        --credential OPENROUTER_API_KEY
    printf 'the gateway holds the provider m3-openrouter\n'
fi
# Codex on a ChatGPT plan is optional too: chatgpt.sh writes the token to .env.
if [ -n "${M3_CHATGPT_ACCESS_TOKEN:-}" ]; then
    openshell provider create --name m3-chatgpt --type m3-chatgpt --global-profile \
        --credential M3_CHATGPT_ACCESS_TOKEN
    printf 'the gateway holds the provider m3-chatgpt\n'
fi
