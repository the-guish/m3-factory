"""Fixtures shared by every component's tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from console_testing import CATALOG, NEORC_URL, NOW, TOKEN, FakeNeorc, client_for

from m3_console import Settings, create_app

# The fixtures of cred-authz's tests live with their helpers, in tests/support/.
pytest_plugins = ["authz_testing"]


# The console's: a stand-in UI folder, and the console before a stand-in neorc manager.


@pytest.fixture
def static(tmp_path: Path) -> Path:
    """What a UI folder holds: an index.html naming a script."""
    (tmp_path / "index.html").write_text(
        '<!doctype html><script type="module" src="app.js"></script><main id="view"></main>'
    )
    (tmp_path / "app.js").write_text("console.log('ui')")
    return tmp_path


@pytest.fixture
def fake_neorc() -> FakeNeorc:
    return FakeNeorc()


@pytest.fixture
async def console(fake_neorc: FakeNeorc, static: Path) -> AsyncIterator[httpx.AsyncClient]:
    """The console, configured with the stand-in manager and the tests' catalog, serving the
    stand-in UI."""
    app = create_app(
        Settings(
            neorc_url=NEORC_URL,
            neorc_token=TOKEN,
            neorc_ui_url="https://neorc.example",
            catalog=CATALOG,
        ),
        ui=static,
        transport=httpx.MockTransport(fake_neorc.handle),
        clock=lambda: NOW,
    )
    async for c in client_for(app):
        yield c
