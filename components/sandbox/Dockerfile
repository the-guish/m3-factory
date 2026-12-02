# The image of a worker's sandbox: NeMo Fabric's runtime server, and the three harnesses with
# their Fabric adapters. It names no cloud, and holds no address of cred-proxy.
# Build it from the repository's root:
#
#     docker build -f components/sandbox/Dockerfile -t m3-sandbox .
#
# FABRIC_VERSION is the version of nemo-fabric-runtime in components/worker/pyproject.toml: the
# worker's SDK and the sandbox's runtime server are one release.
#
# Claude Code's adapter comes from a fork of that release, whose adapter resumes sessions, at
# CLAUDE_ADAPTER_COMMIT. The worker's catalog of descriptors is the same commit's (the root
# pyproject.toml): change both together.

ARG FABRIC_VERSION=0.7.0
ARG CLAUDE_ADAPTER_REPOSITORY=https://github.com/the-guish/nemo-fabric
ARG CLAUDE_ADAPTER_COMMIT=6c0a735a6b153363759ee4e5d9484f4c3cb020b6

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
ARG CLAUDE_ADAPTER_REPOSITORY
ARG CLAUDE_ADAPTER_COMMIT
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
# `harness` extra brings the harness's SDK at the version that the adapter pins. Claude Code's
# comes from the fork's commit, with git; its version is still FABRIC_VERSION, and the packages
# that it needs, the adapters' contract and common code, come from PyPI.
RUN uv venv /opt/fabric \
    && uv pip install --no-cache --python /opt/fabric/bin/python \
        "nemo-fabric-runtime==${FABRIC_VERSION}" \
        "nemo-fabric-adapters-claude[harness] @ git+${CLAUDE_ADAPTER_REPOSITORY}@${CLAUDE_ADAPTER_COMMIT}#subdirectory=adapters/python/claude" \
        "nemo-fabric-adapters-codex[harness]==${FABRIC_VERSION}" \
    && test "$(/opt/fabric/bin/python -c 'from importlib.metadata import version; print(version("nemo-fabric-adapters-claude"))')" = "${FABRIC_VERSION}"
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
