"""The screens of extensions: pages of a pack's own, which start runs of the pack's flows.

The console's image holds each pack's compiled ``ui/`` in a folder of its own, under the folder
that ``M3_FACTORY_CONSOLE_EXTENSIONS_DIR`` names (docs/architecture/extensions.md):

    <extensions>/<pack>/manifest.json
    <extensions>/<pack>/<screen>.js, and the files they import

The manifest lists the pack's screens:

    {"screens": [{"id": "word-count", "title": "Word count", "module": "word-count.ts",
                  "flows": ["acme_word_count"]}]}

- ``module`` is the screen's module, as its author wrote it: a ``.ts`` file is served as the
  ``.js`` its build made.
- ``flows`` are the flows the screen may start. The console starts no other flow for a screen.
- ``styles``, optional, are CSS files of the pack, which the console loads with the screen.
- ``menu``, optional and ``true`` by default, puts the screen on the console's menu. A screen
  with ``false`` opens from a link alone, such as a task's in My Queue, and may start no flow:
  its ``flows`` may then be empty or left out.

A manifest the console cannot read stops it at start, with the reason.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

URL_PATH = "/extensions"
"""Where the console serves the packs' files."""

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_FLOW = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class ExtensionError(ValueError):
    """A pack's manifest that the console cannot serve."""


@dataclass(frozen=True)
class Screen:
    pack: str
    id: str
    title: str
    module: str
    """The module's path in the pack's folder: a ``.js`` file."""
    flows: tuple[str, ...]
    styles: tuple[str, ...] = ()
    menu: bool = True
    """Whether the screen is on the console's menu. One that is not opens from a link alone."""

    @property
    def route(self) -> str:
        """The screen's route in the console's UI, after its ``#/``."""
        return f"x/{self.pack}/{self.id}"

    def described(self) -> dict[str, Any]:
        """The screen, as ``GET /api/extensions`` says it to the UI."""
        base = f"{URL_PATH}/{self.pack}"
        return {
            "pack": self.pack,
            "id": self.id,
            "title": self.title,
            "module": f"{base}/{self.module}",
            "styles": [f"{base}/{style}" for style in self.styles],
            "flows": list(self.flows),
            "menu": self.menu,
        }


@dataclass(frozen=True)
class Extensions:
    directory: Path | None = None
    screens: tuple[Screen, ...] = field(default=())

    @property
    def flows(self) -> frozenset[str]:
        """Every flow that a screen may start."""
        return frozenset(flow for screen in self.screens for flow in screen.flows)

    def screen(self, route: str) -> Screen | None:
        """The screen of this route, such as ``x/multi-review/ack``, or ``None``."""
        return next((s for s in self.screens if s.route == route), None)

    @classmethod
    def from_directory(cls, directory: Path) -> Extensions:
        """The screens of every pack in ``directory``. A folder without a manifest has none."""
        if not directory.is_dir():
            raise ExtensionError(f"{directory} is not a folder")
        screens: list[Screen] = []
        for pack in sorted(p for p in directory.iterdir() if p.is_dir()):
            manifest = pack / "manifest.json"
            if manifest.is_file():
                screens.extend(_screens(pack, manifest))
        seen: set[tuple[str, str]] = set()
        for screen in screens:
            if (screen.pack, screen.id) in seen:
                raise ExtensionError(f"{screen.pack}: the screen {screen.id} is listed twice")
            seen.add((screen.pack, screen.id))
        return cls(directory=directory, screens=tuple(screens))


def _screens(pack: Path, manifest: Path) -> list[Screen]:
    where = f"{pack.name}/manifest.json"
    if not _NAME.match(pack.name):
        raise ExtensionError(
            f"{pack.name}: a pack's name is lowercase letters, digits and '-', "
            "starting with a letter or a digit"
        )
    try:
        data = json.loads(manifest.read_text())
    except (OSError, ValueError) as error:
        raise ExtensionError(f"{where}: {error}") from None
    listed = data.get("screens") if isinstance(data, dict) else None
    if not isinstance(listed, list):
        raise ExtensionError(f"{where}: expected an object with a list of screens")
    return [_screen(pack, where, index, item) for index, item in enumerate(listed)]


def _screen(pack: Path, where: str, index: int, item: object) -> Screen:
    at = f"{where}: screens[{index}]"
    if not isinstance(item, dict):
        raise ExtensionError(f"{at}: expected an object")
    unknown = set(item) - {"id", "title", "module", "flows", "styles", "menu"}
    if unknown:
        raise ExtensionError(f"{at}: unknown fields {', '.join(sorted(unknown))}")
    screen_id, title, module = item.get("id"), item.get("title"), item.get("module")
    if not isinstance(screen_id, str) or not _NAME.match(screen_id):
        raise ExtensionError(f"{at}.id: lowercase letters, digits and '-'")
    if not isinstance(title, str) or not title.strip():
        raise ExtensionError(f"{at}.title: expected a text")
    menu = item.get("menu", True)
    if not isinstance(menu, bool):
        raise ExtensionError(f"{at}.menu: expected true or false")
    # A screen off the menu opens from a link, and may start no flow.
    flows = item.get("flows", None if menu else [])
    if (
        not isinstance(flows, list)
        or (menu and not flows)
        or not all(isinstance(f, str) and _FLOW.match(f) for f in flows)
    ):
        raise ExtensionError(f"{at}.flows: expected a list of flow names")
    styles = item.get("styles", [])
    if not isinstance(styles, list):
        raise ExtensionError(f"{at}.styles: expected a list of CSS files")
    return Screen(
        pack=pack.name,
        id=screen_id,
        title=title.strip(),
        module=_file(pack, f"{at}.module", module, compiled=True),
        flows=tuple(flows),
        styles=tuple(_file(pack, f"{at}.styles", style) for style in styles),
        menu=menu,
    )


def _file(pack: Path, at: str, path: object, *, compiled: bool = False) -> str:
    """A file of the pack's folder, by a plain relative path."""
    if not isinstance(path, str):
        raise ExtensionError(f"{at}: expected a path in the pack's ui/")
    parts = PurePosixPath(path).parts
    if (
        not parts
        or path.startswith("/")
        or any(p in {"..", "."} or p.startswith(".") for p in parts)
    ):
        raise ExtensionError(f"{at}: {path} is not a plain path in the pack's ui/")
    if compiled and path.endswith(".ts"):
        path = path[: -len(".ts")] + ".js"
    if compiled and not path.endswith(".js"):
        raise ExtensionError(f"{at}: {path} is not a .ts or .js module")
    if not (pack / path).is_file():
        raise ExtensionError(f"{at}: {pack.name}/{path} is not in the build")
    return path
