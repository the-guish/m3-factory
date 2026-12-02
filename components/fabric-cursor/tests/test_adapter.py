"""The adapter's runtime, on a stand-in for Cursor's CLI (stand_in_cursor.py) on ``PATH``."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from nemo_fabric import (
    EnvironmentConfig,
    Fabric,
    FabricConfig,
    HarnessConfig,
    MetadataConfig,
    ModelConfig,
    RuntimeConfig,
)
from nemo_fabric_adapter_contract import models as contract
from nemo_fabric_adapters.common import lifecycle

from m3_fabric_cursor.adapter import CursorRuntime, chats_of

STAND_IN = Path(__file__).with_name("stand_in_cursor.py")
TOKEN = "the-token-s-placeholder"


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The stand-in's log. The stand-in is ``cursor-agent`` on ``PATH``, with a home of its own."""
    folder = tmp_path / "bin"
    folder.mkdir()
    cli = folder / "cursor-agent"
    cli.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{STAND_IN}" "$@"\n')
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("STAND_IN_LOG", str(tmp_path / "log.jsonl"))
    monkeypatch.delenv("CURSOR_AUTH_TOKEN", raising=False)
    # A key beside the CLI: the CLI must not see it.
    monkeypatch.setenv("CURSOR_API_KEY", "a-key-that-stays-out")
    (tmp_path / "workspace").mkdir()
    (tmp_path / "home").mkdir()
    return tmp_path / "log.jsonl"


def context(
    workspace: Path, *, seconds: float = 60.0, env: dict[str, str] | None = None
) -> dict[str, Any]:
    return {
        "runtime_id": "runtime-1",
        "invocation_id": "invocation-1",
        "request_id": "request-1",
        "environment": {
            "environment_id": "environment-1",
            "provider": "openshell",
            "control_location": "in_env_control",
            "ownership": "caller_owned",
            "workspace": str(workspace),
            "env": {"CURSOR_AUTH_TOKEN": TOKEN} if env is None else env,
        },
        "artifacts": {},
        "deadline_millis": int((time.time() + seconds) * 1000),
    }


def payload(
    workspace: Path, *, force: bool = True, model: dict[str, Any] | None = None, **chosen: Any
) -> dict[str, Any]:
    config = contract.AgentConfig.from_mapping(
        {
            "harness": {"settings": {"force": force}},
            "models": {"default": model or {"provider": "cursor", "model": "auto"}},
        }
    )
    return {"config": config, "runtime_context": context(workspace, **chosen)}


def request(text: str) -> contract.AgentRunRequest:
    return contract.AgentRunRequest(input=text)


