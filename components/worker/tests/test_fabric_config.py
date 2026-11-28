"""The config that the worker hands to NeMo Fabric: the task's harness, on the worker's setup.

The checks of a harness's settings run on Fabric's own SDK and descriptors, with no sandbox.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fabric_testing import CLAUDE, CODEX, OPENCODE, POLICY, inputs, settings, settings_file
from nemo_fabric import Fabric, FabricConfig

from m3_worker.fabric import (
    SETTINGS_VARIABLE,
    FabricOpenShellRunner,
    Settings,
    agent_input,
    check,
    fabric_config,
    write_descriptors,
)
from m3_worker.tasks import CodeTask, TaskRefusedError


def config(folder: Path, adapter_id: str, provider: str, **chosen: str) -> FabricConfig:
    """Fabric's config of a code task on this harness, with its descriptors in ``folder``."""
    setup = settings(folder)
    write_descriptors(setup, folder)
    return fabric_config(
        CodeTask.from_inputs(inputs(adapter_id, provider, **chosen)),
        setup,
        name="m3-task-6f1c0d4e",
        timeout_seconds=900.0,
        descriptors=folder,
    )


def test_the_config_takes_the_harness_and_the_model_from_the_task(tmp_path: Path) -> None:
    made = config(tmp_path, CODEX, "openai", reasoning_effort="high")
    assert made.harness is not None
    assert made.harness.adapter_id == "nvidia.fabric.codex"
    model = made.models["default"]
    assert (model.provider, model.model) == ("openai", "a-model")
    assert made.metadata.name == "m3-task-6f1c0d4e"
    assert made.runtime.timeout_seconds == 900.0


def test_the_tasks_effort_goes_over_the_workers_settings(tmp_path: Path) -> None:
    chosen = config(tmp_path, CODEX, "openai", reasoning_effort="high")
    assert chosen.harness is not None
    assert chosen.harness.settings == {"sandbox": "danger-full-access", "reasoning_effort": "high"}


def test_a_task_without_an_effort_keeps_the_workers_settings(tmp_path: Path) -> None:
    kept = config(tmp_path, CODEX, "openai")
    assert kept.harness is not None
    assert kept.harness.settings == {"sandbox": "danger-full-access", "reasoning_effort": "medium"}
    plain = config(tmp_path, CLAUDE, "anthropic")
    assert plain.harness is not None
    assert plain.harness.settings == {"permission_mode": "bypassPermissions"}


def test_the_models_access_comes_from_the_workers_settings(tmp_path: Path) -> None:
    model = config(tmp_path, OPENCODE, "openai").models["default"]
    assert model.api_key_env == "OPENAI_API_KEY"
    assert model.base_url == "https://api.openai.com/v1"
    assert config(tmp_path, CLAUDE, "anthropic").models["default"].base_url is None


def test_the_sandbox_is_an_openshell_sandbox_from_the_harness_image(tmp_path: Path) -> None:
    environment = config(tmp_path, CLAUDE, "anthropic").environment
    assert environment is not None
    assert (environment.provider, environment.ownership) == ("openshell", "fabric_owned")
    assert environment.control_location == "in_env_control"
    assert environment.connection == {
        "gateway": "https://openshell-gateway:8080",
        "workspace": "default",
    }
    assert environment.settings == {
        "image": f"sha256:{'a' * 64}",
        "command": ["fabric-agent-ctl", "serve"],
        "providers": ["anthropic"],
        "policy_yaml": POLICY,
    }
    assert (environment.workspace, environment.artifacts) == (
        "/sandbox/workspace",
        "/sandbox/artifacts",
    )


def test_an_image_names_where_it_keeps_its_adapter(tmp_path: Path) -> None:
    environment = config(tmp_path, OPENCODE, "openai").environment
    assert environment is not None
    assert environment.settings["task_discovery_paths"] == [
        "/opt/opencode/node_modules/nemo-fabric-adapters-opencode"
    ]


def test_a_harness_outside_the_settings_is_refused(tmp_path: Path) -> None:
    with pytest.raises(TaskRefusedError) as refused:
        config(tmp_path, "nvidia.fabric.hermes", "openai")
    assert str(refused.value) == (
        "harness.adapter_id=nvidia.fabric.hermes: this worker runs no such harness. "
        "It runs: nvidia.fabric.claude, nvidia.fabric.codex, nvidia.fabric.opencode."
    )


def test_a_provider_outside_the_harness_is_refused(tmp_path: Path) -> None:
    with pytest.raises(TaskRefusedError) as refused:
        config(tmp_path, CLAUDE, "openai")
    assert str(refused.value) == (
        "model.provider=openai: nvidia.fabric.claude reaches no such provider here. "
        "It reaches: anthropic."
    )


def test_the_agent_reads_the_repository_and_its_branch_before_the_prompt() -> None:
    assert agent_input(CodeTask.from_inputs(inputs())) == (
        "Repository: https://github.com/the-guish/m3-factory\n"
        "Base branch: main\n\n"
        "Make the flaky test steady."
    )


