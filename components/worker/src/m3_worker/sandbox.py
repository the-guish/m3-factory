"""The worker's sandbox: where the clones, the workspaces and the agents are.

A worker has one sandbox, and keeps it for as long as the worker lives. NeMo Fabric makes the
sandbox and runs the agents in it. OpenShell's SDK runs the worker's own commands there, since
Fabric's SDK runs none (docs/architecture/components.md, "The sandbox of a worker").

Fabric starts its OpenShell provider, ``fabric-environment-openshell``, from ``PATH`` or from
``NEMO_FABRIC_OPEN_SHELL_PROVIDER``.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import uuid
from abc import ABC, abstractmethod
from collections.abc import Coroutine, Sequence
from pathlib import Path
from typing import Any, NamedTuple, cast
from urllib.parse import urlsplit

import grpc
from nemo_fabric import (
    DiscoveryConfig,
    EnvironmentConfig,
    EnvironmentHandle,
    EnvironmentReference,
    Fabric,
    FabricConfig,
    HarnessConfig,
    MetadataConfig,
    RunResult,
    Runtime,
)
from openshell import GatewayError, SandboxClient, SandboxError, TlsConfig

from m3_worker.credentials import SandboxToken, create_provider, delete_provider
from m3_worker.settings import Settings
from m3_worker.tasks import TaskFailedError

SERVER = ("fabric-agent-ctl", "serve")
"""The sandbox's command: Fabric's runtime server, which starts the harnesses."""

STOP_SECONDS = 60.0
"""How long Fabric has to stop a runtime, and to detach a run. Fabric sets no limit of its own."""

HOME = "/sandbox"
"""The sandbox's own folder, in the image of ``components/sandbox/``."""

_log = logging.getLogger(__name__)


class Completed(NamedTuple):
    """How a command ended in the sandbox."""

    exit_code: int
    stdout: str
    stderr: str


class Sandbox(ABC):
    """A sandbox that runs the worker's commands and the agents."""

    home: str
    """The folder that holds the clones and the workspaces."""

    @abstractmethod
    async def start(self) -> None:
        """Make the sandbox, unless it is there. A sandbox that is gone is made again."""

    @abstractmethod
    async def exec(
        self,
        command: Sequence[str],
        *,
        timeout: float,
        cwd: str | None = None,
        stdin: bytes | None = None,
    ) -> Completed:
        """Run a command in the sandbox, for ``timeout`` seconds at most."""

    @abstractmethod
    async def run_agent(self, config: FabricConfig, text: str) -> RunResult:
        """Start the config's harness in the config's workspace, and hand it ``text``."""

    @abstractmethod
    async def close(self) -> None:
        """End the sandbox, with all that it holds."""


async def ended(running: asyncio.Future[Any]) -> None:
    """Wait for the end of ``running``, through each cancellation of the task that waits.

    A task is cancelled more than once: by its deadline, and then by the worker's loop. The
    one that waits raises its cancellation after this wait.
    """
    while not running.done():
        try:
            await asyncio.wait({running})
        except asyncio.CancelledError:
            continue


def environment_settings(settings: Settings) -> dict[str, Any]:
    """The sandbox as Fabric's OpenShell provider makes it, and finds it again."""
    sandbox: dict[str, Any] = {
        "image": settings.sandbox.image,
        "command": list(SERVER),
        "providers": list(settings.sandbox.providers),
    }
    policy = settings.policy_yaml()
    if policy is not None:
        sandbox["policy_yaml"] = policy
    if settings.sandbox.task_discovery_paths:
        sandbox["task_discovery_paths"] = list(settings.sandbox.task_discovery_paths)
    return sandbox


