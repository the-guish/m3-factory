"""``run_task`` hands a task to the runner that its handler names, or to ``M3_RUNNER``'s."""

from __future__ import annotations

import sys
import types
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from m3_core import AdapterNotFoundError, Outcome, Runner, Task
from m3_worker_neorc import RunFailedError, close_runner, run_task, the_runner, use_runner

DEADLINE = datetime(2100, 1, 1, tzinfo=UTC)
OK = Outcome(result="ok")


class Recorder(Runner):
    """Keeps each task it is handed, and ends it with ``outcome``."""

    made = 0

    def __init__(self, outcome: Outcome = OK) -> None:
        Recorder.made += 1
        self.outcome = outcome
        self.tasks: list[Task] = []
        self.closed = False

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        self.tasks.append(task)
        return self.outcome

    async def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def acme(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A module of the image, ``acme_runners``, with a runner class and a runner function."""

    async def shout(task: Task, deadline: datetime) -> Outcome:
        return Outcome(result=str(task.inputs["text"]).upper())

    module = types.ModuleType("acme_runners")
    module.Recorder = Recorder  # type: ignore[attr-defined]
    module.shout = shout  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "acme_runners", module)
    Recorder.made = 0
    use_runner(None)
    yield
    for name in (None, "acme_runners:Recorder", "acme_runners:shout"):
        use_runner(None, name)


async def test_a_named_function_runs_the_task() -> None:
    result = await run_task(
        {"text": "hi"}, run_id="r1", deadline=DEADLINE, runner="acme_runners:shout"
    )

    assert result == "HI"


async def test_a_named_runner_is_made_once_and_kept_apart_from_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("M3_RUNNER", "receipt")
    named = "acme_runners:Recorder"

    await run_task({"n": 1}, run_id="r1", deadline=DEADLINE, runner=named)
    await run_task({"n": 2}, run_id="r2", deadline=DEADLINE, runner=named)
    default = await run_task({}, run_id="r3", deadline=DEADLINE)

    assert Recorder.made == 1
    recorder = await the_runner(named)
    assert isinstance(recorder, Recorder)
    assert [task.id for task in recorder.tasks] == ["r1", "r2"]
    assert recorder.tasks[0].deadline == DEADLINE
    assert default == "received"
    await close_runner()
    assert recorder.closed


async def test_an_error_of_the_run_raises_the_error_asked_for() -> None:
    use_runner(Recorder(Outcome(error="no words")), "acme_runners:Recorder")

    with pytest.raises(RunFailedError, match=r"^no words$"):
        await run_task({}, run_id="r1", deadline=DEADLINE, runner="acme_runners:Recorder")

    class Refused(RunFailedError):
        pass

    with pytest.raises(Refused):
        await run_task(
            {}, run_id="r1", deadline=DEADLINE, runner="acme_runners:Recorder", failed=Refused
        )


async def test_a_wrong_name_fails_the_task_and_the_next_one_tries_again() -> None:
    with pytest.raises(AdapterNotFoundError, match="the module acme_runners has no nothing"):
        await run_task({}, run_id="r1", deadline=DEADLINE, runner="acme_runners:nothing")
    with pytest.raises(AdapterNotFoundError, match=r"^acme: no Runner adapter"):
        await run_task({}, run_id="r1", deadline=DEADLINE, runner="acme")

    assert (
        await run_task({"text": "a"}, run_id="r2", deadline=DEADLINE, runner="acme_runners:shout")
        == "A"
    )
