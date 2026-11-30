# The console's base image: its web UI, and the service that serves it and starts neorc runs.
# It names no cloud. Build it from the repository's root:
#
#     docker build -f components/console/Dockerfile -t m3-console .
#
# With the screens of the extensions' packs, a folder of packs as the build context
# `extensions` (docs/architecture/extensions.md):
#
#     docker build -f components/console/Dockerfile --build-context extensions=extensions \
#         -t m3-console .

# The packs of the extensions: none, unless the build context `extensions` replaces this stage.
FROM scratch AS extensions

# Each pack's ui/, compiled: TypeScript to ES modules, the other files as they are.
FROM node:24-bookworm-slim AS extensions-ui
COPY components/console/extensions /m3-console
COPY --from=extensions / /packs
RUN mkdir -p /packs && sh /m3-console/build.sh /packs /out

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
# uv builds oneberth-access from a commit of its repository (the root pyproject.toml), with git.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY components components
# The package and its locked dependencies alone, as wheels: the sources stay in this stage. The
# UI's files ship in the wheel.
RUN uv sync --locked --no-dev --no-editable --package m3-console

FROM python:3.12-slim
RUN useradd --system --uid 10001 --no-create-home m3
COPY --from=build /app/.venv /app/.venv
COPY --from=extensions-ui /out /app/extensions
# Every interface of the container: its network is the fence. Outside one, the console listens on
# 127.0.0.1 alone.
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 M3_FACTORY_CONSOLE_HOST=0.0.0.0 \
    M3_FACTORY_CONSOLE_EXTENSIONS_DIR=/app/extensions
USER m3
EXPOSE 8081
HEALTHCHECK --interval=30s --timeout=3s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/health')"]
CMD ["m3-console"]