class OpenShellSandbox(Sandbox):
    """The worker's sandbox on an OpenShell gateway."""

    home = HOME

    def __init__(
        self,
        settings: Settings,
        descriptors: Path,
        *,
        fabric: Fabric | None = None,
        client: SandboxClient | None = None,
        token: SandboxToken | None = None,
    ) -> None:
        self._settings = settings
        self._descriptors = descriptors
        self._fabric = Fabric() if fabric is None else fabric
        self._client = client
        self._token = SandboxToken(settings) if token is None else token
        self._owned: EnvironmentHandle | None = None
        self._name = ""
        self._id = ""
        self._starting = asyncio.Lock()
        self._unanswered: set[asyncio.Future[None]] = set()
        access = settings.openshell
        self._workspace = access.workspace or str(settings.connection.get("workspace") or "default")

    async def start(self) -> None:
        async with self._starting:
            kept = self._owned is not None and not self._token.lost.is_set()
            if kept and await self._is_there():
                return
            # The sandbox is gone, or its token is: what is left of the last one ends first.
            await self._end()
            name = f"m3-{uuid.uuid4().hex[:12]}"
            token = await self._token.mint(name)
            self._name = name
            await asyncio.to_thread(
                create_provider, self._gateway(), self._workspace, name, self._settings, token
            )
            environment = await self._fabric.prepare_environment(self._config(name))
            self._owned = environment
            self._id = str(environment.connection.get("sandbox_id") or "")
            _log.info("the sandbox %s is made", name)

    async def _is_there(self) -> bool:
        """Whether the gateway still has the sandbox. Its word alone ends the sandbox.

        A gateway that gives no answer leaves the sandbox as it is, and fails the task that
        asked: the other tasks of the worker run on in it.
        """
        try:
            await asyncio.to_thread(self._gateway().get, self._name, workspace=self._workspace)
        except GatewayError as error:
            # The SDK's error is a gRPC error, which carries the gateway's status.
            if cast(Any, error).code() == grpc.StatusCode.NOT_FOUND:
                _log.warning("the sandbox %s is gone, and is made again", self._name)
                return False
            raise TaskFailedError(self._no_answer(error)) from None
        except SandboxError as error:
            raise TaskFailedError(self._no_answer(error)) from None
        return True

    def _no_answer(self, error: Exception) -> str:
        return f"the gateway did not say whether the sandbox {self._name} is there: {error}"

    def _config(self, name: str) -> FabricConfig:
        """The config that makes the sandbox. Its harness is any one that the worker runs."""
        sandbox = self._environment_settings(name)
        return FabricConfig(
            metadata=MetadataConfig(name="m3-worker"),
            harness=HarnessConfig(adapter_id=next(iter(self._settings.harnesses))),
            discovery=DiscoveryConfig(local_paths=[self._descriptors]),
            environment=EnvironmentConfig(
                provider="openshell",
                ownership="fabric_owned",
                control_location="in_env_control",
                workspace=f"{self.home}/workspaces",
                artifacts=f"{self.home}/artifacts",
                connection=dict(self._settings.connection),
                settings=sandbox,
            ),
        )

    def _environment_settings(self, name: str) -> dict[str, Any]:
        """The sandbox of this name, with its token's provider beside the settings' own."""
        sandbox = environment_settings(self._settings)
        sandbox["sandbox_name"] = name
        sandbox["providers"] = [*sandbox["providers"], name]
        return sandbox

    def _gateway(self) -> SandboxClient:
        if self._client is None:
            access = self._settings.openshell
            gateway = urlsplit(str(self._settings.connection["gateway"]))
            port = gateway.port or (443 if gateway.scheme == "https" else 80)
            files = (access.ca_file, access.cert_file, access.key_file)
            variable = access.token_env
            # An https gateway gets TLS, on the system's roots unless the settings name a CA.
            # The SDK opens a plaintext channel without a TlsConfig.
            secure = gateway.scheme == "https" or any(files)
            self._client = SandboxClient(
                access.endpoint or f"{gateway.hostname}:{port}",
                tls=TlsConfig(*files) if secure else None,
                bearer_token=None if variable is None else (lambda: os.environ[variable]),
            )
        return self._client

    async def exec(
        self,
        command: Sequence[str],
        *,
        timeout: float,
        cwd: str | None = None,
        stdin: bytes | None = None,
    ) -> Completed:
        name = self._name

        def run() -> Completed:
            ended = self._gateway().exec(
                name,
                list(command),
                workspace=self._workspace,
                workdir=cwd,
                stdin=stdin,
                # The SDK gives a command without a limit thirty seconds.
                timeout_seconds=max(1, math.ceil(timeout)),
            )
            return Completed(ended.exit_code, ended.stdout, ended.stderr)

        try:
            return await asyncio.to_thread(run)
        except (GatewayError, SandboxError) as error:
            raise TaskFailedError(f"the sandbox ran no `{command[0]}`: {error}") from None

    async def run_agent(self, config: FabricConfig, text: str) -> RunResult:
        """One runtime and one invocation, in the config's workspace.

        Fabric binds a prepared environment to one workspace folder. So each run attaches to
        the worker's sandbox anew, with the folder of its own workspace.
        """
        assert config.environment is not None
        config.environment.connection["sandbox_id"] = self._id
        config.environment.settings.update(self._environment_settings(self._name))
        reference = EnvironmentReference.from_mapping(
            {
                "provider": "openshell",
                "resource": {"sandbox_name": self._name, "sandbox_id": self._id},
            }
        )
        attached = await self._fabric.attach_environment(config, reference)
        runtime: Runtime | None = None
        try:
            runtime = await self._fabric.start_runtime_in(config, attached)
            invocation = asyncio.ensure_future(runtime.invoke(input=text))
            try:
                return await asyncio.shield(invocation)
            except asyncio.CancelledError:
                # Fabric answers a cancellation only once the invocation has ended. A stop from
                # here ends the invocation, so the agent does not work on to its deadline.
                await ended(asyncio.ensure_future(self._stop(runtime)))
                await ended(invocation)
                if not invocation.cancelled():
                    invocation.exception()
                raise
        finally:
            # The runtime stops and the run detaches even when the run is cancelled meanwhile.
            detaching = asyncio.create_task(self._detach(runtime, attached))
            try:
                await asyncio.shield(detaching)
            except asyncio.CancelledError:
                await ended(detaching)
                raise

    async def _detach(self, runtime: Runtime | None, attached: EnvironmentHandle) -> None:
        """Stop the runtime, then leave the sandbox as it is. A failure of one step is logged."""
        if runtime is not None:
            await self._stop(runtime)
        await self._answered(
            "the run did not detach from the sandbox", self._fabric.release_environment(attached)
        )

    async def _stop(self, runtime: Runtime) -> None:
        """Stop the runtime. A runtime that is stopped already takes a second stop."""
        await self._answered("the runtime did not stop", runtime.stop())

    async def _answered(self, failure: str, call: Coroutine[Any, Any, None]) -> None:
        """Wait for a call of Fabric, for ``STOP_SECONDS`` at most. Its failure is logged.

        Fabric answers a cancellation only once its call has ended. So a call that passed its
        limit goes on by itself, and the run goes on without it.
        """
        asked = asyncio.ensure_future(call)
        self._unanswered.add(asked)
        asked.add_done_callback(self._unanswered.discard)
        await asyncio.wait({asked}, timeout=STOP_SECONDS)
        if not asked.done():
            _log.warning("%s within %g seconds", failure, STOP_SECONDS)
            return
        error = None if asked.cancelled() else asked.exception()
        if error is not None:
            _log.warning("%s: %s", failure, error)

    async def close(self) -> None:
        await self._end()
        await self._token.close()
        if self._client is not None:
            self._client.close()

    async def _end(self) -> None:
        """End the sandbox, its token and its token's provider. Each step is tried."""
        owned, self._owned = self._owned, None
        name, self._name = self._name, ""
        if owned is not None:
            try:
                await self._fabric.release_environment(owned)
            except Exception as error:
                _log.warning(
                    "the sandbox %s was not ended, and may be left behind: %s", name, error
                )
        await self._token.revoke()
        if name:
            await asyncio.to_thread(delete_provider, self._gateway(), self._workspace, name)
