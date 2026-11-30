"""examples/extensions: the pack acme and the code worker, in neorc's cluster.

neorc's cluster runs in this process, with one code location that holds both workers' code: the
executables of acme-tools, and m3-factory's handlers, which the code worker runs. acme's runner is
on the import path and in M3_RUNNERS, as the code worker's image puts them, and it wraps the
stand-in runner.
"""

from __future__ import annotations

import shutil
import sys
import tomllib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]  # neorc brings PyYAML, without its stubs
from neorc_core import RunStatus
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_worker_neorc import close_runner

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "extensions"
PACK = EXAMPLE / "acme"
CODE_WORKER = EXAMPLE / "code-worker"
DEADLINE: JsonValue = {"$datetime": datetime(2100, 1, 1, tzinfo=UTC).isoformat()}


@pytest.fixture
async def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalCluster]:
    code = tmp_path / "neorc-code"
    shutil.copytree(ROOT / "components" / "worker-neorc" / "neorc-code", code)
    shutil.copytree(PACK / "workers" / "acme-tools" / "executables", code / "executables")
    monkeypatch.syspath_prepend(str(CODE_WORKER / "runners"))
    monkeypatch.setenv("M3_RUNNERS", _image_env()["M3_RUNNERS"])
    monkeypatch.setenv("M3_RUNNER", "receipt")
    monkeypatch.setenv("ACME_WRAPPED_RUNNER", "receipt")
    # neorc imports the handler's module once a process: each test's code location is new.
    monkeypatch.delitem(sys.modules, "m3_tasks", raising=False)
    async with LocalCluster(code_location=code, poll_timeout=0.5) as cluster:
        await cluster.upload(ROOT / "components" / "worker-neorc" / "flows")
        await cluster.upload(PACK / "flows")
        await cluster.start()
        yield cluster
    await close_runner()
    sys.modules.pop("m3_tasks", None)


def _image_env() -> dict[str, str]:
    """The ENV of the code worker's Dockerfile."""
    text = (CODE_WORKER / "Dockerfile").read_text().replace("\\\n", " ")
    line = next(line for line in text.splitlines() if line.startswith("ENV "))
    return dict(part.split("=", 1) for part in line.split()[1:])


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


CODE_TASK: dict[str, JsonValue] = {
    "repository": "acme/web",
    "base_branch": "main",
    "harness": "nvidia.fabric.claude",
    "reasoning_effort": "",
    "model_provider": "anthropic",
    "model": "claude-sonnet-5-5",
    "deadline": DEADLINE,
    "runner": "acme-checked",
}


async def test_a_code_task_runs_on_acme_s_runner_over_the_worker_s(
    cluster: LocalCluster, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = {**CODE_TASK, "prompt": "Fix the typo in the README."}

    run = await cluster.run("m3_code_task", inputs, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == {"checked_by": "acme", "run": "received"}
    assert f"task received {run.id}" in capsys.readouterr().out


async def test_the_default_runner_runs_a_task_that_names_none(
    cluster: LocalCluster, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = {**CODE_TASK, "prompt": "Fix it", "runner": ""}

    run = await cluster.run("m3_code_task", inputs, timeout=30)

    assert run.status is RunStatus.SUCCEEDED, run.reason
    assert run.output == "received"


async def test_acme_s_runner_refuses_a_short_prompt(cluster: LocalCluster) -> None:
    inputs = {**CODE_TASK, "prompt": "Fix it"}

    run = await cluster.run("m3_code_task", inputs, timeout=30)

    assert run.status is RunStatus.FAILED
    assert await error_of(cluster, run.id) == (
        "CodeTaskFailedError: prompt: acme asks for 3 words at least"
    )


def _queues() -> list[str]:
    return sorted(p.name for p in (PACK / "workers").iterdir() if p.is_dir())


def test_the_compose_file_runs_a_worker_per_queue_on_its_built_image() -> None:
    compose: dict[str, Any] = yaml.safe_load((EXAMPLE / "compose.yaml").read_text())
    services = compose["services"]
    declared = tomllib.loads((PACK / "flows" / "queues.toml").read_text())["queues"]

    for queue in _queues():
        assert queue in declared, f"flows/queues.toml declares no queue {queue}"
        assert (PACK / "workers" / queue / "build.sh").is_file()
        service = services[f"ext-{queue}"]
        assert service["image"] == f"${{M3_IMAGE_PREFIX:-}}m3-ext-{queue}:${{M3_IMAGE_TAG:-latest}}"
        assert service["environment"]["M3_NEORC_QUEUE"] == queue
        assert service["environment"]["M3_NEORC_TOKEN_FILE"] == f"/run/secrets/worker-{queue}"
        assert service["secrets"] == [f"worker-{queue}"]
    worker = services["worker"]
    assert worker["image"] == "${M3_IMAGE_PREFIX:-}m3-code-worker:${M3_IMAGE_TAG:-latest}"
    assert "M3_NEORC_QUEUE" not in worker["environment"]  # m3-code, the code tasks'
    assert (CODE_WORKER / "build.sh").is_file()
    assert services["console"]["image"] == (
        "${M3_IMAGE_PREFIX:-}m3-console-extensions:${M3_IMAGE_TAG:-latest}"
    )
    # Every image comes from build.sh.
    assert all(
        s.get("pull_policy") == "never" for name, s in services.items() if name != "keycloak"
    )


def test_each_worker_s_caller_works_its_queue_alone_with_a_secret_of_its_own() -> None:
    oneberth = tomllib.loads((EXAMPLE / "neorc" / "oneberth.toml").read_text())
    roles = tomllib.loads((EXAMPLE / "neorc" / "roles.toml").read_text())["roles"]
    compose: dict[str, Any] = yaml.safe_load((EXAMPLE / "compose.yaml").read_text())
    secrets = (EXAMPLE / "test.env").read_text()

    for queue in _queues():
        caller = f"worker-{queue}"
        variable = oneberth["callers"][caller]["secret_env"]
        assert roles[caller] == {
            "permissions": [f"neorc/queues/{queue}:work"],
            "applications": [caller],
        }
        assert compose["secrets"][caller] == {"environment": variable}
        assert f"\n{variable}=" in secrets
        assert variable in compose["services"]["neorc-manager"]["environment"]


def test_acme_s_runner_wraps_another_runner_not_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(CODE_WORKER / "runners"))
    monkeypatch.setenv("ACME_WRAPPED_RUNNER", "acme_runner:CheckedCodeRunner")
    from acme_runner import CheckedCodeRunner

    with pytest.raises(ValueError, match="cannot wrap itself"):
        CheckedCodeRunner()
