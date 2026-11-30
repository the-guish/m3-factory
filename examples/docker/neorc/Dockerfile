# neorc's manager and scheduler, for the Compose project of the tests: neorc publishes no image,
# so this one builds neorc from the commit that the root pyproject.toml pins. It names no cloud.
# Build it from the repository's root:
#
#     docker build -f examples/docker/neorc/Dockerfile -t m3-neorc .
#
# A deployment runs neorc as neorc's own documentation says. m3-factory adds its flows
# (components/worker-neorc/flows/) and its worker (components/worker-neorc/).

# neorc's web UI, which the manager serves at /ui/. Its build needs Node.js 24 and git.
FROM node:24-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_INSTALL_DIR=/opt/python
# The commit of neorc in the root pyproject.toml. neorc's own lock pins oneberth-access.
ARG NEORC_REPOSITORY=https://github.com/open-shipyard/neorc
ARG NEORC_REV=dda1bcb2c1fa40b4f8f8eb8fab134252e545e93c
RUN git init --quiet /src/neorc \
    && git -C /src/neorc fetch --quiet --depth 1 "$NEORC_REPOSITORY" "$NEORC_REV" \
    && git -C /src/neorc checkout --quiet --detach FETCH_HEAD
WORKDIR /src/neorc
# The manager with its UI, its SQLite and PostgreSQL stores, and the HTTP clients of the
# scheduler and the CLI. The UI's wheel builds the UI from neorc's own sources.
# neorc's own lock, as wheels: an editable install would skip the UI's build.
ENV UV_PROJECT_ENVIRONMENT=/app/.venv
RUN uv python install 3.12 \
    && uv sync --python 3.12 --locked --no-dev --no-editable --package neorc \
        --extra manager --extra postgres --extra http

FROM debian:bookworm-slim
RUN useradd --system --uid 10001 --create-home m3 && mkdir /data && chown m3 /data
COPY --from=build /opt/python /opt/python
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER m3
WORKDIR /data
EXPOSE 8420
CMD ["neorc", "--help"]
