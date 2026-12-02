"""The Python tasks of a folder of extension packs, gathered into one code location.

Each pack's ``functions/`` holds Python modules: a ``.py`` file, or a folder that is a package.
The functions worker runs every pack's tasks, so the build copies every pack's modules to the
root of one code location, where neorc's worker finds a handler ``module:function``
(docs/architecture/extensions.md, "The functions worker").

A module's name is a Python identifier, and one pack alone holds it: a pack names its modules
after itself, such as ``sec_triage_functions``. ``executables`` is the code location's folder of
executables, so no module takes its name.

    python -m m3_worker_basic.packs <folder of packs> <code location>

copies the modules, refuses a clash before it copies anything, then imports each module, so a
module that does not import fails the build rather than a task.
"""

from __future__ import annotations

import importlib
import shutil
import sys
from pathlib import Path

FUNCTIONS = "functions"
"""The folder of a pack that holds its Python tasks."""

RESERVED = frozenset({"executables"})
"""Names of the code location that no module takes."""


class PackFunctionsError(ValueError):
    """A pack's module that the code location cannot hold: a wrong name, or a clash."""


def pack_functions(packs: Path) -> dict[str, Path]:
    """Every module of the packs' ``functions/``, by its name, with its path.

    Raises ``PackFunctionsError`` naming each module that is no identifier, takes a reserved
    name, or that two packs both hold.
    """
    found: dict[str, Path] = {}
    owners: dict[str, str] = {}
    problems: list[str] = []
    for folder in sorted(packs.glob(f"*/{FUNCTIONS}")):
        if not folder.is_dir():
            continue
        pack = folder.parent.name
        for path in sorted(folder.iterdir()):
            name = _module_name(path)
            if name is None:
                continue
            where = f"{pack}/{FUNCTIONS}/{path.name}"
            if not name.isidentifier():
                problems.append(f"{where}: {name!r} is no Python module's name")
            elif name in RESERVED:
                problems.append(f"{where}: {name!r} is the code location's own folder")
            elif name in found:
                problems.append(f"{where}: the pack {owners[name]} holds the module {name!r} too")
            else:
                found[name] = path
                owners[name] = pack
    if problems:
        raise PackFunctionsError("; ".join(problems))
    return found


def _module_name(path: Path) -> str | None:
    """The module a path of ``functions/`` holds: a ``.py`` file, or a package's folder."""
    if path.name.startswith((".", "_")) and path.name != "__init__.py":
        return None
    if path.is_file() and path.suffix == ".py":
        return path.stem
    if path.is_dir() and (path / "__init__.py").is_file():
        return path.name
    return None


def install_functions(packs: Path, code_location: Path) -> list[str]:
    """Copy every pack's modules to the root of ``code_location``. Returns their names.

    Nothing is copied when a module clashes, or when ``code_location`` already holds a name.
    """
    modules = pack_functions(packs)
    taken = [
        name
        for name in modules
        if (code_location / f"{name}.py").exists() or (code_location / name).exists()
    ]
    if taken:
        raise PackFunctionsError(f"{code_location} already holds {', '.join(sorted(taken))}")
    code_location.mkdir(parents=True, exist_ok=True)
    for name, path in modules.items():
        if path.is_dir():
            shutil.copytree(path, code_location / name, ignore=_CACHES)
        else:
            shutil.copy2(path, code_location / path.name)
    return sorted(modules)


_CACHES = shutil.ignore_patterns("__pycache__", "*.pyc")


def main(argv: list[str]) -> None:
    if len(argv) != 2:
        raise SystemExit("usage: python -m m3_worker_basic.packs <folder of packs> <code location>")
    packs, code_location = Path(argv[0]), Path(argv[1])
    try:
        names = install_functions(packs, code_location)
    except PackFunctionsError as error:
        raise SystemExit(f"the packs' functions: {error}") from None
    sys.path.insert(0, str(code_location))
    for name in names:
        importlib.import_module(name)
    print("functions:", *names)


if __name__ == "__main__":
    main(sys.argv[1:])
