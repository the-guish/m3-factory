# The image of a worker's sandbox: NeMo Fabric's runtime server, and the four harnesses with
# their Fabric adapters. It names no cloud, and holds no address of cred-proxy.
# Build it from the repository's root:
#
#     docker build -f components/sandbox/Dockerfile -t m3-sandbox .
#
# FABRIC_VERSION is the version of nemo-fabric-runtime in components/worker/pyproject.toml: the
# worker's SDK and the sandbox's runtime server are one release.

ARG FABRIC_VERSION=0.7.0
# The version of hermes-agent that Hermes' adapter runs.
ARG HERMES_VERSION=0.19.0

# Fabric's OpenCode adapter, with the OpenCode packages that it pins. npm's default layout: the
# adapter does not run from a nested one.
FROM node:22-bookworm-slim AS opencode
ARG FABRIC_VERSION
# node-gyp builds the native modules that ship no binary for this platform, such as
# tree-sitter-powershell. The tools stay in this stage.
RUN apt-get update \
    && apt-get install -y --no-install-recommends g++ make python3 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/opencode
RUN npm install --omit=dev --no-audit --no-fund \
        "nemo-fabric-adapters-opencode@${FABRIC_VERSION}" \
        @opencode/core@2.0.23 @opencode/sdk@2.0.23

FROM python:3.12-slim-bookworm
ARG FABRIC_VERSION
# git and curl serve the worker's own commands. iproute2 and nftables serve OpenShell's
# supervisor, as in Fabric's own image for OpenShell.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl git iproute2 libstdc++6 nftables ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/bin/setpriv /bin/setpriv \
    && groupadd --gid 1000 sandbox \
    && useradd --uid 1000 --gid sandbox --create-home sandbox \
    && install -d -m 0700 -o 1000 -g 1000 \
        /sandbox /sandbox/tmp /sandbox/repos /sandbox/workspaces /sandbox/artifacts
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
# Fabric's OpenCode adapter runs on Bun, 1.4.2 or later.
COPY --from=oven/bun:1.4.2 /usr/local/bin/bun /usr/local/bin/bun
# The runtime server, fabric-agent-ctl, and the adapters of Claude Code and Codex. Each adapter's
# `harness` extra brings the harness's SDK at the version that the adapter pins.
RUN uv venv /opt/fabric \
    && uv pip install --no-cache --python /opt/fabric/bin/python \
        "nemo-fabric-runtime==${FABRIC_VERSION}" \
        "nemo-fabric-adapters-claude[harness]==${FABRIC_VERSION}" \
        "nemo-fabric-adapters-codex[harness]==${FABRIC_VERSION}"
# Hermes' adapter has no `harness` extra: it imports hermes-agent, which pins packaging==26.0,
# where Codex's SDK needs 26.2 or later. So Hermes has a venv of its own, and its descriptor names
# that venv's Python as the adapter's runner. The worker's settings name its folder too.
ARG HERMES_VERSION
RUN uv venv /opt/hermes \
    && uv pip install --no-cache --python /opt/hermes/bin/python \
        "nemo-fabric-adapters-hermes==${FABRIC_VERSION}" \
        "hermes-agent==${HERMES_VERSION}" \
    # hermes-agent 0.19.0 sends OpenRouter its reasoning effort only for the model ids in a short
    # list of prefixes, which has no Gemini 4 and no Nemotron 3: those models ran at their own
    # default, whatever effort a task chose. Add them, and fail the build if the line moves. Upstream
    # replaced the list with OpenRouter's own catalog, but publishes no release to PyPI after 0.19.0
    # (its GitHub releases need Python 3.14, and its adapter is not tested here). Drop this when
    # PyPI has one.
    && sed -i 's|^\( *\)"google/gemma-4",$|\1"google/gemini-4",\n\1"nvidia/nemotron-3",\n\1"google/gemma-4",|' \
        /opt/hermes/lib/python3.12/site-packages/run_agent.py \
    && test "$(grep -c '"nvidia/nemotron-3",' /opt/hermes/lib/python3.12/site-packages/run_agent.py)" = 1 \
    && mkdir -p /opt/hermes-adapter \
    && /opt/hermes/bin/python - <<'PY'
