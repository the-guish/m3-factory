# The task queue's base image. It names no cloud.
# Build it from the repository's root:
#
#     docker build -f components/task-queue/Dockerfile -t m3-task-queue .

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY components components
# The package and its locked dependencies alone, as wheels: the sources stay in this stage.
RUN uv sync --locked --no-dev --no-editable --package m3-task-queue

FROM python:3.12-slim
RUN useradd --system --uid 10001 --no-create-home m3
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER m3
EXPOSE 8080
# A long poll may still wait when the server stops: it gets five seconds to end.
CMD ["uvicorn", "m3_task_queue.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--timeout-graceful-shutdown", "5"]
