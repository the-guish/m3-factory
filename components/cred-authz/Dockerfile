# cred-authz's base image. It names no cloud.
# Build it from the repository's root:
#
#     docker build -f components/cred-authz/Dockerfile -t m3-cred-authz .
#
# The image holds no certificate and no secret. A deployment mounts /etc/m3/tls/ and the folder of
# the secrets (docs/architecture/components.md, "Settings").

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY components components
# The package and its locked dependencies alone, as wheels: the sources stay in this stage.
RUN uv sync --locked --no-dev --no-editable --package m3-cred-authz

FROM python:3.12-slim
RUN useradd --system --uid 10001 --no-create-home m3
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER m3
EXPOSE 8443
CMD ["m3-cred-authz"]
