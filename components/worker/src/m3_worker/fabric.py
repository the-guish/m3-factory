"""The ``fabric-openshell`` runner: a code task on NeMo Fabric, in an OpenShell sandbox.

``M3_FABRIC_OPENSHELL_SETTINGS_FILE`` names the runner's settings, a TOML file. The file holds
the gateway's connection, and one table per harness that this worker runs
(docs/architecture/components.md, "A run").

Fabric starts its OpenShell provider, ``fabric-environment-openshell``, from ``PATH`` or from
``NEMO_FABRIC_OPEN_SHELL_PROVIDER``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import tomllib
from collections.abc import Coroutine, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nemo_fabric import (
    DiscoveryConfig,
    EnvironmentConfig,
    EnvironmentHandle,
    Fabric,
    FabricConfig,
    FabricConfigError,
    FabricError,
    HarnessConfig,
    MetadataConfig,
    ModelConfig,
    RunResult,
    Runtime,
    RuntimeConfig,
    inspect_adapter,
)
from nemo_fabric_adapter_catalog import get_adapter_descriptor
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from m3_core import DEADLINE_ERROR, Outcome, Runner, Task
from m3_worker.tasks import CodeTask, TaskRefusedError, issues

SETTINGS_VARIABLE = "M3_FABRIC_OPENSHELL_SETTINGS_FILE"

WORKSPACE = "/sandbox/workspace"
"""Where the agent works, in the images of ``components/sandbox/``."""

ARTIFACTS = "/sandbox/artifacts"

SERVER = ("fabric-agent-ctl", "serve")
"""The sandbox's command: Fabric's runtime server, which starts the harness."""

_log = logging.getLogger(__name__)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelAccess(_Frozen):
    """How a harness reaches the models of one provider from the sandbox."""

    api_key_env: str
    """The variable the harness reads its key from. The sandbox holds a placeholder there."""
    base_url: str | None = None
    openshell_providers: tuple[str, ...] = ()
    """The gateway's providers that the sandbox gets. They swap the placeholder for the key."""


class HarnessSetup(_Frozen):
    """One harness that this worker runs."""

    image: str
    """The sandbox image, as a digest or a local image id. OpenShell takes no moving tag."""
    settings: dict[str, JsonValue] = {}
    """The worker's own settings of the harness. A task's settings go over them."""
    task_discovery_paths: tuple[str, ...] = ()
    """Where the image keeps an adapter's descriptor, when no Python package installs it."""
    models: dict[str, ModelAccess]
    """The access to each model provider, by the provider's name."""


class Settings(_Frozen):
    """The runner's settings, as the file of ``M3_FABRIC_OPENSHELL_SETTINGS_FILE`` holds them."""

    connection: dict[str, JsonValue]
    """The gateway's connection, as Fabric's OpenShell provider reads it. ``gateway`` is its
    address."""
    policy_file: Path | None = None
    """The sandbox's OpenShell policy, in YAML. A relative path starts at the settings file."""
    harnesses: dict[str, HarnessSetup]
    """The harnesses, by the id of their Fabric adapter."""

    @classmethod
    def from_file(cls, path: Path) -> Settings:
        """The settings of this file. A wrong file stops the start."""
        try:
            settings = cls.model_validate(tomllib.loads(path.read_text()))
        except OSError as error:
            raise SystemExit(f"{SETTINGS_VARIABLE}={path}: {error.strerror}") from None
        except tomllib.TOMLDecodeError as error:
            raise SystemExit(f"{path}: not TOML: {error}") from None
        except ValidationError as error:
            raise SystemExit(f"{path}: {issues(error)}") from None
        if not settings.connection.get("gateway"):
            raise SystemExit(f"{path}: connection.gateway holds no address of the gateway")
        if not settings.harnesses:
            raise SystemExit(f"{path}: harnesses names no harness")
        if settings.policy_file is None:
            return settings
        return settings.model_copy(update={"policy_file": path.parent / settings.policy_file})

    def policy_yaml(self) -> str | None:
        return None if self.policy_file is None else self.policy_file.read_text()


