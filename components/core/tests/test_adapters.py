"""The adapter loader picks an adapter by the name in the port's variable."""

from __future__ import annotations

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
