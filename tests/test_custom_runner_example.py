"""The example of examples/custom-runner/: a flow of one's own, on a runner of one's own.

neorc's cluster runs in this process, with the example's code location and its flow, as the
example's image runs them. The runner's module is on the import path, as ``PYTHONPATH`` puts it
in the image.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from neorc_core import RunStatus
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_worker_neorc import close_runner

EXAMPLE = Path(__file__).parents[1] / "examples" / "custom-runner"
DEADLINE: JsonValue = {"$datetime": datetime(2100, 1, 1, tzinfo=UTC).isoformat()}


@pytest.fixture
async def cluster(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalCluster]:
    monkeypatch.syspath_prepend(str(EXAMPLE / "runners"))
    async with LocalCluster(code_location=EXAMPLE / "neorc-code", poll_timeout=0.5) as cluster:
        await cluster.upload(EXAMPLE / "flows")
        await cluster.start()
        yield cluster
    await close_runner()


async def test_the_flow_runs_on_the_runner_its_handler_names(cluster: LocalCluster) -> None:
    run = await cluster.run(
        "acme_word_count", {"text": "three short words", "deadline": DEADLINE}, timeout=30
    )

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == {"words": 3}


async def test_an_error_of_the_runner_fails_the_run(cluster: LocalCluster) -> None:
    run = await cluster.run("acme_word_count", {"text": " ", "deadline": DEADLINE}, timeout=30)

    assert run.status is RunStatus.FAILED
    [task] = await cluster.manager.run_tasks(run.id)
    assert task.error == "RunFailedError: text: expected a text with a word at least"
