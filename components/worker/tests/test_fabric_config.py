"""The config that the worker hands to NeMo Fabric: the task's harness, on the worker's setup.

The checks of a harness's settings run on Fabric's own SDK and descriptors, with no sandbox.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fabric_testing import (
    CLAUDE,
    CODEX,
    OPENCODE,
    POLICY,
    code,
    keeps_state,
    resumable,
    settings,
    settings_file,
    use_catalog,
)
from nemo_fabric import Fabric, FabricConfig

from m3_worker.fabric import (
    FabricOpenShellRunner,
    agent_name,
    check,
    fabric_config,
    keeps_sessions,
    write_descriptors,
)
from m3_worker.settings import SETTINGS_VARIABLE, Settings
from m3_worker.tasks import TaskRefusedError, from_inputs

WORKSPACE = "/sandbox/workspaces/workspace-2"


def config(
    folder: Path,
    adapter_id: str,
    provider: str,
    reasoning_effort: str | None = None,
    *,
    keep_state: bool = False,
    name: str = "m3-task-6f1c0d4e",
) -> FabricConfig:
    """Fabric's config of a code task on this harness, with its descriptors in ``folder``."""
    setup = settings(folder)
    write_descriptors(setup, folder)
    chosen = {} if reasoning_effort is None else {"reasoning_effort": reasoning_effort}
    return fabric_config(
        from_inputs(code(adapter_id, provider, **chosen)),
        setup,
        name=name,
        workspace=WORKSPACE,
        timeout_seconds=900.0,
        descriptors=folder,
        keep_state=keep_state,
    )


@pytest.fixture
def resuming(monkeypatch: pytest.MonkeyPatch) -> None:
    """A catalog whose Claude adapter resumes sessions, and whose others resume none."""
    use_catalog(monkeypatch, resuming=[CLAUDE])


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


def test_the_model_is_reached_through_the_route_that_the_settings_name(tmp_path: Path) -> None:
    model = config(tmp_path, OPENCODE, "openai").models["default"]
    assert model.api_key_env == "TASK_TOKEN"
    assert model.base_url == "https://cred-proxy:8443/openai/v1"
    # Claude Code sends its key in x-api-key, so it reads the token's second variable.
    claude = config(tmp_path, CLAUDE, "anthropic").models["default"]
    assert claude.api_key_env == "TASK_TOKEN_KEY"
    assert claude.base_url == "https://cred-proxy:8443/anthropic"


def test_the_agent_starts_in_its_workspace_in_the_workers_sandbox(tmp_path: Path) -> None:
    environment = config(tmp_path, CLAUDE, "anthropic").environment
    assert environment is not None
    # The worker owns the sandbox, and a run attaches to it.
    assert (environment.provider, environment.ownership) == ("openshell", "caller_owned")
    assert environment.control_location == "in_env_control"
    assert environment.workspace == WORKSPACE
    assert environment.artifacts == "/sandbox/artifacts"
    assert environment.connection == {
        "gateway": "https://openshell-gateway:8080",
        "workspace": "default",
    }
    assert environment.settings == {
        "image": f"sha256:{'a' * 64}",
        "command": ["fabric-agent-ctl", "serve"],
        "providers": ["m3-cred-proxy"],
        "policy_yaml": POLICY,
        "task_discovery_paths": ["/opt/opencode/node_modules/nemo-fabric-adapters-opencode"],
    }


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
    made = config(tmp_path, adapter_id, provider, effort)
    check(made)
    plan = Fabric().plan(made).to_mapping()
    assert plan["adapter"]["adapter_id"] == adapter_id
    assert plan["environment_plan"]["provider"] == "openshell"
    assert plan["environment_plan"]["workspace"] == WORKSPACE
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


# The state that a harness keeps, for the sessions that later tasks resume.


def test_the_catalogs_claude_adapter_resumes_sessions() -> None:
    # The catalog of the fork's commit, as the sandbox's image installs its adapter.
    assert keeps_sessions(CLAUDE)
    assert not keeps_sessions(CODEX)
    assert not keeps_sessions(OPENCODE)