import json, sysconfig
source = sysconfig.get_path("data") + "/share/nemo-fabric/adapters/hermes/hermes.fabric-adapter.json"
descriptor = json.load(open(source))
descriptor["runner"]["python"] = "/opt/hermes/bin/python"
json.dump(descriptor, open("/opt/hermes-adapter/hermes.fabric-adapter.json", "w"))
PY
# The worker's settings name this folder in sandbox.task_discovery_paths:
# /opt/opencode/node_modules/nemo-fabric-adapters-opencode
COPY --from=opencode /opt/opencode /opt/opencode
# fabric-agent-ctl is a script that sets what Fabric and the harnesses read, then runs Fabric's
# own, renamed fabric-agent-ctl-real. The script takes both places, /usr/local/bin and
# /opt/fabric/bin, so it runs on OpenShell's PATH and on the image's.
#
# Claude Code signs in to a subscription from its credentials file, and Fabric's adapter hands it
# no CLAUDE_CODE_OAUTH_TOKEN. So with that variable, the script writes the file: the variable
# holds the gateway's placeholder, which the gateway swaps for the token on its way to Anthropic.
RUN mv /opt/fabric/bin/fabric-agent-ctl /opt/fabric/bin/fabric-agent-ctl-real
COPY --chmod=0755 <<'EOF' /usr/local/bin/fabric-agent-ctl
#!/bin/sh
export PATH="/opt/fabric/bin:$PATH" ADAPTER_PYTHON=/opt/fabric/bin/python TMPDIR=/sandbox/tmp \
    CODEX_HOME=/sandbox/.codex
if [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; then
    export CLAUDE_CONFIG_DIR=/sandbox/.claude
    mkdir -p "$CLAUDE_CONFIG_DIR"
    (
        umask 077
        printf '{"claudeAiOauth":{"accessToken":"%s","refreshToken":null,"expiresAt":4102444800000,"scopes":["user:inference","user:profile"]}}\n' \
            "$CLAUDE_CODE_OAUTH_TOKEN" >"$CLAUDE_CONFIG_DIR/.credentials.json"
    )
fi
exec /opt/fabric/bin/fabric-agent-ctl-real "$@"
EOF
RUN cp /usr/local/bin/fabric-agent-ctl /opt/fabric/bin/fabric-agent-ctl
# Codex signs in to a ChatGPT plan from the auth.json of its CODEX_HOME, when its model's provider
# is openai with no key: Fabric's adapter then keeps the CODEX_HOME that fabric-agent-ctl sets.
# m3-codex-chatgpt-sign-in writes that file, and a worker's settings run it before each run of
# Codex, in sign_in_exec. The file holds the gateway's placeholder of the access token, from
# M3_CHATGPT_ACCESS_TOKEN, and the gateway swaps it on its way to chatgpt.com. The placeholder
# changes with each token that the gateway gets, so the file is written again for each run.
COPY --chmod=0755 <<'EOF' /usr/local/bin/m3-codex-chatgpt-sign-in
#!/usr/local/bin/python3
"""Write Codex's sign-in to a ChatGPT plan, with the gateway's placeholder of its access token.

    m3-codex-chatgpt-sign-in ACCOUNT_ID PLAN

The file holds no secret. The ID token is a stand-in: Codex reads the plan and the account from
its claims, and checks no signature. The refresh token is none: the gateway gets each new access
token. last_refresh is now, so Codex never refreshes by itself.
"""

import base64
import json
import os
import sys
import tempfile
from datetime import UTC, datetime


def part(value: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


if len(sys.argv) != 3 or not all(sys.argv[1:]):
    sys.exit("usage: m3-codex-chatgpt-sign-in ACCOUNT_ID PLAN")
account, plan = sys.argv[1:]
placeholder = os.environ.get("M3_CHATGPT_ACCESS_TOKEN", "")
if not placeholder:
    sys.exit("M3_CHATGPT_ACCESS_TOKEN holds no placeholder: the sandbox lacks the provider m3-chatgpt")
claims = {"https://api.openai.com/auth": {"chatgpt_account_id": account, "chatgpt_plan_type": plan}}
auth = {
    "auth_mode": "chatgpt",
    "OPENAI_API_KEY": None,
    "tokens": {
        "id_token": ".".join([part({"alg": "none", "typ": "JWT"}), part(claims), "m3"]),
        "access_token": placeholder,
        "refresh_token": "",
        "account_id": account,
    },
    "last_refresh": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
}
home = os.environ.get("CODEX_HOME") or "/sandbox/.codex"
os.makedirs(home, mode=0o700, exist_ok=True)
# Two runs at once each write a whole file.
handle, written = tempfile.mkstemp(dir=home, prefix=".auth.json.")
with os.fdopen(handle, "w") as file:
    json.dump(auth, file)
os.replace(written, os.path.join(home, "auth.json"))
EOF
# The same environment, for a container that Docker starts by itself.
ENV PATH=/opt/fabric/bin:$PATH \
    ADAPTER_PYTHON=/opt/fabric/bin/python \
    TMPDIR=/sandbox/tmp \
    CODEX_HOME=/sandbox/.codex
LABEL org.nvidia.nemo-fabric.runtime-server.interface="2"
WORKDIR /sandbox
USER sandbox:sandbox
CMD ["fabric-agent-ctl", "serve"]
