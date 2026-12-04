"""examples/extensions: the pack sec-triage and the code worker, in neorc's cluster.

neorc's cluster runs in this process, with one code location that holds both workers' code: every
pack's functions, which the functions worker runs, and m3-factory's handlers, which the code worker
runs. The code worker offers the deployment's runners of code-worker/, on the import path and in
M3_RUNNERS, and every pack's runners/, from M3_RUNNER_PACKS, as its image does. sec-triage's
runners ask the deployment's stand-in agent, as the example's Compose project does without a
gateway.
"""

from __future__ import annotations

import sys
import tomllib
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]  # neorc brings PyYAML, without its stubs
from neorc_core import RunStatus
from neorc_core._handlers import resolve_handler, signature_problems
from neorc_core.flows._definition import TaskStep
from neorc_core.flows._loader import load_flow_yaml
from neorc_core.local import LocalCluster
from pydantic import JsonValue

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import close_runner, runner_names, use_runner

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "extensions"
PACKS = EXAMPLE / "packs"
PACK = PACKS / "sec-triage"
CODE_WORKER = EXAMPLE / "code-worker"
FUNCTIONS_QUEUE = "m3-functions"

sys.path.insert(0, str(PACK / "functions"))
from packs_testing import code_location, forget_modules  # noqa: E402
from sec_triage_functions import pick_reviewer  # noqa: E402

DEADLINE: JsonValue = {"$datetime": datetime(2100, 1, 1, tzinfo=UTC).isoformat()}


def _image_env() -> dict[str, str]:
    """The ENV of the deployment's code worker's Dockerfile."""
    text = (CODE_WORKER / "Dockerfile").read_text().replace("\\\n", " ")
    line = next(line for line in text.splitlines() if line.startswith("ENV "))
    return dict(part.split("=", 1) for part in line.split()[1:])


def triage_of(pull_request: str) -> dict[str, JsonValue]:
    return {"pull_request": pull_request, "deadline": DEADLINE, "triage_runner": "sec-triage"}


