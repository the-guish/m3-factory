"""The console's web UI, and how the service serves it.

As neorc's manager does: the UI lives under ``/ui/``, the root leads there, and the page is
never cached stale. The UI has no build step, so its files ship in this package as they
are, with no second distribution and no build hook.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

STATIC = Path(__file__).parent / "static"
"""Where the UI's files live in the package."""


def static_dir(directory: Path = STATIC) -> Path:
    """``directory``, once it holds the UI's ``index.html``.

    Raises ``FileNotFoundError`` naming the fix otherwise, as for an ``M3_FACTORY_CONSOLE_UI_DIR``
    that names the wrong folder.
    """
    if not (directory / "index.html").is_file():
        raise FileNotFoundError(
            f"{directory} holds no index.html: point M3_FACTORY_CONSOLE_UI_DIR at the folder of "
            "the UI, or unset it to serve the UI in the package"
        )
    return directory


class _UiFiles(StaticFiles):
    """Static files that the browser checks again on every load.

    The files have no hash in their names, so each answer is ``no-cache``: the browser
    keeps a copy, and asks with its ETag whether the copy still holds.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["cache-control"] = "no-cache"
        return response


def mount_ui(app: FastAPI, directory: Path, path: str = "/ui") -> None:
    """Serve the UI in ``directory`` under ``path``, and lead the root there.

    The UI routes with the URL's hash (``/ui/#/tasks``), so it needs no fallback route.
    """
    files = _UiFiles(directory=static_dir(directory), html=True)
    app.mount(path, files, name="ui")

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        # Relative, so the redirect holds under a path prefix too.
        return RedirectResponse(f"{path.strip('/')}/", status_code=307)


def mount_extensions(app: FastAPI, directory: Path, path: str) -> None:
    """Serve the extensions' compiled screens in ``directory`` under ``path``."""
    app.mount(path, _UiFiles(directory=directory), name="extensions")