def alive(pid: int) -> bool:
    """Whether the process runs: a zombie that no parent reaped yet has ended."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def logged(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text().splitlines()]


async def run(
    workspace: Path, *texts: str, seconds: float = 60.0, **chosen: Any
) -> list[contract.AgentRunResult]:
    runtime = CursorRuntime()
    await runtime.start(payload(workspace, **chosen))
    try:
        ran = contract.RuntimeContext.from_mapping(context(workspace, seconds=seconds))
        return [await runtime.invoke(request(text), ran) for text in texts]
    finally:
        await runtime.stop()


async def test_the_answer_is_the_agents_last_words(tmp_path: Path, log: Path) -> None:
    [result] = await run(tmp_path / "workspace", "Fix the bug.")
    assert result.status is contract.AgentRunStatus.SUCCEEDED
    # The result's own text joins every message; the answer is what came after the tool call.
    assert result.output == {"response": '{"summary": "Fix the bug."}'}
    assert result.usage is not None
    assert result.usage.to_mapping() == {
        "input_tokens": 120,
        "output_tokens": 30,
        "cached_input_tokens": 80,
    }


async def test_the_cli_runs_in_print_mode_in_the_workspace(tmp_path: Path, log: Path) -> None:
    workspace = tmp_path / "workspace"
    await run(workspace, "Fix the bug.")
    [call] = logged(log)
    assert call["argv"] == [
        "--print",
        "--output-format",
        "stream-json",
        "--trust",
        "--force",
        "--workspace",
        str(workspace),
        "--model",
        "auto",
        "Fix the bug.",
    ]
    assert call["cwd"] == str(workspace)
    assert call["token"] == TOKEN


async def test_the_cli_gets_a_token_and_no_key(tmp_path: Path, log: Path) -> None:
    """A key would bring a real token back from Cursor into the sandbox."""
    await run(tmp_path / "workspace", "Fix the bug.")
    [call] = logged(log)
    assert call["key"] is False
    # The CLI keeps the token in its memory, and writes none in its home.
    assert call["store"] == "memory"


async def test_without_force_the_cli_asks_before_a_command(tmp_path: Path, log: Path) -> None:
    await run(tmp_path / "workspace", "Fix the bug.", force=False)
    assert "--force" not in logged(log)[0]["argv"]


async def test_a_second_invocation_resumes_the_chat(tmp_path: Path, log: Path) -> None:
    _, second = await run(tmp_path / "workspace", "Fix the bug.", "Answer in JSON.")
    assert second.status is contract.AgentRunStatus.SUCCEEDED
    started, resumed = logged(log)
    assert not any(a.startswith("--resume") for a in started["argv"])
    chats = sorted(chats_of(tmp_path / "workspace", tmp_path / "home").parent.glob("*/*"))
    # The chat that the first one made is gone once the runtime stops.
    assert chats == []
    assert resumed["argv"][-2].startswith("--resume=")


async def test_a_prompt_that_opens_with_a_dash_is_no_option(tmp_path: Path, log: Path) -> None:
    await run(tmp_path / "workspace", "--help me")
    assert logged(log)[0]["argv"][-1] == "\n--help me"


async def test_the_token_comes_from_the_models_variable(
    tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("M3_CURSOR_TOKEN", "another-placeholder")
    model = {"provider": "cursor", "model": "auto", "api_key_env": "M3_CURSOR_TOKEN"}
    await run(tmp_path / "workspace", "Fix the bug.", model=model, env={})
    # The CLI reads CURSOR_AUTH_TOKEN alone.
    assert logged(log)[0]["token"] == "another-placeholder"


async def test_a_runtime_without_a_token_does_not_start(tmp_path: Path, log: Path) -> None:
    with pytest.raises(lifecycle.LifecycleError) as refused:
        await CursorRuntime().start(payload(tmp_path / "workspace", env={}))
    assert refused.value.code == "cursor_missing_token"


async def test_a_model_of_another_provider_is_refused(tmp_path: Path, log: Path) -> None:
    model = {"provider": "openai", "model": "gpt-5"}
    with pytest.raises(lifecycle.LifecycleError) as refused:
        await CursorRuntime().start(payload(tmp_path / "workspace", model=model))
    assert refused.value.code == "cursor_invalid_model"


async def test_a_failed_turn_says_why_without_the_token(tmp_path: Path, log: Path) -> None:
    [result] = await run(tmp_path / "workspace", "fail")
    assert result.status is contract.AgentRunStatus.FAILED
    assert result.error is not None
    assert result.error.code == "cursor_cli_failed"
    assert result.error.message == (
        "Cursor's CLI ended without a result (exit code 1): "
        "Error: the token [the token] is not valid"
    )


async def test_the_deadline_ends_the_cli_and_its_commands(tmp_path: Path, log: Path) -> None:
    [result] = await run(tmp_path / "workspace", "hang", seconds=3.0)
    assert result.status is contract.AgentRunStatus.FAILED
    assert result.error is not None
    assert result.error.code == "cursor_timeout"
    child = int(Path(f"{log}.child").read_text())
    assert not alive(child)


async def test_a_missing_cli_does_not_start(
    tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    with pytest.raises(lifecycle.LifecycleError) as refused:
        await run(tmp_path / "workspace", "Fix the bug.")
    assert refused.value.code == "cursor_cli_missing"


# On Fabric's own runtime: its discovery, its lifecycle host, the adapter as a program.


async def test_fabric_runs_the_adapter_that_its_package_installed(
    tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Fabric finds the descriptor under share/nemo-fabric of this environment.
    monkeypatch.setenv("ADAPTER_PYTHON", sys.executable)
    monkeypatch.setenv("CURSOR_AUTH_TOKEN", TOKEN)
    config = FabricConfig(
        metadata=MetadataConfig(name="m3-task"),
        harness=HarnessConfig(adapter_id="m3.cursor", settings={"force": True}),
        models={"default": ModelConfig(provider="cursor", model="auto")},
        runtime=RuntimeConfig(timeout_seconds=60),
        environment=EnvironmentConfig(provider="local", workspace=str(tmp_path / "workspace")),
    )
    result = (await Fabric().run(config, input="Fix the bug.")).to_mapping()
    assert result["status"] == "succeeded"
    assert result["output"] == {"response": '{"summary": "Fix the bug."}'}
    assert logged(log)[0]["token"] == TOKEN
