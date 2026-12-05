"""The worker reads its settings from variables, and stops at start on a wrong one."""

from __future__ import annotations

from pathlib import Path

import pytest
from fabric_testing import settings_file

from m3_core import AdapterNotFoundError, Runner, TaskApi, TaskSource, adapters
from m3_worker.__main__ import main, max_concurrency
from m3_worker.fabric import FabricOpenShellRunner
from m3_worker.runner import ReceiptRunner
from m3_worker.settings import SETTINGS_VARIABLE, Settings


def test_the_worker_runs_one_task_at_a_time_by_default() -> None:
    assert max_concurrency({}) == 1
    assert max_concurrency({"M3_FACTORY_WORKER_MAX_CONCURRENCY": ""}) == 1


def test_the_variable_sets_the_most_tasks_in_parallel() -> None:
    assert max_concurrency({"M3_FACTORY_WORKER_MAX_CONCURRENCY": "8"}) == 8


@pytest.mark.parametrize("value", ["0", "-2", "many", "1.5"])
def test_a_wrong_concurrency_stops_the_start(value: str) -> None:
    with pytest.raises(SystemExit, match=f"M3_FACTORY_WORKER_MAX_CONCURRENCY={value}"):
        max_concurrency({"M3_FACTORY_WORKER_MAX_CONCURRENCY": value})


def test_the_worker_installs_no_adapter_of_a_queue() -> None:
    for port, variable in ((TaskApi, "M3_TASK_API"), (TaskSource, "M3_TASK_SOURCE")):
        with pytest.raises(AdapterNotFoundError, match=f"{variable} names no"):
            adapters.load(port, {})


def test_the_worker_alone_stops_at_start_without_a_queues_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("M3_TASK_API", raising=False)
    monkeypatch.setenv("M3_RUNNER", "receipt")
    with pytest.raises(SystemExit, match="m3-worker: M3_TASK_API names no TaskApi adapter"):
        main()


def test_the_worker_installs_both_runners(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(adapters.load(Runner, {"M3_RUNNER": "receipt"})(), ReceiptRunner)
    # The runner of a worker that names none: it reads its settings file as it is made.
    monkeypatch.setenv(SETTINGS_VARIABLE, str(settings_file(tmp_path)))
    assert isinstance(adapters.load(Runner, {})(), FabricOpenShellRunner)


def test_the_fabric_runner_stops_the_start_without_its_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(SETTINGS_VARIABLE, raising=False)
    with pytest.raises(SystemExit, match=f"{SETTINGS_VARIABLE} names no file"):
        adapters.load(Runner, {})()


def test_a_missing_signing_key_stops_the_start(tmp_path: Path) -> None:
    file = settings_file(tmp_path, signing_key=tmp_path / "no-such-key")
    with pytest.raises(SystemExit, match=r"git\.signing_key_file: No such file"):
        Settings.from_file(file)
