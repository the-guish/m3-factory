# The neorc worker: neorc's own loop, with m3-factory's runner as its handler
# (docs/architecture/ports-and-adapters.md, "The neorc worker"). It starts from the worker's image,
# which holds Fabric's OpenShell provider, and adds neorc and the code location of the handlers.
# It names no cloud. Build the worker's image first, then this one, from the repository's root:
#
#     docker build -f components/worker/Dockerfile -t m3-worker .
#     docker build -f components/worker-neorc/Dockerfile -t m3-worker-neorc .
ARG WORKER_IMAGE=m3-worker

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
# uv builds neorc from a commit of its repository (the root pyproject.toml), with git.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY components components
# The worker's packages, and neorc's, with their locked dependencies, as wheels.
RUN uv sync --locked --no-dev --no-editable --package m3-worker-neorc

FROM ${WORKER_IMAGE}
USER root
# The environment of this package takes the place of the worker's: the same lock, and neorc.
RUN rm -rf /app/.venv
COPY --from=build /app/.venv /app/.venv
# The code location: the handlers that the flows of components/worker-neorc/flows/ name.
COPY components/worker-neorc/neorc-code /app/neorc-code
USER m3
CMD ["m3-worker-neorc"]
