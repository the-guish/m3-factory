"""The worker reads its settings from variables, and stops at start on a wrong one."""

from __future__ import annotations

from pathlib import Path

import pytest
from fabric_testing import settings_file

from m3_core import Runner, adapters
from m3_worker.__main__ import max_concurrency
from m3_worker.api import M3TaskApi
from m3_worker.fabric import FabricOpenShellRunner
from m3_worker.runner import ReceiptRunner
from m3_worker.settings import SETTINGS_VARIABLE


def test_the_worker_runs_one_task_at_a_time_by_default() -> None:
    assert max_concurrency({}) == 1
    assert max_concurrency({"M3_FACTORY_WORKER_MAX_CONCURRENCY": ""}) == 1


def test_the_variable_sets_the_most_tasks_in_parallel() -> None:
    assert max_concurrency({"M3_FACTORY_WORKER_MAX_CONCURRENCY": "8"}) == 8


@pytest.mark.parametrize("value", ["0", "-2", "many", "1.5"])
def test_a_wrong_concurrency_stops_the_start(value: str) -> None:
    with pytest.raises(SystemExit, match=f"M3_FACTORY_WORKER_MAX_CONCURRENCY={value}"):
        max_concurrency({"M3_FACTORY_WORKER_MAX_CONCURRENCY": value})


async def test_the_task_api_reads_its_address_and_its_tokens_file(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("the-worker-token\n")
    api = M3TaskApi.from_env(
        {
            "M3_FACTORY_WORKER_QUEUE_URL": "http://task-queue:8080",
            "M3_FACTORY_WORKER_TOKEN_FILE": str(token),
        }
    )
    try:
        assert str(api._http.base_url) == "http://task-queue:8080"
        assert api._http.headers["authorization"] == "Bearer the-worker-token"
    finally:
        await api.close()


@pytest.mark.parametrize(
    ("environ", "missing"),
    [
        ({}, "M3_FACTORY_WORKER_QUEUE_URL"),
        ({"M3_FACTORY_WORKER_QUEUE_URL": "http://task-queue:8080"}, "M3_FACTORY_WORKER_TOKEN_FILE"),
    ],
)
def test_a_missing_variable_stops_the_start(environ: dict[str, str], missing: str) -> None:
    with pytest.raises(SystemExit, match=missing):
        M3TaskApi.from_env(environ)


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
