"""The stand-in runner prints that a task arrived."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from m3_core import Outcome, Task
from m3_worker.runner import ReceiptRunner

DEADLINE = datetime(2030, 1, 1, tzinfo=UTC)


async def test_the_runner_prints_the_tasks_id(capsys: pytest.CaptureFixture[str]) -> None:
    task = Task(id="6f1c0d4e", inputs={"kind": "review"}, deadline=DEADLINE)
    assert await ReceiptRunner().run(task, DEADLINE) == Outcome(result="received")
    assert capsys.readouterr().out == "task received 6f1c0d4e\n"


async def test_a_task_without_an_id_is_received_too(capsys: pytest.CaptureFixture[str]) -> None:
    await ReceiptRunner().run(Task(inputs={}, deadline=DEADLINE), DEADLINE)
    assert capsys.readouterr().out == "task received\n"


async def test_the_runner_prints_the_tasks_run(capsys: pytest.CaptureFixture[str]) -> None:
    task = Task(id="t1", run_id="r1", attempt=1, inputs={}, deadline=DEADLINE)
    await ReceiptRunner().run(task, DEADLINE)
    assert capsys.readouterr().out == "task received t1 of the run r1\n"
