"""The adapter loader: picks the adapter of a port by the name in a variable.

Each adapter registers under the entry-point group of its port. A name without an installed
adapter stops the process at start, with the installed names in the error. The worker's queue has
no default adapter: whoever runs the worker alone installs one, and names it.

A name with a ``:`` is an import path instead, ``module:attribute``: an adapter in a module of
the image, which no package installed. A runner may be a plain ``async`` function of a task and
its deadline (``m3_core.runners``).
"""

from __future__ import annotations

import importlib
import inspect
import os
from collections.abc import Callable, Mapping
from importlib.metadata import entry_points
from typing import NamedTuple, cast

from m3_core.errors import AdapterNotFoundError
from m3_core.ports import Runner, SecretSource, TaskApi, TaskSource
from m3_core.runners import runner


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


def load[P](
    port: type[P], environ: Mapping[str, str] = os.environ, *, name: str | None = None
) -> Callable[..., P]:
    """The factory of the adapter that ``name`` names for this port, or else ``environ``.

    ``name`` serves a caller that picks the adapter itself, such as a neorc handler that names
    its runner. Without it, the port's variable names the adapter, or the port's default does.
    """
    group, variable, default = _CHOICES[port]
    if name:
        label = name
    else:
        name = environ.get(variable) or default
        label = f"{variable}={name}"
    if name is not None and ":" in name:
        return _wrapped(port, _imported(port, name, label))
    installed = {entry.name: entry for entry in entry_points(group=group)}
    names = ", ".join(sorted(installed)) or "none"
    if name is None:
        raise AdapterNotFoundError(
            f"{variable} names no {port.__name__} adapter, and the port has no default. "
            f"Installed: {names}."
        )
    if name not in installed:
        raise AdapterNotFoundError(
            f"{label}: no {port.__name__} adapter has this name. Installed: {names}."
        )
    return _wrapped(port, installed[name].load())


def _imported(port: type, path: str, label: str) -> object:
    """The attribute that ``module:attribute`` names, imported from the module."""
    module_name, _, attribute = path.partition(":")
    if not module_name or not attribute:
        raise AdapterNotFoundError(
            f"{label}: an import path of a {port.__name__} is module:attribute"
        )
    try:
        module = importlib.import_module(module_name)
    except ImportError as error:
        raise AdapterNotFoundError(f"{label}: {error}") from None
    found: object = module
    for part in attribute.split("."):
        try:
            found = getattr(found, part)
        except AttributeError:
            raise AdapterNotFoundError(
                f"{label}: the module {module_name} has no {attribute}"
            ) from None
    return found


def _wrapped[P](port: type[P], adapter: object) -> Callable[..., P]:
    """The factory of the adapter: a plain ``async`` function becomes a ``Runner``."""
    if port is Runner and inspect.iscoroutinefunction(adapter):
        return cast(Callable[..., P], runner(adapter))
    return cast(Callable[..., P], adapter)
