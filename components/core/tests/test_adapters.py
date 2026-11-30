"""The adapter loader picks an adapter by the name in the port's variable."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from importlib.metadata import EntryPoint

import pytest

from m3_core import (
    AdapterNotFoundError,
    Runner,
    SecretSource,
    TaskApi,
    TaskSource,
    adapters,
)

DEADLINE = datetime(2100, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two secret sources and a runner are installed, and no adapter of a worker's queue."""
    entries = [
        EntryPoint("file", "collections:OrderedDict", "m3.secret_sources"),
        EntryPoint("vault", "collections:ChainMap", "m3.secret_sources"),
        EntryPoint("receipt", "collections:Counter", "m3.runners"),
    ]

    def entry_points(*, group: str) -> list[EntryPoint]:
        return [entry for entry in entries if entry.group == group]

    monkeypatch.setattr(adapters, "entry_points", entry_points)


def test_the_default_adapter_loads_without_the_variable() -> None:
    assert adapters.load(SecretSource, {}).__name__ == "OrderedDict"
    assert adapters.load(SecretSource, {"M3_SECRET_SOURCE": ""}).__name__ == "OrderedDict"


def test_the_variable_names_the_adapter() -> None:
    assert adapters.load(SecretSource, {"M3_SECRET_SOURCE": "vault"}).__name__ == "ChainMap"


def test_an_unknown_name_lists_the_installed_adapters() -> None:
    with pytest.raises(AdapterNotFoundError) as refused:
        adapters.load(SecretSource, {"M3_SECRET_SOURCE": "aws"})
    assert str(refused.value) == (
        "M3_SECRET_SOURCE=aws: no SecretSource adapter has this name. Installed: file, vault."
    )


@pytest.mark.parametrize(
    ("port", "variable"), [(TaskApi, "M3_TASK_API"), (TaskSource, "M3_TASK_SOURCE")]
)
def test_a_workers_queue_has_no_default_adapter(port: type, variable: str) -> None:
    with pytest.raises(AdapterNotFoundError) as refused:
        adapters.load(port, {})
    assert str(refused.value) == (
        f"{variable} names no {port.__name__} adapter, and the port has no default. "
        "Installed: none."
    )
    with pytest.raises(AdapterNotFoundError, match=f"{variable}=redis: no {port.__name__}"):
        adapters.load(port, {variable: "redis"})


def test_the_runner_is_fabric_on_openshell_unless_the_variable_names_another() -> None:
    with pytest.raises(
        AdapterNotFoundError, match=r"M3_RUNNER=fabric-openshell.*Installed: receipt\."
    ):
        adapters.load(Runner, {})
    assert adapters.load(Runner, {"M3_RUNNER": "receipt"}).__name__ == "Counter"


def test_each_port_has_a_group_and_a_variable_of_its_own() -> None:
    assert adapters.load(SecretSource, {"M3_RUNNER": "receipt"}).__name__ == "OrderedDict"
    with pytest.raises(AdapterNotFoundError, match=r"M3_TASK_SOURCE=file"):
        adapters.load(TaskSource, {"M3_TASK_SOURCE": "file"})


def test_an_import_path_names_an_adapter_that_no_package_installed() -> None:
    assert adapters.load(SecretSource, {"M3_SECRET_SOURCE": "collections:deque"}).__name__ == (
        "deque"
    )
    assert adapters.load(Runner, {"M3_RUNNER": "collections:Counter"}).__name__ == "Counter"


def test_a_name_given_takes_the_place_of_the_variable() -> None:
    environ = {"M3_RUNNER": "receipt"}
    assert adapters.load(Runner, environ, name="collections:deque").__name__ == "deque"
    with pytest.raises(AdapterNotFoundError) as refused:
        adapters.load(Runner, environ, name="acme")
    assert str(refused.value) == ("acme: no Runner adapter has this name. Installed: receipt.")


@pytest.mark.parametrize(
    ("path", "says"),
    [
        ("no_such_module_here:run", "M3_RUNNER=no_such_module_here:run: No module named"),
        ("collections:no_such_thing", "the module collections has no no_such_thing"),
        (":run", "an import path of a Runner is module:attribute"),
        ("collections:", "an import path of a Runner is module:attribute"),
    ],
)
def test_a_wrong_import_path_says_what_is_wrong(path: str, says: str) -> None:
    with pytest.raises(AdapterNotFoundError, match=says):
        adapters.load(Runner, {"M3_RUNNER": path})


async def test_an_async_function_is_a_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    from m3_core import Outcome, Task

    async def count(task: Task, deadline: datetime) -> Outcome:
        """Counts the inputs."""
        return Outcome(result=len(task.inputs))

    module = types.ModuleType("acme_counting")
    module.count = count  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "acme_counting", module)

    runner = adapters.load(Runner, {"M3_RUNNER": "acme_counting:count"})()

    assert isinstance(runner, Runner)
    assert type(runner).__name__ == "count"
    assert type(runner).__doc__ == "Counts the inputs."
    task = Task(id="t", inputs={"a": 1, "b": 2}, deadline=DEADLINE)
    assert await runner.run(task, DEADLINE) == Outcome(result=2)
    await runner.close()