def fabric_config(
    task: CodeTask,
    settings: Settings,
    *,
    name: str,
    timeout_seconds: float,
    descriptors: Path,
) -> FabricConfig:
    """Fabric's config of this task's run: its harness, its model and its sandbox.

    The harness and the model's provider come from the task, and their setup from the settings.
    A harness or a provider outside the settings raises ``TaskRefusedError``.
    """
    adapter_id = task.harness.adapter_id
    setup = settings.harnesses.get(adapter_id)
    if setup is None:
        raise TaskRefusedError(
            f"harness.adapter_id={adapter_id}: this worker runs no such harness. "
            f"It runs: {_listed(settings.harnesses)}."
        )
    provider = task.model.provider
    access = setup.models.get(provider)
    if access is None:
        raise TaskRefusedError(
            f"model.provider={provider}: {adapter_id} reaches no such provider here. "
            f"It reaches: {_listed(setup.models)}."
        )
    sandbox: dict[str, Any] = {
        "image": setup.image,
        "command": list(SERVER),
        "providers": list(access.openshell_providers),
    }
    policy = settings.policy_yaml()
    if policy is not None:
        sandbox["policy_yaml"] = policy
    if setup.task_discovery_paths:
        sandbox["task_discovery_paths"] = list(setup.task_discovery_paths)
    return FabricConfig(
        metadata=MetadataConfig(name=name),
        harness=HarnessConfig(
            adapter_id=adapter_id,
            settings={**setup.settings, **task.harness.settings.model_dump(exclude_none=True)},
        ),
        # The host plans the run with the adapter's descriptor. The sandbox holds the adapter.
        discovery=DiscoveryConfig(local_paths=[descriptors]),
        models={
            "default": ModelConfig(
                provider=provider,
                model=task.model.model,
                api_key_env=access.api_key_env,
                base_url=access.base_url,
            )
        },
        runtime=RuntimeConfig(timeout_seconds=timeout_seconds),
        environment=EnvironmentConfig(
            provider="openshell",
            ownership="fabric_owned",
            control_location="in_env_control",
            workspace=WORKSPACE,
            artifacts=ARTIFACTS,
            connection=dict(settings.connection),
            settings=sandbox,
        ),
    )


def write_descriptors(settings: Settings, folder: Path) -> None:
    """Write the descriptor of each harness's adapter, where Fabric's planning finds it.

    Fabric finds an adapter by its descriptor file. The catalog holds the descriptors of the
    SDK's own version, so the worker's image needs no adapter installed.
    """
    for adapter_id in settings.harnesses:
        try:
            descriptor = get_adapter_descriptor(adapter_id)
        except KeyError:
            raise SystemExit(
                f"harnesses.{adapter_id}: Fabric's catalog holds no adapter of this id"
            ) from None
        (folder / f"{adapter_id}.fabric-adapter.json").write_text(json.dumps(descriptor))


def check(config: FabricConfig) -> None:
    """Ask Fabric whether the harness takes this config, before a sandbox is made for it.

    Each harness has its own settings and its own effort values. Fabric's descriptor of the
    adapter holds them, so the worker keeps no list of its own.
    """
    assert config.harness is not None
    try:
        inspection = inspect_adapter(config, get_adapter_descriptor(config.harness.adapter_id))
    except FabricConfigError as error:
        raise TaskRefusedError(f"the harness refuses the task: {error}") from None
    if inspection.issues:
        refused = "; ".join(f"{issue.field}: {issue.reason}" for issue in inspection.issues)
        raise TaskRefusedError(f"the harness refuses the task: {refused}")


def agent_input(task: CodeTask) -> str:
    """What the agent reads: the repository and its base branch, then the task's prompt."""
    return (
        f"Repository: https://github.com/{task.repository}\n"
        f"Base branch: {task.base_branch}\n\n"
        f"{task.prompt}"
    )


