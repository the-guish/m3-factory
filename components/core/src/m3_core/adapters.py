"""The adapter loader: picks the adapter of a port by the name in a variable.

Each adapter registers under the entry-point group of its port. A name without an installed
adapter stops the process at start, with the installed names in the error. The worker's queue has
no default adapter: whoever runs the worker alone installs one, and names it.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from importlib.metadata import entry_points
from typing import NamedTuple, cast

from m3_core.errors import AdapterNotFoundError
from m3_core.ports import Runner, SecretSource, TaskApi, TaskSource


class _Choice(NamedTuple):
    group: str
    variable: str
    default: str | None


_CHOICES: dict[type, _Choice] = {
    TaskApi: _Choice("m3.task_apis", "M3_TASK_API", None),
    TaskSource: _Choice("m3.task_sources", "M3_TASK_SOURCE", None),
    Runner: _Choice("m3.runners", "M3_RUNNER", "fabric-openshell"),
    SecretSource: _Choice("m3.secret_sources", "M3_SECRET_SOURCE", "file"),
}


def load[P](port: type[P], environ: Mapping[str, str] = os.environ) -> Callable[..., P]:
    """The factory of the adapter that ``environ`` names for this port."""
    group, variable, default = _CHOICES[port]
    name = environ.get(variable) or default
    installed = {entry.name: entry for entry in entry_points(group=group)}
    names = ", ".join(sorted(installed)) or "none"
    if name is None:
        raise AdapterNotFoundError(
            f"{variable} names no {port.__name__} adapter, and the port has no default. "
            f"Installed: {names}."
        )
    if name not in installed:
        raise AdapterNotFoundError(
            f"{variable}={name}: no {port.__name__} adapter has this name. Installed: {names}."
        )
    return cast(Callable[..., P], installed[name].load())
