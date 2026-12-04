"""``run_task`` hands a task to a runner the worker offers, or to ``M3_RUNNER``'s.

The worker offers the runners of ``m3.runners``, those of the image's ``M3_RUNNERS``, and those of
each pack of ``M3_RUNNER_PACKS``. A task
names one of them, never an import path: its inputs come from whoever starts the run.
"""

from __future__ import annotations

import sys
import types
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from neorc_core import TaskResult
from pydantic import JsonValue

from m3_core import AdapterNotFoundError, Outcome, Runner, Task
from m3_worker_neorc import (
    RunFailedError,
    RunnerRefusedError,
    close_runner,
    run_outcome,
    run_task,
    runner_names,
    the_runner,
    use_runner,
)

DEADLINE = datetime(2100, 1, 1, tzinfo=UTC)
OK = Outcome(result="ok")
IMAGE_RUNNERS = "shout=acme_runners:shout, recorder=acme_runners:Recorder,missing=acme_runners:none"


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
    """An image with a module of runners, ``acme_runners``, which ``M3_RUNNERS`` lists."""

    async def shout(task: Task, deadline: datetime) -> Outcome:
        return Outcome(result=str(task.inputs["text"]).upper())

    module = types.ModuleType("acme_runners")
    module.Recorder = Recorder  # type: ignore[attr-defined]
    module.shout = shout  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "acme_runners", module)
    monkeypatch.setenv("M3_RUNNERS", IMAGE_RUNNERS)
    Recorder.made = 0
    yield
    for name in (None, "shout", "recorder", "receipt"):
        use_runner(None, name)


def test_the_worker_offers_the_built_in_runners_and_the_image_s() -> None:
    assert runner_names() == {
        "fabric-openshell": "fabric-openshell",
        "receipt": "receipt",
        "shout": "acme_runners:shout",
        "recorder": "acme_runners:Recorder",
        "missing": "acme_runners:none",
    }


@pytest.mark.parametrize("listed", ["shout", "Shout=a:b", "shout=acme_runners", "=a:b"])
def test_a_wrong_list_says_its_form(monkeypatch: pytest.MonkeyPatch, listed: str) -> None:
    monkeypatch.setenv("M3_RUNNERS", listed)

    with pytest.raises(AdapterNotFoundError, match="is not name=module:attribute"):
        runner_names()


async def test_a_task_names_a_function_of_the_image() -> None:
    result = await run_task({"text": "hi"}, run_id="r1", deadline=DEADLINE, runner="shout")

    assert result == "HI"


async def test_a_named_runner_is_made_once_and_kept_apart_from_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("M3_RUNNER", "receipt")

    await run_task({"n": 1}, run_id="r1", deadline=DEADLINE, runner="recorder")
    await run_task({"n": 2}, run_id="r2", deadline=DEADLINE, runner="recorder")
    default = await run_task({}, run_id="r3", deadline=DEADLINE, runner="")

    assert Recorder.made == 1
    recorder = await the_runner("recorder")
    assert isinstance(recorder, Recorder)
    assert [task.id for task in recorder.tasks] == ["r1", "r2"]
    assert default == "received"
    await close_runner()
    assert recorder.closed


async def test_the_task_names_itself_its_run_and_its_attempt() -> None:
    await run_task({}, run_id="r1", deadline=DEADLINE, runner="recorder", task_id="t1", attempt=2)
    # A handler of a flow that passes no task's id gives the run's id, and the first attempt.
    await run_task({}, run_id="r2", deadline=DEADLINE, runner="recorder")

    recorder = await the_runner("recorder")
    assert isinstance(recorder, Recorder)
    assert [(task.id, task.run_id, task.attempt) for task in recorder.tasks] == [
        ("t1", "r1", 2),
        ("r2", "r2", 1),
    ]


async def test_the_whole_outcome_holds_the_usage_beside_the_error() -> None:
    usage: JsonValue = {"task_id": "t1", "invocations": [], "total": {}}
    use_runner(Recorder(Outcome(error="deadline", usage=usage)), "recorder")

    outcome = await run_outcome({}, run_id="r1", deadline=DEADLINE, runner="recorder", task_id="t1")

    assert outcome == Outcome(error="deadline", usage=usage)
    with pytest.raises(RunFailedError, match=r"^deadline$") as raised:
        await run_task({}, run_id="r1", deadline=DEADLINE, runner="recorder", task_id="t1")
    # neorc stores the usage as the task's metadata, and names the error's class.
    assert raised.value.usage == usage
    assert raised.value.metadata == {"usage": usage}
    assert raised.value.message == "RunFailedError: deadline"


async def test_a_result_with_usage_carries_it_as_neorc_s_metadata() -> None:
    usage: JsonValue = {"task_id": "t1", "invocations": [], "total": {}}
    use_runner(Recorder(Outcome(result="ok", usage=usage)), "recorder")

    returned = await run_task({}, run_id="r1", deadline=DEADLINE, runner="recorder")

    assert returned == TaskResult("ok", metadata={"usage": usage})


