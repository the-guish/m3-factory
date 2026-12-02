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
from collections.abc import Callable, Sequence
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

HOME = "/sandbox"
"""The sandbox's own folder, in the image of ``components/sandbox/``."""

_log = logging.getLogger(__name__)


Again = Callable[[RunResult], str | None]
"""What to hand the agent once more, for the result of its first answer, or ``None``."""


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
    async def run_agent(
        self, config: FabricConfig, text: str, again: Again | None = None
    ) -> RunResult:
        """Start the config's harness in the config's workspace, and hand it ``text``.

        ``again`` reads the result. The text that it returns goes to the same harness, once,
        and the result of that second answer is the run's.
        """

    @abstractmethod
    async def close(self) -> None:
        """End the sandbox, with all that it holds."""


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
        # Without credentials, the gateway's providers of the settings hold them.
        self._token = (
            token
            if token is not None
            else SandboxToken(settings)
            if settings.credentials is not None
            else None
        )
        self._owned: EnvironmentHandle | None = None
        self._name = ""
        self._id = ""
        self._starting = asyncio.Lock()
        # Fabric keeps one record of the sandbox for all of its attachments. It refuses a start
        # while another start or a release is in flight, and a release while any runtime of the
        # sandbox has not stopped. The runs take turns to start and to detach, and their agents
        # work at the same time.
        self._lifecycle = asyncio.Lock()
        self._runtimes = 0
        """The runs' runtimes in the sandbox that have started and have not stopped."""
        self._attached: list[EnvironmentHandle] = []
        """The attachments of the runs that ended while another run's runtime was there."""
        self._detaching: set[asyncio.Task[None]] = set()
        access = settings.openshell
        self._workspace = access.workspace or str(settings.connection.get("workspace") or "default")

    async def start(self) -> None:
        async with self._starting:
            lost = self._token is not None and self._token.lost.is_set()
            kept = self._owned is not None and not lost
            if kept and await self._is_there():
                return
            # The sandbox is gone, or its token is: what is left of the last one ends first.
            await self._end()
            name = f"m3-{uuid.uuid4().hex[:12]}"
            self._name = name
            if self._token is not None:
                token = await self._token.mint(name)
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
        if self._token is not None:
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

    async def run_agent(
        self, config: FabricConfig, text: str, again: Again | None = None
    ) -> RunResult:
        """One runtime in the config's workspace, and one invocation, or two with ``again``.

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
            async with self._lifecycle:
                runtime = await self._fabric.start_runtime_in(config, attached)
                self._runtimes += 1
            result = await self._invoke(runtime, text)
            more = None if again is None else again(result)
            if more is not None:
                # The same runtime: the harness answers again in the session of its first answer.
                result = await self._invoke(runtime, more)
            return result
        finally:
            # The runtime stops and the run detaches even when the run is cancelled meanwhile.
            detaching = asyncio.create_task(self._detach(runtime, attached))
            self._detaching.add(detaching)
            detaching.add_done_callback(self._detaching.discard)
            await asyncio.shield(detaching)

    async def _invoke(self, runtime: Runtime, text: str) -> RunResult:
        """One invocation of the runtime. A cancellation stops the runtime first."""
        invocation = asyncio.ensure_future(runtime.invoke(input=text))
        try:
            return await asyncio.shield(invocation)
        except asyncio.CancelledError:
            # Fabric answers a cancellation only once the invocation has ended. A stop from
            # here ends the invocation, so the agent does not work on to its deadline.
            await self._stop(runtime)
            await asyncio.wait({invocation})
            if not invocation.cancelled():
                invocation.exception()
            raise

    async def _detach(self, runtime: Runtime | None, attached: EnvironmentHandle) -> None:
        """Stop the runtime, then leave the sandbox as it is. A failure of one step is logged.

        Fabric detaches a run only once no runtime is in the sandbox. So the last run to stop
        detaches the runs that ended before it. A detach changes nothing in the sandbox.
        """
        if runtime is not None:
            await self._stop(runtime)
        async with self._lifecycle:
            if runtime is not None:
                self._runtimes -= 1
            self._attached.append(attached)
            if self._runtimes:
                return
            attachments, self._attached = self._attached, []
            for attachment in attachments:
                try:
                    await self._fabric.release_environment(attachment)
                except Exception as error:
                    _log.warning("the run did not detach from the sandbox: %s", error)

    async def _stop(self, runtime: Runtime) -> None:
        """Stop the runtime. A runtime that is stopped already takes a second stop."""
        try:
            await runtime.stop()
        except Exception as error:
            _log.warning("the runtime did not stop: %s", error)

    async def close(self) -> None:
        await self._end()
        if self._token is not None:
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
        if self._token is None:
            return
        await self._token.revoke()
        if name:
            await asyncio.to_thread(delete_provider, self._gateway(), self._workspace, name)