def test_a_config_keeps_no_state_unless_asked(tmp_path: Path) -> None:
    made = config(tmp_path, CLAUDE, "anthropic")
    assert not keeps_state(made)
    assert "keep_state" not in made.to_mapping()["runtime"]


def test_an_adapter_that_resumes_sessions_plans_a_run_that_keeps_its_state(
    tmp_path: Path, resuming: None
) -> None:
    assert keeps_sessions(CLAUDE)
    assert not keeps_sessions(CODEX)
    made = config(tmp_path, CLAUDE, "anthropic", keep_state=True, name=agent_name("6f1c0d4e"))
    assert made.to_mapping()["runtime"]["keep_state"] is True
    check(made)
    # Fabric plans the run with the descriptor in the folder, as the sandbox's runs find it.
    (tmp_path / f"{CLAUDE}.fabric-adapter.json").write_text(json.dumps(resumable(CLAUDE)))
    plan = Fabric().plan(made).to_mapping()
    assert plan["config"]["runtime"]["keep_state"] is True
    assert plan["capabilities"]["session_resume"] is True
    assert plan["agent_name"] == made.metadata.name


def test_an_adapter_that_resumes_no_session_keeps_no_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_catalog(monkeypatch)
    assert not keeps_sessions(CLAUDE)
    # So the worker keeps no state for it: Fabric refuses the field.
    with pytest.raises(TaskRefusedError, match=r"runtime\.keep_state: the adapter does not"):
        check(config(tmp_path, CLAUDE, "anthropic", keep_state=True))


@pytest.mark.parametrize("job", ["6f1c0d4e", "a/b c:d", "CON", "x" * 300])
def test_an_agent_that_keeps_its_state_has_a_name_of_one_folder(
    tmp_path: Path, resuming: None, job: str
) -> None:
    name = agent_name(job)
    assert re.fullmatch(r"m3-task-[A-Za-z0-9_-]{1,80}-[0-9a-f]{8}", name)
    # Each run gets a name of its own: one runtime at a time holds an agent's state.
    assert agent_name(job) != name
    check(config(tmp_path, CLAUDE, "anthropic", keep_state=True, name=name))


# The settings file.


def test_the_settings_name_the_repositories_and_the_routes_to_github(tmp_path: Path) -> None:
    read = settings(tmp_path)
    assert read.credentials is not None
    assert read.repositories == ("the-guish/m3-factory", "the-guish/fa1")
    assert read.github.url == "https://cred-proxy:8443/git/github.com"
    assert read.github.api_url == "https://cred-proxy:8443/github-api"
    assert (read.github.auth_header, read.credentials.token_env) == (
        "Authorization: Bearer",
        "TASK_TOKEN",
    )
    # A relative path of the settings starts at the settings file.
    assert read.credentials.token_file == tmp_path / "worker-token"