# On Fabric's own SDK.


@pytest.mark.parametrize(
    ("adapter_id", "provider", "effort"),
    [
        (CLAUDE, "anthropic", None),
        (CLAUDE, "anthropic", "max"),
        (CODEX, "openai", "minimal"),
        # Codex alone has this value.
        (CODEX, "openai", "ultra"),
        (OPENCODE, "openai", None),
    ],
)
def test_fabric_plans_the_run_of_each_harness(
    tmp_path: Path, adapter_id: str, provider: str, effort: str | None
) -> None:
    chosen = {} if effort is None else {"reasoning_effort": effort}
    made = config(tmp_path, adapter_id, provider, **chosen)
    check(made)
    plan = Fabric().plan(made).to_mapping()
    assert plan["adapter"]["adapter_id"] == adapter_id
    assert plan["environment_plan"]["provider"] == "openshell"
    # The adapter gets the task's effort, or the worker's own.
    assert made.harness is not None
    planned = plan["agent_config"].get("harness", {}).get("settings", {})
    assert planned.get("reasoning_effort") == made.harness.settings.get("reasoning_effort")
    assert effort is None or planned["reasoning_effort"] == effort


@pytest.mark.parametrize(
    ("adapter_id", "provider", "effort", "reason"),
    [
        (CLAUDE, "anthropic", "ultra", "is not one of the values accepted"),
        (CODEX, "openai", "extreme", "is not one of the values accepted"),
        # Fabric's OpenCode adapter takes no effort.
        (OPENCODE, "openai", "high", "is not declared by the adapter settings schema"),
    ],
)
def test_an_effort_the_harness_lacks_is_refused(
    tmp_path: Path, adapter_id: str, provider: str, effort: str, reason: str
) -> None:
    with pytest.raises(TaskRefusedError) as refused:
        check(config(tmp_path, adapter_id, provider, reasoning_effort=effort))
    assert str(refused.value).startswith(
        "the harness refuses the task: harness.settings.reasoning_effort: "
    )
    assert reason in str(refused.value)


# The settings file.


def test_the_policy_is_read_next_to_the_settings_file(tmp_path: Path) -> None:
    read = settings(tmp_path)
    assert read.policy_file == tmp_path / "sandbox-policy.yaml"
    assert read.policy_yaml() == POLICY


def test_settings_without_a_policy_leave_the_gateways_default(tmp_path: Path) -> None:
    file = settings_file(tmp_path)
    file.write_text(file.read_text().replace('policy_file = "sandbox-policy.yaml"\n', ""))
    setup = Settings.from_file(file)
    write_descriptors(setup, tmp_path)
    made = fabric_config(
        CodeTask.from_inputs(inputs()),
        setup,
        name="m3-task",
        timeout_seconds=60.0,
        descriptors=tmp_path,
    )
    assert made.environment is not None
    assert "policy_yaml" not in made.environment.settings


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (
            '[connection]\n[harnesses.x]\nimage = "i"\n[harnesses.x.models]\n',
            "connection.gateway holds no address of the gateway",
        ),
        ('[connection]\ngateway = "https://gateway:8080"\n', "harnesses: Field required"),
        (
            '[connection]\ngateway = "https://gateway:8080"\n[harnesses]\n',
            "harnesses names no harness",
        ),
        (
            '[connection]\ngateway = "https://gateway:8080"\n[harnesses.x]\nimage = "i"\n',
            "harnesses.x.models: Field required",
        ),
        (
            '[connection]\ngateway = "https://gateway:8080"\n[harnesses.x]\nimage = "i"\n'
            "tag = 1\n[harnesses.x.models]\n",
            "harnesses.x.tag: Extra inputs are not permitted",
        ),
        ("connection = [", "not TOML"),
    ],
)
def test_a_wrong_settings_file_stops_the_start(tmp_path: Path, text: str, said: str) -> None:
    file = tmp_path / "fabric-openshell.toml"
    file.write_text(text)
    with pytest.raises(SystemExit) as stopped:
        Settings.from_file(file)
    assert said in str(stopped.value)
    assert str(file) in str(stopped.value)


def test_a_missing_settings_file_stops_the_start(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match=f"{SETTINGS_VARIABLE}=.*No such file"):
        Settings.from_file(tmp_path / "none.toml")
    with pytest.raises(SystemExit, match=f"{SETTINGS_VARIABLE} names no file"):
        FabricOpenShellRunner.from_env({})


def test_a_harness_outside_fabrics_catalog_stops_the_start(tmp_path: Path) -> None:
    file = settings_file(tmp_path)
    file.write_text(file.read_text().replace(OPENCODE, "nvidia.fabric.goose"))
    with pytest.raises(SystemExit) as stopped:
        FabricOpenShellRunner.from_env({SETTINGS_VARIABLE: str(file)})
    assert str(stopped.value) == (
        "harnesses.nvidia.fabric.goose: Fabric's catalog holds no adapter of this id"
    )
