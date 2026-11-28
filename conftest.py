"""Fixtures shared by every component's tests.

The task queue's tests run against a real PostgreSQL. ``M3_TEST_DATABASE_URL`` names a server of
your own. Without it, the session starts a private server with ``pgserver``, so
``uv sync && uv run pytest`` needs no Docker and no system PostgreSQL.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import asyncpg
import httpx
import pytest
from console_testing import QUEUE_URL, TOKEN, FakeQueue, client_for
from fastapi import FastAPI
from queue_testing import ADMIN_TOKEN, WORKER_TOKEN, Clock, client, make_app

from m3_console import Settings, create_app
from m3_task_queue.queue import TaskQueue

DATABASE_URL_ENV = "M3_TEST_DATABASE_URL"

# The fixtures of cred-authz's tests live with their helpers, in tests/support/.
pytest_plugins = ["authz_testing"]


@pytest.fixture(scope="session")
def database_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A PostgreSQL to test against: from the environment, or started for the session."""
    configured = os.environ.get(DATABASE_URL_ENV)
    if configured:
        yield configured
        return
    pgserver = pytest.importorskip(
        "pgserver", reason=f"no PostgreSQL: set {DATABASE_URL_ENV} or install pgserver"
    )
    server = pgserver.get_server(str(tmp_path_factory.mktemp("pgdata")), cleanup_mode="stop")
    try:
        yield str(server.get_uri())
    finally:
        server.cleanup()


@pytest.fixture
async def database(database_url: str) -> str:
    """The database's URL, without the task queue's table: a server that starts creates it."""
    db = await asyncpg.connect(database_url)
    try:
        await db.execute("DROP TABLE IF EXISTS m3_tasks")
    finally:
        await db.close()
    return database_url


@pytest.fixture
def clock() -> Clock:
    """The task queue's clock, in the test's hand. It starts at 2026-01-01T00:00:00Z."""
    return Clock()


@pytest.fixture
async def app(database: str, clock: Clock) -> AsyncIterator[FastAPI]:
    """The task queue's server, started on an empty database."""
    app = make_app(database, clock)
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
def queue(app: FastAPI) -> TaskQueue:
    queue: TaskQueue = app.state.queue
    return queue


@pytest.fixture
async def admin(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client(app, ADMIN_TOKEN) as admin:
        yield admin


@pytest.fixture
async def worker(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client(app, WORKER_TOKEN) as worker:
        yield worker


# The console's: a stand-in UI folder, and the console before a stand-in task queue.


@pytest.fixture
def static(tmp_path: Path) -> Path:
    """What a UI folder holds: an index.html naming a script."""
    (tmp_path / "index.html").write_text(
        '<!doctype html><script type="module" src="app.js"></script><main id="view"></main>'
    )
    (tmp_path / "app.js").write_text("console.log('ui')")
    return tmp_path


@pytest.fixture
def fake_queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
async def console(fake_queue: FakeQueue, static: Path) -> AsyncIterator[httpx.AsyncClient]:
    """The console, configured with the stand-in task queue, serving the stand-in UI."""
    app = create_app(
        Settings(queue_url=QUEUE_URL, queue_token=TOKEN),
        ui=static,
        transport=httpx.MockTransport(fake_queue.handle),
    )
    async for c in client_for(app):
        yield c