def outcome_of(result: RunResult) -> Outcome:
    """The task's outcome of Fabric's result: the agent's response, or the run's error."""
    # The plain form: a result holds only the fields that its adapter filled.
    data = result.to_mapping()
    if data.get("status") == "succeeded":
        output = data.get("output")
        response = output.get("response") if isinstance(output, dict) else output
        return Outcome(result={"response": response, "usage": data.get("usage")})
    error = data.get("error")
    if not isinstance(error, dict):
        return Outcome(error=f"the run ended as {data.get('status')}")
    return Outcome(error=f"{error.get('code')}: {error.get('message')}")


class FabricOpenShellRunner(Runner):
    """Runs a code task with the harness that the task names, in a sandbox of its own."""

    def __init__(self, settings: Settings, *, fabric: Fabric | None = None) -> None:
        self._settings = settings
        self._fabric = Fabric() if fabric is None else fabric
        self._cleanups: set[asyncio.Task[None]] = set()
        self._descriptors = tempfile.TemporaryDirectory(prefix="m3-fabric-descriptors-")
        write_descriptors(settings, Path(self._descriptors.name))

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> FabricOpenShellRunner:
        path = environ.get(SETTINGS_VARIABLE)
        if not path:
            raise SystemExit(f"{SETTINGS_VARIABLE} names no file with the runner's settings")
        return cls(Settings.from_file(Path(path)))

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        try:
            code = CodeTask.from_inputs(task.inputs)
        except TaskRefusedError as refused:
            return Outcome(error=str(refused))
        return await self.run_code(code, deadline, task_id=task.id)

    async def run_code(
        self, task: CodeTask, deadline: datetime, *, task_id: str | None = None
    ) -> Outcome:
        """Run the code task, and end the run at ``deadline``."""
        seconds = (deadline - datetime.now(UTC)).total_seconds()
        if seconds <= 0:
            return Outcome(error=DEADLINE_ERROR)
        try:
            config = fabric_config(
                task,
                self._settings,
                name="m3-task" if task_id is None else f"m3-task-{task_id}",
                timeout_seconds=seconds,
                descriptors=Path(self._descriptors.name),
            )
            check(config)
        except TaskRefusedError as refused:
            return Outcome(error=str(refused))
        _log.info("task %s runs on %s", task_id, task.harness.adapter_id)
        try:
            async with asyncio.timeout(seconds) as limit:
                result = await self._invoke(config, agent_input(task))
        except TimeoutError:
            if not limit.expired():
                raise
            return Outcome(error=DEADLINE_ERROR)
        except FabricError as error:
            return Outcome(error=f"fabric, at {error.stage or 'an unknown stage'}: {error}")
        return outcome_of(result)

    async def _invoke(self, config: FabricConfig, text: str) -> RunResult:
        """One sandbox, one runtime and one invocation. The sandbox ends with the run."""
        environment = await self._fabric.prepare_environment(config)
        runtime: Runtime | None = None
        try:
            runtime = await self._fabric.start_runtime_in(config, environment)
            return await runtime.invoke(input=text)
        finally:
            await self._finish(self._close(runtime, environment))

    async def _close(self, runtime: Runtime | None, environment: EnvironmentHandle) -> None:
        """Stop the runtime, then release the sandbox. A failure of one step is logged."""
        if runtime is not None:
            try:
                await runtime.stop()
            except Exception as error:
                _log.warning("the runtime did not stop: %s", error)
        try:
            await self._fabric.release_environment(environment)
        except Exception as error:
            _log.warning("the sandbox was not released, and may be left behind: %s", error)

    async def _finish(self, closing: Coroutine[Any, Any, None]) -> None:
        """Carry the closing through, even when the run is cancelled while it goes on."""
        cleanup = asyncio.create_task(closing)
        self._cleanups.add(cleanup)
        cleanup.add_done_callback(self._cleanups.discard)
        await asyncio.shield(cleanup)


def _listed(names: Mapping[str, object]) -> str:
    return ", ".join(sorted(names))
