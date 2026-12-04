#!/bin/sh
# Runs Codex on your ChatGPT plan: signs Codex in to your account, and gives the gateway the access
# token. The sandbox holds a placeholder of the token alone, as with the tokens of .env.
#
#     ./chatgpt.sh login    signs Codex in with a code that you enter at auth.openai.com
#     ./chatgpt.sh token    refreshes the access token when it ends within 3 days, writes it to
#                           .env, and gives it to the gateway
#
#     M3_CODEX_HOME             the Codex home of the sign-in, ~/.codex by default
#     M3_SANDBOX_IMAGE          the image whose Codex and Python run here, m3-sandbox by default,
#                               which make-sandbox.sh builds
#     M3_CHATGPT_REFRESH_DAYS   how close to its end the access token is refreshed, 3 days by
#                               default
#
# The sign-in, with its refresh token, stays in M3_CODEX_HOME. .env gets M3_CHATGPT_ACCESS_TOKEN,
# M3_CHATGPT_ACCOUNT_ID and M3_CHATGPT_PLAN, and make-sandbox.sh reads them. The access token lasts
# 10 days: run `./chatgpt.sh token` once a day, such as from cron. The gateway swaps the new token
# from then on, and a run of Codex takes its placeholder as it starts.
set -eu

cd "$(dirname "$0")"

home=${M3_CODEX_HOME:-$HOME/.codex}
image=${M3_SANDBOX_IMAGE:-m3-sandbox}
codex=/opt/fabric/lib/python3.12/site-packages/codex_cli_bin/bin/codex
keys='^(M3_CHATGPT_ACCESS_TOKEN|M3_CHATGPT_ACCOUNT_ID|M3_CHATGPT_PLAN)='

case "${1:-}" in
login)
    mkdir -p "$home"
    # A terminal gets Codex's colours; a log gets its plain text.
    terminal=
    if [ -t 1 ]; then terminal=-t; fi
    docker run --rm $terminal -u "$(id -u):$(id -g)" -e HOME=/tmp -e CODEX_HOME=/codex \
        -v "$home:/codex" --entrypoint "$codex" "$image" login --device-auth
    printf 'Signed in, in %s. Then: ./chatgpt.sh token\n' "$home"
    ;;
token)
    umask 077
    said=$(docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$home:/codex" \
        -v "$PWD/chatgpt:/m3:ro" --entrypoint /opt/fabric/bin/python "$image" \
        /m3/refresh.py /codex "${M3_CHATGPT_REFRESH_DAYS:-3}")
    token=$(printf '%s\n' "$said" | sed -n 's/^M3_CHATGPT_ACCESS_TOKEN=//p')
    held=$(sed -n 's/^M3_CHATGPT_ACCESS_TOKEN=//p' .env 2>/dev/null || true)
    changed=no
    if [ "$token" != "$held" ]; then changed=yes; fi
    # .env keeps its other lines, its owner and its mode.
    kept=$(mktemp .env.XXXXXX)
    grep -v -E "$keys" .env >"$kept" 2>/dev/null || true
    printf '%s\n' "$said" >>"$kept"
    cat "$kept" >.env
    rm -f "$kept"
    printf 'Wrote the access token, the account and the plan to .env.\n'
    # openshell-setup reads the token of .env. The gateway gets a new token, with --wait: each
    # sandbox that holds the provider has the new placeholder for its next command.
    CHANGED=$changed docker compose -f compose.yaml -f agent.yaml --env-file test.env \
        --env-file .env run --rm --no-deps -T -e CHANGED --entrypoint sh openshell-setup -c '
            openshell() { command openshell --gateway-endpoint "$M3_GATEWAY_URL" "$@"; }
            if ! openshell provider profile export m3-chatgpt --global >/dev/null 2>&1; then
                openshell provider profile import -f "$M3_PROFILES/chatgpt.yaml" --global
            fi
            if ! openshell provider get m3-chatgpt >/dev/null 2>&1; then
                openshell provider create --name m3-chatgpt --type m3-chatgpt --global-profile \
                    --credential M3_CHATGPT_ACCESS_TOKEN >/dev/null
                printf "the gateway holds the provider m3-chatgpt\n"
            elif [ "$CHANGED" = yes ]; then
                openshell provider update m3-chatgpt --credential M3_CHATGPT_ACCESS_TOKEN \
                    --wait >/dev/null
                printf "the gateway holds the new token, as m3-chatgpt\n"
            else
                printf "the gateway holds this token already, as m3-chatgpt\n"
            fi' </dev/null
    ;;
*)
    printf 'usage: ./chatgpt.sh login | token\n' >&2
    exit 2
    ;;
esac
