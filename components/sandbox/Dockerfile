# The image of a worker's sandbox: NeMo Fabric's runtime server, and the four harnesses with
# their Fabric adapters. It names no cloud, and holds no address of cred-proxy.
# Build it from the repository's root:
#
#     docker build -f components/sandbox/Dockerfile -t m3-sandbox .
#
# FABRIC_VERSION is the version of nemo-fabric-runtime in components/worker/pyproject.toml: the
# worker's SDK and the sandbox's runtime server are one release.

ARG FABRIC_VERSION=0.7.0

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

# Cursor's CLI, at one version, checked against the sum of its package. Cursor publishes one
# package per platform, at the address that its install script reads (https://cursor.com/install).
FROM debian:bookworm-slim AS cursor
ARG CURSOR_CLI_VERSION=2026.11.22-e9042b2
ARG CURSOR_CLI_SHA256_AMD64=7663b1c5d1b56e095ef8e23bef38d66df6cfd665c4873470214e0e411f0f97b3
ARG CURSOR_CLI_SHA256_ARM64=7b7dd0020fb9a2a9e1e7e3f39e2f9f512d1dd9577174ecda8aa82ac31dbc9565
ARG TARGETARCH
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
RUN <<'EOF'
set -eu
case "$TARGETARCH" in
    amd64) platform=x64 wanted=$CURSOR_CLI_SHA256_AMD64 ;;
    arm64) platform=arm64 wanted=$CURSOR_CLI_SHA256_ARM64 ;;
    *) echo "Cursor publishes no CLI for $TARGETARCH" >&2; exit 1 ;;
esac
url=https://downloads.cursor.com/lab/$CURSOR_CLI_VERSION/linux/$platform/agent-cli-package.tar.gz
curl -fsSL --retry 3 -o /tmp/package.tar.gz "$url"
echo "$wanted  /tmp/package.tar.gz" | sha256sum --check --quiet
mkdir /opt/cursor
tar -xzf /tmp/package.tar.gz -C /opt/cursor --no-same-owner
EOF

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
# m3-factory's own adapter of Cursor's CLI, from components/fabric-cursor/. Its package puts the
# descriptor under /opt/fabric/share/nemo-fabric, where Fabric's discovery finds it.
RUN --mount=type=bind,source=components/fabric-cursor,target=/tmp/fabric-cursor,rw \
    uv pip install --no-cache --python /opt/fabric/bin/python /tmp/fabric-cursor
# Cursor's CLI, a Node.js program of its own. The adapter runs it as cursor-agent, from PATH. It
# keeps its chats under ~/.cursor of the user sandbox.
COPY --from=cursor /opt/cursor /opt/cursor
RUN ln -s /opt/cursor/dist-package/cursor-agent /usr/local/bin/cursor-agent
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
export PATH="/opt/fabric/bin:$PATH" ADAPTER_PYTHON=/opt/fabric/bin/python TMPDIR=/sandbox/tmp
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
# The same environment, for a container that Docker starts by itself.
ENV PATH=/opt/fabric/bin:$PATH \
    ADAPTER_PYTHON=/opt/fabric/bin/python \
    TMPDIR=/sandbox/tmp
LABEL org.nvidia.nemo-fabric.runtime-server.interface="2"
WORKDIR /sandbox
USER sandbox:sandbox
CMD ["fabric-agent-ctl", "serve"]
