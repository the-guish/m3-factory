"""A neorc task, handed to a ``Runner``: the handlers of every flow of m3-factory use this.

A handler of the code location builds the task's inputs from its flow's, and calls
``run_task``. The runner's result is the neorc task's result. The runner's error fails the neorc
task. The runner's usage is the neorc task's metadata, as ``{"usage": ...}``, whether the task
succeeds or fails: an ETL reads it from neorc, with the task's run.

A task may name its runner, by one of the names this worker offers
(docs/architecture/ports-and-adapters.md, "A runner of your own"):

- each runner that a package installed under ``m3.runners``: ``fabric-openshell`` and
  ``receipt`` of m3-worker, and any other package's;
- each runner of the image's own, that ``M3_RUNNERS`` lists as ``name=module:attribute``: a
  ``Runner`` class or a plain ``async`` function of a task and its deadline;
- each runner of a pack, in the folder that ``M3_RUNNER_PACKS`` names: each
  ``<pack>/runners/runners.toml`` lists its pack's runners, as ``name = "module:attribute"`` in
  its table ``[runners]``, and the pack's ``runners/`` goes on the import path.

``M3_RUNNERS`` may replace an installed runner: the image's owner chooses it. A pack offers names
of its own alone: a pack's name that another runner already offers stops the worker's runners
from loading, so that no task runs on a runner that another one shadows.

A task's inputs come from whoever starts its run, so a task names a runner of that list alone,
never an import path. A task that names none gets the runner of ``M3_RUNNER``: a name of the
list, or an import path that the image's owner chose. ``fabric-openshell`` by default.

A runner keeps what it holds between two tasks, such as the worker's sandbox. So the process
makes each runner at the first task that names it, and every later task calls the same one.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import tomllib
from collections.abc import Mapping
from datetime import datetime
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from neorc_core import TaskFailedError, TaskResult

from m3_core import AdapterNotFoundError, M3Error, Outcome, Runner, Task, adapters

RUNNERS_ENV = "M3_RUNNERS"
"""The image's own runners, as ``name=module:attribute``, split by commas."""

PACKS_ENV = "M3_RUNNER_PACKS"
"""A folder of packs, each with the runners of its ``runners/runners.toml``."""

_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")

_runners: dict[str | None, Runner] = {}
_making = asyncio.Lock()


class RunFailedError(M3Error, TaskFailedError):
    """The run of the task ended with an error. neorc fails the task with the message.

    ``usage`` is what the run spent before it failed, and neorc stores it as the task's metadata.
    neorc's error names the class before the message, as it names any other exception.
    """

    def __init__(self, error: str, *, usage: Any = None) -> None:
        TaskFailedError.__init__(self, error, metadata=_metadata(usage))
        self.usage = usage
        # The error that neorc stores: str() of the exception stays the bare error.
        self.message = f"{type(self).__name__}: {error}"


class RunnerRefusedError(RunFailedError):
    """The task names a runner that this worker does not offer."""