async def test_a_result_without_usage_is_returned_bare() -> None:
    use_runner(Recorder(Outcome(result="ok")), "recorder")

    assert await run_task({}, run_id="r1", deadline=DEADLINE, runner="recorder") == "ok"


async def test_the_default_may_be_a_name_of_the_image_s_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("M3_RUNNER", "shout")

    assert await run_task({"text": "a"}, run_id="r1", deadline=DEADLINE) == "A"


async def test_a_task_names_no_import_path() -> None:
    for name in ("acme_runners:shout", "os:system", "nothing"):
        with pytest.raises(RunnerRefusedError, match=rf"^runner={name}: this worker offers no"):
            await run_task({}, run_id="r1", deadline=DEADLINE, runner=name)


async def test_an_error_of_the_run_raises_the_error_asked_for() -> None:
    use_runner(Recorder(Outcome(error="no words")), "recorder")

    with pytest.raises(RunFailedError, match=r"^no words$"):
        await run_task({}, run_id="r1", deadline=DEADLINE, runner="recorder")

    class Refused(RunFailedError):
        pass

    with pytest.raises(Refused):
        await run_task({}, run_id="r1", deadline=DEADLINE, runner="recorder", failed=Refused)


async def test_a_listed_runner_that_does_not_load_fails_and_the_next_task_tries_again() -> None:
    with pytest.raises(AdapterNotFoundError, match="the module acme_runners has no none"):
        await run_task({}, run_id="r1", deadline=DEADLINE, runner="missing")

    assert await run_task({"text": "a"}, run_id="r2", deadline=DEADLINE, runner="shout") == "A"


def _pack(packs: Path, name: str, listing: str, modules: dict[str, str]) -> Path:
    folder = packs / name / "runners"
    folder.mkdir(parents=True)
    (folder / "runners.toml").write_text(listing)
    for module, text in modules.items():
        (folder / f"{module}.py").write_text(text)
    return folder


SHOUT_TWICE = """
from m3_core import Outcome

async def run(task, deadline):
    return Outcome(result=str(task.inputs["text"]).upper() * 2)
"""


@pytest.fixture
def packs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A folder of packs, which ``M3_RUNNER_PACKS`` names; the import path as it was, after."""
    monkeypatch.setenv("M3_RUNNER_PACKS", str(tmp_path))
    monkeypatch.setattr(sys, "path", list(sys.path))
    yield tmp_path
    for name in ("echo", "loud"):
        use_runner(None, name)
        sys.modules.pop(f"{name}_runners", None)


async def test_each_pack_brings_the_runners_its_runners_toml_lists(packs: Path) -> None:
    loud = _pack(
        packs, "loud", '[runners]\nloud = "loud_runners:run"\n', {"loud_runners": SHOUT_TWICE}
    )
    _pack(packs, "echo", '[runners]\necho = "echo_runners:run"\n', {"echo_runners": ""})
    (packs / "no-runners" / "flows").mkdir(parents=True)

    offered = runner_names()

    assert offered["loud"] == "loud_runners:run"
    assert offered["echo"] == "echo_runners:run"
    assert offered["shout"] == "acme_runners:shout"
    assert str(loud) in sys.path
    assert await run_task({"text": "a"}, run_id="r1", deadline=DEADLINE, runner="loud") == "AA"


@pytest.mark.parametrize("taken", ["receipt", "shout"])
def test_a_pack_shadows_no_other_runner(packs: Path, taken: str) -> None:
    _pack(packs, "loud", f'[runners]\n{taken} = "loud_runners:run"\n', {"loud_runners": ""})

    with pytest.raises(AdapterNotFoundError, match=rf"runner {taken}: both .* and the pack loud"):
        runner_names()


def test_two_packs_offer_no_same_name(packs: Path) -> None:
    _pack(packs, "echo", '[runners]\nsame = "echo_runners:run"\n', {"echo_runners": ""})
    _pack(packs, "loud", '[runners]\nsame = "loud_runners:run"\n', {"loud_runners": ""})

    with pytest.raises(AdapterNotFoundError, match="both the pack echo and the pack loud"):
        runner_names()


def test_two_packs_hold_no_same_module(packs: Path) -> None:
    _pack(packs, "echo", '[runners]\necho = "common:run"\n', {"common": ""})
    _pack(packs, "loud", '[runners]\nloud = "common:run"\n', {"common": ""})

    with pytest.raises(AdapterNotFoundError, match="echo and loud both hold the module common"):
        runner_names()


@pytest.mark.parametrize(
    "listing",
    ['[runners]\nLoud = "a:b"\n', '[runners]\nloud = "a"\n', "[runners]\nloud = 1\n", "["],
)
def test_a_wrong_runners_toml_says_which(packs: Path, listing: str) -> None:
    _pack(packs, "loud", listing, {})

    with pytest.raises(AdapterNotFoundError, match=r"^loud/runners/runners.toml: "):
        runner_names()
