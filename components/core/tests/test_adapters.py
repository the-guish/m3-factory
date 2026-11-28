"""The adapter loader picks an adapter by the name in the port's variable."""

from __future__ import annotations

from importlib.metadata import EntryPoint

import pytest

from m3_core import (
    AdapterNotFoundError,
    Delivery,
    Runner,
    SecretSource,
    TaskSource,
    adapters,
)


@pytest.fixture(autouse=True)
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two deliveries and a secret source are installed, and no task source."""
    entries = [
        EntryPoint("inprocess", "collections:OrderedDict", "m3.deliveries"),
        EntryPoint("redis", "collections:ChainMap", "m3.deliveries"),
        EntryPoint("file", "collections:Counter", "m3.secret_sources"),
    ]

    def entry_points(*, group: str) -> list[EntryPoint]:
        return [entry for entry in entries if entry.group == group]

    monkeypatch.setattr(adapters, "entry_points", entry_points)


def test_the_default_adapter_loads_without_the_variable() -> None:
    assert adapters.load(Delivery, {}).__name__ == "OrderedDict"
    assert adapters.load(Delivery, {"M3_DELIVERY": ""}).__name__ == "OrderedDict"


def test_the_variable_names_the_adapter() -> None:
    assert adapters.load(Delivery, {"M3_DELIVERY": "redis"}).__name__ == "ChainMap"


def test_an_unknown_name_lists_the_installed_adapters() -> None:
    with pytest.raises(AdapterNotFoundError) as refused:
        adapters.load(Delivery, {"M3_DELIVERY": "sqs"})
    assert str(refused.value) == (
        "M3_DELIVERY=sqs: no Delivery adapter has this name. Installed: inprocess, redis."
    )


def test_a_port_without_adapters_says_none() -> None:
    with pytest.raises(AdapterNotFoundError, match=r"M3_TASK_SOURCE=http.*Installed: none"):
        adapters.load(TaskSource, {})


def test_the_runner_is_fabric_on_openshell_unless_the_variable_names_another() -> None:
    with pytest.raises(AdapterNotFoundError, match=r"M3_RUNNER=fabric-openshell.*Installed: none"):
        adapters.load(Runner, {})
    with pytest.raises(AdapterNotFoundError, match=r"M3_RUNNER=receipt: no Runner adapter"):
        adapters.load(Runner, {"M3_RUNNER": "receipt"})


def test_each_port_has_a_group_and_a_variable_of_its_own() -> None:
    assert adapters.load(SecretSource, {"M3_DELIVERY": "redis"}).__name__ == "Counter"
    with pytest.raises(AdapterNotFoundError, match=r"M3_SECRET_SOURCE=vault.*Installed: file\."):
        adapters.load(SecretSource, {"M3_SECRET_SOURCE": "vault"})