def test_without_credentials_the_gateways_providers_hold_the_tokens(tmp_path: Path) -> None:
    """GitHub straight, with the placeholder of the settings' variable, and no cred-authz."""
    file = settings_file(tmp_path)
    text = file.read_text().replace(
        '[credentials]\nurl = "https://cred-authz:8443"\ntoken_file = "worker-token"\n', ""
    )
    file.write_text(
        text.replace(
            'url = "https://cred-proxy:8443/git/github.com"\n'
            'api_url = "https://cred-proxy:8443/github-api"\n',
            'url = "https://github.com"\napi_url = "https://api.github.com"\n'
            'git_auth_header = "Authorization: Basic"\ntoken_env = "GITHUB_TOKEN"\n',
        ).replace(
            'api_key_env = "TASK_TOKEN_KEY"\nbase_url = "https://cred-proxy:8443/anthropic"\n', ""
        )
    )
    read = Settings.from_file(file)
    assert read.credentials is None
    assert read.github_token_env() == "GITHUB_TOKEN"
    assert read.github.git_auth_header == "Authorization: Basic"
    assert read.harnesses[CLAUDE].models["anthropic"].api_key_env is None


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
        from_inputs(code()),
        setup,
        name="m3-task",
        workspace=WORKSPACE,
        timeout_seconds=60.0,
        descriptors=tmp_path,
    )
    assert made.environment is not None
    assert "policy_yaml" not in made.environment.settings


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ('gateway = "https://openshell-gateway:8080"\n', "", "connection.gateway holds no address"),
        (
            'repositories = ["the-guish/m3-factory", "the-guish/fa1"]',
            "repositories = []",
            "repositories names no repository",
        ),
        (
            'repositories = ["the-guish/m3-factory", "the-guish/fa1"]',
            'repositories = ["the-guish/fa1", "another/fa1"]',
            "repositories holds two of the name fa1",
        ),
        (
            'repositories = ["the-guish/m3-factory", "the-guish/fa1"]',
            'repositories = ["m3-factory"]',
            "repositories.0: String should match pattern",
        ),
        ('image = "sha256:', 'tag = "sha256:', "sandbox.image: Field required"),
        (
            'url = "https://cred-proxy:8443/git/github.com"\n',
            "",
            "github.url: Field required",
        ),
        ("[connection]", "[connection", "not TOML"),
        (
            '[credentials]\nurl = "https://cred-authz:8443"\ntoken_file = "worker-token"\n',
            "",
            "github.token_env names no variable",
        ),
    ],
)
def test_a_wrong_settings_file_stops_the_start(
    tmp_path: Path, old: str, new: str, said: str
) -> None:
    file = settings_file(tmp_path)
    assert old in file.read_text()
    file.write_text(file.read_text().replace(old, new))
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


def test_the_runner_has_a_workspace_for_each_task_that_the_loop_runs_at_once(
    tmp_path: Path,
) -> None:
    runner = FabricOpenShellRunner.from_env(
        {SETTINGS_VARIABLE: str(settings_file(tmp_path)), "M3_FACTORY_WORKER_MAX_CONCURRENCY": "3"}
    )
    assert sorted(runner._workspaces._free) == [1, 2, 3]


def test_a_missing_policy_file_stops_the_start(tmp_path: Path) -> None:
    file = settings_file(tmp_path)
    (tmp_path / "sandbox-policy.yaml").unlink()
    with pytest.raises(SystemExit) as stopped:
        Settings.from_file(file)
    assert str(stopped.value) == f"{file}: policy_file: No such file or directory"


def test_the_policy_is_read_once_at_the_start(tmp_path: Path) -> None:
    read = settings(tmp_path)
    (tmp_path / "sandbox-policy.yaml").unlink()
    # A task finds the policy as the worker read it, whatever became of the file.
    assert read.policy_yaml() == POLICY


def test_the_paths_of_the_gateways_tls_start_at_the_settings_file(tmp_path: Path) -> None:
    file = settings_file(tmp_path)
    file.write_text(
        file.read_text()
        + '\n[openshell]\nca_file = "gateway-ca.crt"\ncert_file = "tls/worker.crt"\n'
        + 'key_file = "/etc/m3/worker.key"\n'
    )
    access = Settings.from_file(file).openshell
    assert access.ca_file == tmp_path / "gateway-ca.crt"
    assert access.cert_file == tmp_path / "tls/worker.crt"
    assert access.key_file == Path("/etc/m3/worker.key")


@pytest.mark.parametrize("address", ["openshell-gateway:8080", "https://", "ftp://gateway:21"])
def test_a_gateway_without_a_host_stops_the_start(tmp_path: Path, address: str) -> None:
    file = settings_file(tmp_path)
    file.write_text(file.read_text().replace("https://openshell-gateway:8080", address))
    with pytest.raises(SystemExit, match=r"connection\.gateway: expected an address such as"):
        Settings.from_file(file)
