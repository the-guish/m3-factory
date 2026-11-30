"""The pack of examples/extensions/acme: its flows, on its workers' code, in neorc's cluster.

neorc's cluster runs in this process, with one code location that holds both workers' code: the
executables of acme-tools and the handler of acme-coder. acme's runner is on the import path, as
PYTHONPATH puts it in the coding worker's image, and runs the stand-in runner of M3_RUNNER.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from neorc_core import RunStatus
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_worker_neorc import close_runner

PACK = Path(__file__).parents[1] / "examples" / "extensions" / "acme"
DEADLINE: JsonValue = {"$datetime": datetime(2100, 1, 1, tzinfo=UTC).isoformat()}


@pytest.fixture
async def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalCluster]:
    code = tmp_path / "neorc-code"
    shutil.copytree(PACK / "workers" / "acme-coder" / "neorc-code", code)
    shutil.copytree(PACK / "workers" / "acme-tools" / "executables", code / "executables")
    monkeypatch.syspath_prepend(str(PACK / "workers" / "acme-coder" / "runners"))
    monkeypatch.setenv("M3_RUNNER", "receipt")
    # neorc imports the handler's module once a process: each test's code location is new.
    monkeypatch.delitem(sys.modules, "acme_tasks", raising=False)
    async with LocalCluster(code_location=code, poll_timeout=0.5) as cluster:
        await cluster.upload(PACK / "flows")
        await cluster.start()
        yield cluster
    await close_runner()
    sys.modules.pop("acme_tasks", None)


async def error_of(cluster: LocalCluster, run_id: object) -> str:
    [task] = await cluster.manager.run_tasks(run_id)  # type: ignore[arg-type]
    assert task.error is not None
    return task.error


async def test_the_executable_counts_the_words(cluster: LocalCluster) -> None:
    run = await cluster.run("acme_word_count", {"text": "one two three\nfour"}, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == {"words": 4, "lines": 2}


async def test_an_empty_text_fails_the_executable(cluster: LocalCluster) -> None:
    run = await cluster.run("acme_word_count", {"text": " "}, timeout=30)

    assert run.status is RunStatus.FAILED
    assert "text: expected a text with a word at least" in await error_of(cluster, run.id)


async def test_a_code_task_runs_on_acme_s_runner_over_the_worker_s(
    cluster: LocalCluster, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs: dict[str, JsonValue] = {
        "repository": "acme/web",
        "base_branch": "main",
        "prompt": "Fix the typo in the README.",
        "deadline": DEADLINE,
    }

    run = await cluster.run("acme_code_task", inputs, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == {"checked_by": "acme", "run": "received"}
    assert f"task received {run.id}" in capsys.readouterr().out


async def test_acme_s_runner_refuses_a_short_prompt(cluster: LocalCluster) -> None:
    inputs: dict[str, JsonValue] = {
        "repository": "acme/web",
        "base_branch": "main",
        "prompt": "Fix it",
        "deadline": DEADLINE,
    }

    run = await cluster.run("acme_code_task", inputs, timeout=30)

    assert run.status is RunStatus.FAILED
    assert await error_of(cluster, run.id) == (
        "CodeTaskFailedError: prompt: acme asks for 3 words at least"
    )