def runner_names(environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The runners a task may name, each with what loads it: its name under ``m3.runners``, or
    the import path that ``M3_RUNNERS`` or a pack of ``M3_RUNNER_PACKS`` gives it. A wrong
    setting, or a pack's name that another runner offers, raises ``AdapterNotFoundError``."""
    offered = {entry.name: entry.name for entry in entry_points(group="m3.runners")}
    where = dict.fromkeys(offered, "an installed package, under m3.runners")
    for item in environ.get(RUNNERS_ENV, "").split(","):
        if not item.strip():
            continue
        name, equals, path = (part.strip() for part in item.partition("="))
        if not equals or not _valid(name, path):
            raise AdapterNotFoundError(
                f"{RUNNERS_ENV}: {item.strip()!r} is not name=module:attribute, with a name of "
                "lowercase letters, digits, '.', '_' and '-'"
            )
        offered[name] = path
        where[name] = RUNNERS_ENV
    packs = environ.get(PACKS_ENV, "")
    if packs:
        for pack, runners in pack_runners(Path(packs)).items():
            for name, path in runners.items():
                _offer(offered, where, name, path, f"the pack {pack}")
    return offered


def pack_runners(packs: Path) -> dict[str, dict[str, str]]:
    """The runners of each pack of the folder ``packs``, by the pack's name: those that its
    ``runners/runners.toml`` lists. Each pack's ``runners/`` goes on the import path.

    A wrong file, or a module that two packs both hold, raises ``AdapterNotFoundError``.
    """
    found: dict[str, dict[str, str]] = {}
    modules: dict[str, str] = {}
    for listing in sorted(packs.glob("*/runners/runners.toml")):
        folder = listing.parent
        pack = folder.parent.name
        try:
            table = tomllib.loads(listing.read_text()).get("runners", {})
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            raise AdapterNotFoundError(f"{pack}/runners/runners.toml: {error}") from error
        if not isinstance(table, dict) or not all(
            isinstance(path, str) and _valid(name, path) for name, path in table.items()
        ):
            raise AdapterNotFoundError(
                f'{pack}/runners/runners.toml: [runners] holds name = "module:attribute", '
                "with names of lowercase letters, digits, '.', '_' and '-'"
            )
        for module in _modules_of(folder):
            if module in modules:
                raise AdapterNotFoundError(
                    f"the packs {modules[module]} and {pack} both hold the module {module}: "
                    "name a pack's modules after the pack"
                )
            modules[module] = pack
        found[pack] = dict(table)
        if str(folder) not in sys.path:
            sys.path.append(str(folder))
    return found


def _valid(name: str, path: str) -> bool:
    module, colon, attribute = path.partition(":")
    return bool(_NAME.match(name) and module and colon and attribute)


def _offer(offered: dict[str, str], where: dict[str, str], name: str, path: str, by: str) -> None:
    if name in offered:
        raise AdapterNotFoundError(f"runner {name}: both {where[name]} and {by} offer it")
    offered[name] = path
    where[name] = by


def _modules_of(folder: Path) -> set[str]:
    """The top-level modules of a folder on the import path: its ``.py`` files and packages."""
    return {
        child.stem if child.is_file() else child.name
        for child in folder.iterdir()
        if (child.is_file() and child.suffix == ".py")
        or (child.is_dir() and (child / "__init__.py").is_file())
    }


def use_runner(runner: Runner | None, name: str | None = None) -> None:
    """Run the next tasks that name ``name`` with ``runner``, in place of the one it names.

    ``None`` as the name is the runner of the tasks that name none, which ``M3_RUNNER`` names.
    For a test, or a process that makes its runner itself. ``None`` as the runner forgets it,
    and the next task makes it again.
    """
    if runner is None:
        _runners.pop(name or None, None)
    else:
        _runners[name or None] = runner


async def close_runner() -> None:
    """End what every runner keeps, sandboxes included, and forget the runners."""
    runners = list(_runners.values())
    _runners.clear()
    for runner in runners:
        await runner.close()


async def the_runner(name: str | None = None) -> Runner:
    """The runner that ``name`` names, or ``M3_RUNNER``'s without a name, made at its first use.

    A name that this worker does not offer raises ``RunnerRefusedError``. A runner that does not
    load raises ``AdapterNotFoundError``. Either fails this task, and the next task that names
    the runner tries again.
    """
    key = name or None
    async with _making:
        runner = _runners.get(key)
        if runner is None:
            runner = _runners[key] = _make(key)
        return runner


def _make(name: str | None) -> Runner:
    offered = runner_names()
    if name is None:
        # The image's owner chose M3_RUNNER: a name of the list, or any import path.
        chosen = os.environ.get("M3_RUNNER") or ""
        if chosen in offered:
            return adapters.load(Runner, name=offered[chosen])()
        return adapters.load(Runner)()
    if name not in offered:
        raise RunnerRefusedError(
            f"runner={name}: this worker offers no such runner. "
            f"It offers: {', '.join(sorted(offered)) or 'none'}."
        )
    return adapters.load(Runner, name=offered[name])()


async def run_task(
    inputs: Any,
    *,
    run_id: str,
    deadline: datetime,
    runner: str | None = None,
    failed: type[RunFailedError] = RunFailedError,
    task_id: str = "",
    attempt: int = 1,
) -> Any:
    """Run the task with these inputs on the runner that ``runner`` names, and return its result.

    ``runner`` is a name this worker offers (``runner_names``); ``None`` or empty is the runner
    of ``M3_RUNNER``. ``run_id`` is the neorc run's id. ``task_id`` is the neorc task's id, and
    names the task: an empty one is the run's id. ``attempt`` counts the task's runs, from 1: a
    task that runs twice, after a lost lease, has the same id and the next attempt.
    ``deadline`` ends the run.

    A run that reports its usage returns its result in neorc's ``TaskResult``, with the usage as
    the task's metadata. A run without usage returns the bare result.

    Raises ``failed``, ``RunFailedError`` by default, with the run's error and its usage, and
    ``RunnerRefusedError`` for a runner the worker does not offer.
    """
    outcome = await run_outcome(
        inputs, run_id=run_id, deadline=deadline, runner=runner, task_id=task_id, attempt=attempt
    )
    if outcome.error is not None:
        raise failed(outcome.error, usage=outcome.usage)
    if outcome.usage is None:
        return outcome.result
    return TaskResult(outcome.result, metadata=_metadata(outcome.usage))


async def run_outcome(
    inputs: Any,
    *,
    run_id: str,
    deadline: datetime,
    runner: str | None = None,
    task_id: str = "",
    attempt: int = 1,
) -> Outcome:
    """Run the task as ``run_task`` does, and return the runner's whole outcome: its result or
    its error, and its usage."""
    task = Task(
        id=task_id or run_id, run_id=run_id, attempt=attempt, inputs=inputs, deadline=deadline
    )
    return await (await the_runner(runner)).run(task, deadline)


def _metadata(usage: Any) -> Any:
    """The neorc task's metadata of a run's usage: none without usage."""
    return None if usage is None else {"usage": usage}