@pytest.fixture
async def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalCluster]:
    code = code_location(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.syspath_prepend(str(CODE_WORKER / "runners"))
    monkeypatch.setenv("M3_RUNNERS", _image_env()["M3_RUNNERS"])
    monkeypatch.setenv("M3_RUNNER_PACKS", str(PACKS))
    monkeypatch.setenv("M3_RUNNER", "receipt")
    monkeypatch.setenv("SEC_TRIAGE_AGENT", "stand-in-agent")
    async with LocalCluster(code_location=code, poll_timeout=0.5) as cluster:
        await cluster.upload(ROOT / "components" / "worker-neorc" / "flows")
        await cluster.upload(PACK / "flows")
        await cluster.start()
        yield cluster
    await close_runner()
    forget_modules()


async def tasks_of(cluster: LocalCluster, run_id: object) -> dict[str, Any]:
    """Each task of the run, by its step's name."""
    found = await cluster.manager.run_tasks(run_id)  # type: ignore[arg-type]
    return {str(task.address).split(".")[-1].split("[")[0]: task for task in found}


async def test_a_pull_request_that_touches_security_gets_fable_s_deep_review(
    cluster: LocalCluster,
) -> None:
    run = await cluster.run(
        "sec_triage", triage_of("https://github.com/example/web/pull/7"), timeout=30
    )

    assert run.status is RunStatus.SUCCEEDED, run.reason
    report: Any = run.output
    assert isinstance(report, dict)
    assert report["touches_security"] is True
    assert report["areas"] == ["authentication", "sessions_and_tokens"]
    assert report["reviewed_by"] == {"model": "claude-fable-5-2", "effort": "xhigh"}
    assert report["verdict"] == "block"
    assert report["findings"][0]["file"] == "app/auth/session.py"
    markdown = str(report["markdown"])
    assert markdown.startswith(
        "## Security triage of https://github.com/example/web/pull/7\n\n"
        "**Block: fix before merging**"
    )
    assert "| touches security | yes: authentication, sessions_and_tokens |" in markdown
    assert "| reviewed by | claude-fable-5-2, xhigh effort |" in markdown
    assert "### 🟠 Session token compared in variable time" in markdown
    assert "**Fix:** Compare with hmac.compare_digest." in markdown


async def test_any_other_gets_opus_s_review(cluster: LocalCluster) -> None:
    run = await cluster.run(
        "sec_triage", triage_of("https://github.com/example/web/pull/8"), timeout=30
    )

    assert run.status is RunStatus.SUCCEEDED, run.reason
    report: Any = run.output
    assert isinstance(report, dict)
    assert report["touches_security"] is False
    assert report["reviewed_by"] == {"model": "claude-opus-5-5", "effort": "medium"}
    assert report["verdict"] == "no_issues"
    assert report["findings"] == []
    assert "| touches security | no |" in str(report["markdown"])


async def test_the_triage_asks_haiku_one_question_in_its_schema(
    cluster: LocalCluster,
) -> None:
    asked: list[dict[str, Any]] = []

    class Agent(Runner):
        async def run(self, task: Task, deadline: datetime) -> Outcome:
            asked.append(task.inputs)
            return Outcome(result={"response": {"touches_security": "maybe"}, "usage": None})

    use_runner(Agent(), "stand-in-agent")

    run = await cluster.run(
        "sec_triage", triage_of("https://github.com/example/web/pull/7"), timeout=30
    )

    [inputs] = asked
    assert inputs["kind"] == "review"
    assert inputs["model"] == {"provider": "anthropic", "model": "claude-haiku-5-5"}
    assert inputs["harness"] == {"adapter_id": "nvidia.fabric.claude", "settings": {}}
    assert inputs["prompt"].startswith("Decide whether this pull request touches security.")
    assert inputs["answer_schema"]["required"] == ["touches_security", "areas", "reason"]
    assert "run_tests_exec" not in inputs and "prepare_env_exec" not in inputs
    # An answer off the schema fails the run, before any review.
    assert run.status is RunStatus.FAILED
    tasks = await tasks_of(cluster, run.id)
    assert "the agent's answer does not fit" in str(tasks["triage"].error)
    assert "review" not in tasks


def test_pick_reviewer_names_the_deep_review_for_security_alone() -> None:
    for touches, runner in ((True, "sec-review-deep"), (False, "sec-review")):
        assert pick_reviewer({"touches_security": touches}) == runner
        assert runner in _pack_runners()
    with pytest.raises(ValueError, match="touches_security"):
        pick_reviewer({"areas": []})


def test_the_pack_brings_its_runners_and_the_deployment_s_code_worker_holds_none_of_them() -> None:
    offered = runner_names(
        {"M3_RUNNERS": _image_env()["M3_RUNNERS"], "M3_RUNNER_PACKS": str(PACKS)}
    )

    assert _pack_runners() == {
        "sec-triage": "sec_triage:SecTriage",
        "sec-review": "sec_triage:SecReview",
        "sec-review-deep": "sec_triage:DeepSecReview",
    }
    assert _pack_runners().items() <= offered.items()
    assert offered["stand-in-agent"] == "stand_in_agent:StandInAgent"
    assert not any(name in _image_env()["M3_RUNNERS"] for name in _pack_runners())
    assert not (CODE_WORKER / "runners" / "sec_triage.py").exists()


def test_every_task_on_m3_functions_is_a_function_of_a_pack_s_functions(tmp_path: Path) -> None:
    """neorc's worker checks each handler of its queue as it starts: this is that check."""
    code = code_location(tmp_path)
    checked = []
    try:
        for flows in sorted(PACKS.glob("*/flows")):
            for path in sorted(flows.glob("*.yaml")):
                flow = load_flow_yaml(path.read_text(), directory=flows)
                for task in _tasks(flow.steps):
                    assert not str(task.handler).startswith("executables/"), (
                        f"{path.name}: {task.name} runs an executable: a pack's tasks are Python"
                    )
                    if task.queue != FUNCTIONS_QUEUE:
                        continue
                    handler = resolve_handler(task.handler, code)
                    names = set(task.params) | set(task.fixed_params)
                    assert list(signature_problems(handler, names)) == [], task.name
                    checked.append(task.handler)
            declared = tomllib.loads((flows / "queues.toml").read_text())["queues"]
            assert declared[FUNCTIONS_QUEUE] == {"kind": "worker"}
    finally:
        forget_modules()
    assert "sec_triage_functions:pick_reviewer" in checked
    assert "multi_review_functions:plan" in checked
    assert "multi_review_ci:wait_ci" in checked


def test_the_functions_worker_serves_m3_functions_with_a_caller_of_its_own() -> None:
    compose: dict[str, Any] = yaml.safe_load((EXAMPLE / "compose.yaml").read_text())
    oneberth = tomllib.loads((EXAMPLE / "neorc" / "oneberth.toml").read_text())
    roles = tomllib.loads((EXAMPLE / "neorc" / "roles.toml").read_text())["roles"]
    service = compose["services"]["functions-worker"]

    assert service["image"] == "${M3_IMAGE_PREFIX:-}m3-functions-worker:${M3_IMAGE_TAG:-latest}"
    # The image's own command, with its concurrency.
    assert "command" not in service
    dockerfile = (ROOT / "components" / "worker-basic" / "extensions" / "Dockerfile").read_text()
    assert 'CMD ["m3-worker-basic", "--concurrency", "50"]' in dockerfile
    assert service["environment"]["M3_NEORC_QUEUE"] == FUNCTIONS_QUEUE
    assert service["environment"]["M3_NEORC_TOKEN_FILE"] == "/run/secrets/neorc-functions"
    assert service["secrets"] == ["neorc-functions"]
    variable = oneberth["callers"]["m3-functions"]["secret_env"]
    # Its queue's work, and the runs: multi-review's review_dataset_backup reads them.
    assert roles["m3-functions"] == {
        "permissions": [f"neorc/queues/{FUNCTIONS_QUEUE}:work", "neorc/runs:read"],
        "applications": ["m3-functions"],
    }
    assert compose["secrets"]["neorc-functions"] == {"environment": variable}
    assert f"\n{variable}=" in (EXAMPLE / "test.env").read_text()
    assert variable in compose["services"]["neorc-manager"]["environment"]
    # The image of build.sh, from every pack's functions/.
    build = (EXAMPLE / "build.sh").read_text()
    assert "components/worker-basic/extensions/Dockerfile" in build
    assert "m3-functions-worker:$tag" in build


def test_the_compose_file_runs_a_pack_s_own_worker_per_queue_on_its_built_image() -> None:
    compose: dict[str, Any] = yaml.safe_load((EXAMPLE / "compose.yaml").read_text())
    services = compose["services"]
    for pack, queue in _queues():
        declared = tomllib.loads((pack / "flows" / "queues.toml").read_text())["queues"]
        assert queue in declared, f"{pack.name}/flows/queues.toml declares no queue {queue}"
        assert (pack / "workers" / queue / "build.sh").is_file()
        service = services[f"ext-{queue}"]
        assert service["image"] == f"${{M3_IMAGE_PREFIX:-}}m3-ext-{queue}:${{M3_IMAGE_TAG:-latest}}"
        assert service["environment"]["M3_NEORC_QUEUE"] == queue
        assert service["environment"]["M3_NEORC_TOKEN_FILE"] == f"/run/secrets/worker-{queue}"
        assert service["secrets"] == [f"worker-{queue}"]
    worker = services["worker"]
    assert worker["image"] == "${M3_IMAGE_PREFIX:-}m3-code-worker:${M3_IMAGE_TAG:-latest}"
    assert "M3_NEORC_QUEUE" not in worker["environment"]  # m3-code, the code tasks'
    assert worker["environment"]["SEC_TRIAGE_AGENT"] == "${M3_EXTENSIONS_AGENT:-stand-in-agent}"
    assert worker["environment"]["MULTI_REVIEW_AGENT"] == "${M3_EXTENSIONS_AGENT:-stand-in-agent}"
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

    for _, queue in _queues():
        caller = f"worker-{queue}"
        variable = oneberth["callers"][caller]["secret_env"]
        assert roles[caller] == {
            "permissions": [f"neorc/queues/{queue}:work"],
            "applications": [caller],
        }
        assert compose["secrets"][caller] == {"environment": variable}
        assert f"\n{variable}=" in secrets
        assert variable in compose["services"]["neorc-manager"]["environment"]


def _tasks(steps: Any) -> Iterator[TaskStep]:
    """Every task of a flow's steps, inside loops, fan-outs and switches' cases too."""
    for step in steps:
        if isinstance(step, TaskStep):
            yield step
        yield from _tasks(getattr(step, "steps", ()) or ())
        cases = getattr(step, "cases", None) or ()
        for case in cases.values() if isinstance(cases, dict) else cases:
            yield from _tasks(case.steps)


def _pack_runners() -> dict[str, str]:
    listing = tomllib.loads((PACK / "runners" / "runners.toml").read_text())
    runners: dict[str, str] = listing["runners"]
    return runners


def _queues() -> list[tuple[Path, str]]:
    """Every queue of a pack's own worker, with its pack: a worker's folder names its queue.
    The example's packs have none: their Python tasks run on the functions worker."""
    return sorted(
        (pack, worker.name)
        for pack in PACKS.iterdir()
        if (pack / "workers").is_dir()
        for worker in (pack / "workers").iterdir()
        if worker.is_dir()
    )
