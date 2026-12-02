# The worker's base image. It names no cloud.
# Build it from the repository's root:
#
#     docker build -f components/worker/Dockerfile -t m3-worker .

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
# uv builds the catalog of Fabric's adapters from a commit of its repository (the root
# pyproject.toml), with git.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY components components
# The package and its locked dependencies alone, as wheels: the sources stay in this stage.
RUN uv sync --locked --no-dev --no-editable --package m3-worker

# Fabric's OpenShell provider, which the SDK starts for every call to the gateway. Fabric
# publishes no binary of it, so this stage builds it from Fabric's source. FABRIC_VERSION is the
# version of nemo-fabric-runtime in components/worker/pyproject.toml.
FROM rust:1.97-bookworm AS fabric-provider
ARG FABRIC_VERSION=0.7.0
RUN git clone --depth 1 --branch "v${FABRIC_VERSION}" \
        https://github.com/NVIDIA/NeMo-Fabric /src/fabric
WORKDIR /src/fabric
RUN cargo build --release --locked --package nemo-fabric-openshell-provider

FROM python:3.12-slim
# A home of its own: the SDKs of Fabric and OpenShell keep their state under it.
RUN useradd --system --uid 10001 --create-home m3
COPY --from=build /app/.venv /app/.venv
COPY --from=fabric-provider /src/fabric/target/release/fabric-environment-openshell \
    /usr/local/bin/fabric-environment-openshell
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER m3
CMD ["m3-worker"]
