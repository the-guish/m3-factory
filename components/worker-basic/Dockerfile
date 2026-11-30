# A neorc worker without an agent: neorc's worker, with the executables and the Python handlers
# that an image of an extension adds to its code location (docs/architecture/extensions.md). It
# holds no Fabric and no OpenShell. Build it from the repository's root:
#
#     docker build -f components/worker-basic/Dockerfile -t m3-worker-basic .

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
# uv builds neorc from a commit of its repository (the root pyproject.toml), with git.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY components components
RUN uv sync --locked --no-dev --no-editable --package m3-worker-basic

FROM python:3.12-slim
RUN useradd --system --uid 10001 --create-home m3
COPY --from=build /app/.venv /app/.venv
# The code location, with its executables/ for the images that start from this one.
COPY components/worker-basic/neorc-code /app/neorc-code
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER m3
CMD ["m3-worker-basic"]
