"""The worker's sandbox on OpenShell, on stand-ins for Fabric, the gateway and ``cred-authz``.

No gateway runs here: these tests hold what the worker asks of each, and in which order.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import grpc
import httpx
import pytest
from fabric_testing import code, result, settings
from nemo_fabric import EnvironmentHandle, Fabric, FabricConfig, FabricRuntimeError, RunResult
from openshell import GatewayError, SandboxClient, SandboxError, TlsConfig

from m3_worker import sandbox as sandbox_module
from m3_worker.credentials import SandboxToken
from m3_worker.fabric import fabric_config, write_descriptors
from m3_worker.sandbox import OpenShellSandbox
from m3_worker.settings import Settings
from m3_worker.tasks import TaskFailedError, from_inputs
from m3_worker.telemetry import AgentTelemetry


class Authz:
    """Stands in for ``cred-authz``: mints, extends and revokes tokens, and keeps the requests."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any, str | None]] = []
        self.forgets = False
        """Whether the next extension finds no token, as after a restart of ``cred-authz``."""

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        body: Any = json.loads(request.content) if request.content else None
        path = request.url.path
        self.requests.append((request.method, path, body, request.headers.get("authorization")))
        minted = sum(1 for method, *_ in self.requests if method == "POST")
        # A token ends at the deadline that the worker asks for.
        if request.method == "POST":
            return httpx.Response(
                201,
                json={
                    "id": f"id-{minted}",
                    "token": f"secret-{minted}",
                    "expires": body["deadline"],
                },
            )
        if request.method == "PUT":
            if self.forgets:
                return httpx.Response(404, json={"detail": "no token of this id is alive"})
            answer = {"id": path.rsplit("/", 1)[1], "expires": body["deadline"]}
            return httpx.Response(200, json=answer)
        return httpx.Response(204)


class Refusal(grpc.RpcError):  # type: ignore[misc]
    """A gRPC failure of the gateway, with its status code."""

    def __init__(self, status: grpc.StatusCode) -> None:
        super().__init__(status.name)
        self._status = status

    def code(self) -> grpc.StatusCode:
        return self._status

    def details(self) -> str:
        return str(self._status.name)

    def trailing_metadata(self) -> tuple[()]:
        return ()


class Gateway:
    """Stands in for OpenShell's client: keeps the commands and the providers."""

    def __init__(self) -> None:
        self.steps: list[str] = []
        self.providers: dict[str, Any] = {}
        self.commands: list[dict[str, Any]] = []
        self.gone = False
        self.refuses: grpc.StatusCode | None = None
        """Set, the gateway answers this to a question about the sandbox."""
        self.fails = False
        self._stub = self

    def get(self, name: str, *, workspace: str) -> None:
        if self.refuses is not None:
            raise GatewayError(Refusal(self.refuses))
        if self.gone:
            raise GatewayError(Refusal(grpc.StatusCode.NOT_FOUND))

    def exec(self, sandbox: str, command: list[str], **how: Any) -> Any:
        if self.fails:
            raise SandboxError("the gateway is away")
        self.commands.append({"sandbox": sandbox, "command": command, **how})
        return SimpleNamespace(exit_code=0, stdout="out\n", stderr="")

    def CreateProvider(self, request: Any, *, timeout: float) -> None:
        name = request.provider.metadata.name
        self.steps.append(f"provider {name}")
        self.providers[name] = request

    def DeleteProvider(self, request: Any, *, timeout: float) -> None:
        self.steps.append(f"no provider {request.name}")
        del self.providers[request.name]

    def close(self) -> None:
        self.steps.append("closed")


class Environments:
    """Stands in for Fabric 0.7.0: keeps the sandboxes it made and the runs it attached.

    Like Fabric's own, it refuses a start while another start is in flight, and a release
    while a runtime of the sandbox has not stopped.
    """

    def __init__(self, gateway: Gateway) -> None:
        self._gateway = gateway
        self.prepared: list[FabricConfig] = []
        self.attached: list[tuple[FabricConfig, Any]] = []
        self.started_env: list[dict[str, str]] = []
        """The variables of each runtime that started."""
        self.inputs: list[str] = []
        self.result = result(status="succeeded", output={"response": "Done."})
        self.invoking = asyncio.Event()
        self.waits = False
        """Whether an invocation goes on until its runtime is stopped."""
        self.together = 0
        """Set, an invocation goes on until this many invocations work at once."""
        self.gates: dict[str, asyncio.Event] = {}
        """An invocation of one of these texts goes on until its event is set."""
        self.held: asyncio.Event | None = None
        """Set, a start goes on until this event is set."""
        self.starts_failing = 0
        """The next starts that fail."""
        self.stops_fail = False
        self._starting = False
        self._live = 0
        self._working = 0
        self._all_working = asyncio.Event()

    def _in_use(self, stage: str) -> FabricRuntimeError:
        return FabricRuntimeError(
            "environment has an in-progress or uncertain runtime operation", stage=stage
        )

    async def prepare_environment(self, config: FabricConfig) -> Any:
        assert config.environment is not None
        self.prepared.append(config)
        name = config.environment.settings["sandbox_name"]
        self._gateway.steps.append(f"sandbox {name}")
        return SimpleNamespace(kind="owned", name=name, connection={"sandbox_id": f"id-of-{name}"})

    async def attach_environment(self, config: FabricConfig, reference: Any) -> Any:
        assert config.environment is not None
        self.attached.append((config, reference.to_mapping()))
        self._gateway.steps.append("attached")
        return EnvironmentHandle.from_mapping(
            {
                "environment_id": f"attached-{len(self.attached)}",
                "provider": "openshell",
                "control_location": "in_env_control",
                "workspace": config.environment.workspace,
                "env": dict(config.environment.env),
                "ownership": "caller_owned",
                "connection": dict(config.environment.connection),
            }
        )

    async def start_runtime_in(self, config: FabricConfig, environment: Any) -> Started:
        assert config.environment is not None
        assert isinstance(environment, EnvironmentHandle)
        assert environment.ownership == "caller_owned"
        assert environment.workspace == config.environment.workspace
        self.started_env.append(dict(environment.env))
        if self._starting:
            raise self._in_use("start")
        self._starting = True
        try:
            await asyncio.sleep(0.01)
            if self.held is not None:
                await self.held.wait()
        finally:
            self._starting = False
        if self.starts_failing:
            self.starts_failing -= 1
            self._gateway.steps.append("not started")
            raise FabricRuntimeError("the harness did not start", stage="start")
        self._live += 1
        self._gateway.steps.append("started")
        return Started(self)

    async def _invoke(self, runtime: Started, text: str) -> RunResult:
        self.inputs.append(text)
        self._gateway.steps.append("invoked")
        self.invoking.set()
        if self.together:
            together = self._all_working
            self._working += 1
            if self._working == self.together:
                # The next invocations make a batch of their own.
                self._working = 0
                self._all_working = asyncio.Event()
                together.set()
            await together.wait()
        if text in self.gates:
            await self.gates[text].wait()
        if self.waits:
            # As Fabric's own: a cancellation is answered only once the native call has ended,
            # and a stop from another task ends the call.
            native = asyncio.ensure_future(runtime.stopped.wait())
            try:
                await asyncio.shield(native)
            except asyncio.CancelledError:
                while not native.done():
                    try:
                        await asyncio.sleep(0.01)
                    except asyncio.CancelledError:
                        continue
                raise
        return self.result

    def _stop(self, runtime: Started) -> None:
        if self.stops_fail:
            raise FabricRuntimeError("the harness did not stop", stage="stop")
        self._live -= 1
        self._gateway.steps.append("stopped")
        runtime.stopped.set()

    async def release_environment(self, environment: Any) -> None:
        if self._starting or self._live:
            raise self._in_use("environment_release")
        if isinstance(environment, SimpleNamespace):
            self._gateway.steps.append(f"no sandbox {environment.name}")
        else:
            self._gateway.steps.append(f"detached {environment.workspace}")


class Started:
    """One runtime that the stand-in for Fabric started. A second stop is a no-op."""

    def __init__(self, fabric: Environments) -> None:
        self._fabric = fabric
        self.stopped = asyncio.Event()

    async def invoke(self, *, input: str) -> RunResult:
        return await self._fabric._invoke(self, input)

    async def stop(self) -> None:
        if not self.stopped.is_set():
            self._fabric._stop(self)


@pytest.fixture
def setup(tmp_path: Path) -> Settings:
    read = settings(tmp_path)
    write_descriptors(read, tmp_path)
    return read


@pytest.fixture
def authz() -> Authz:
    return Authz()


@pytest.fixture
def gateway() -> Gateway:
    return Gateway()


@pytest.fixture
def fabric(gateway: Gateway) -> Environments:
    return Environments(gateway)


@pytest.fixture
def sandbox(
    tmp_path: Path, setup: Settings, authz: Authz, gateway: Gateway, fabric: Environments
) -> OpenShellSandbox:
    return OpenShellSandbox(
        setup,
        tmp_path,
        fabric=cast(Fabric, fabric),
        client=cast(SandboxClient, gateway),
        token=SandboxToken(setup, transport=authz.transport()),
    )


async def test_a_sandbox_is_made_with_a_token_for_every_repository(
    sandbox: OpenShellSandbox, authz: Authz, gateway: Gateway, fabric: Environments
) -> None:
    await sandbox.start()
    [(method, path, asked, bearer)] = authz.requests
    [made] = fabric.prepared
    assert made.environment is not None
    name = made.environment.settings["sandbox_name"]
    # The worker's own token asks, and the sandbox's token names the sandbox.
    assert (method, path, bearer) == ("POST", "/tokens", "Bearer the-worker-token")
    assert asked["task"] == name
    assert asked["repositories"] == ["the-guish/m3-factory", "the-guish/fa1"]
    # The gateway holds the token, and the sandbox gets its provider.
    provider = gateway.providers[name].provider
    assert provider.type == "m3-cred-proxy"
    assert dict(provider.credentials) == {"TASK_TOKEN": "secret-1", "TASK_TOKEN_KEY": "secret-1"}
    assert gateway.providers[name].workspace_scope.workspace == "default"
    assert made.environment.settings["providers"] == ["m3-cred-proxy", name]
    assert (made.environment.ownership, made.environment.workspace) == (
        "fabric_owned",
        "/sandbox/workspaces",
    )
    assert gateway.steps == [f"provider {name}", f"sandbox {name}"]
    assert len(name) <= 19


async def test_a_sandbox_that_is_there_is_kept(
    sandbox: OpenShellSandbox, authz: Authz, fabric: Environments
) -> None:
    await sandbox.start()
    await sandbox.start()
    assert len(fabric.prepared) == 1
    assert len(authz.requests) == 1


async def test_a_sandbox_that_is_gone_is_made_again_with_a_token_of_its_own(
    sandbox: OpenShellSandbox, authz: Authz, gateway: Gateway, fabric: Environments
) -> None:
    await sandbox.start()
    first = fabric.prepared[0].environment.settings["sandbox_name"]  # type: ignore[union-attr]
    gateway.gone = True
    await sandbox.start()
    second = fabric.prepared[1].environment.settings["sandbox_name"]  # type: ignore[union-attr]
    assert first != second
    # What was left of the first sandbox ended before the second was made.
    assert [(method, path) for method, path, *_ in authz.requests] == [
        ("POST", "/tokens"),
        ("DELETE", "/tokens/id-1"),
        ("POST", "/tokens"),
    ]
    assert gateway.steps == [
        f"provider {first}",
        f"sandbox {first}",
        f"no sandbox {first}",
        f"no provider {first}",
        f"provider {second}",
        f"sandbox {second}",
    ]
    assert list(gateway.providers) == [second]


async def test_a_run_attaches_to_the_sandbox_with_its_workspaces_folder(
    tmp_path: Path,
    setup: Settings,
    sandbox: OpenShellSandbox,
    gateway: Gateway,
    fabric: Environments,
) -> None:
    await sandbox.start()
    name = fabric.prepared[0].environment.settings["sandbox_name"]  # type: ignore[union-attr]
    config = fabric_config(
        from_inputs(code()),
        setup,
        name="m3-task-1",
        workspace="/sandbox/workspaces/workspace-2",
        timeout_seconds=60.0,
        descriptors=tmp_path,
    )
    gateway.steps.clear()
    ended = await sandbox.run_agent(config, "Make the flaky test steady.")
    assert ended.status == "succeeded"
    assert fabric.inputs == ["Make the flaky test steady."]
    [(attached, reference)] = fabric.attached
    assert attached.environment is not None
    assert reference == {
        "provider": "openshell",
        "resource": {"sandbox_name": name, "sandbox_id": f"id-of-{name}"},
    }
    assert attached.environment.workspace == "/sandbox/workspaces/workspace-2"
    assert attached.environment.ownership == "caller_owned"
    assert attached.environment.connection["sandbox_id"] == f"id-of-{name}"
    # The run's config names the sandbox as the worker made it, so Fabric finds it the same.
    assert attached.environment.settings["sandbox_name"] == name
    assert attached.environment.settings["providers"] == ["m3-cred-proxy", name]
    # The runtime stops. The sandbox and its attachment stay, for the workspace's next run.
    assert gateway.steps == ["attached", "started", "invoked", "stopped"]


async def test_an_agent_is_asked_once_more_in_the_runtime_of_its_first_answer(
    tmp_path: Path,
    setup: Settings,
    sandbox: OpenShellSandbox,
    gateway: Gateway,
    fabric: Environments,
) -> None:
    await sandbox.start()
    config = fabric_config(
        from_inputs(code()),
        setup,
        name="m3-task-1",
        workspace="/sandbox/workspaces/workspace-1",
        timeout_seconds=60.0,
        descriptors=tmp_path,
    )
    gateway.steps.clear()
    read: list[str] = []

    def again(ended: RunResult) -> str | None:
        read.append(str(ended.status))
        return "Answer again."

    await sandbox.run_agent(config, "Make the flaky test steady.", again)
    assert fabric.inputs == ["Make the flaky test steady.", "Answer again."]
    # `again` reads the first result alone: the second answer is the run's.
    assert read == ["succeeded"]
    assert gateway.steps == ["attached", "started", "invoked", "invoked", "stopped"]


async def test_each_run_starts_with_its_own_variables_in_a_workspaces_attachment(
    tmp_path: Path, setup: Settings, sandbox: OpenShellSandbox, fabric: Environments
) -> None:
    await sandbox.start()
    for parent in ("00-aa-01", "00-bb-01"):
        config = fabric_config(
            from_inputs(code()),
            setup,
            name="m3-task-1",
            workspace="/sandbox/workspaces/workspace-1",
            timeout_seconds=60.0,
            descriptors=tmp_path,
            telemetry=AgentTelemetry(env={"TRACEPARENT": parent}),
        )
        await sandbox.run_agent(config, "Make the flaky test steady.")
    # One attachment for the workspace, and each runtime with the variables of its own run.
    assert len(fabric.attached) == 1
    assert fabric.started_env == [{"TRACEPARENT": "00-aa-01"}, {"TRACEPARENT": "00-bb-01"}]


def in_workspace(tmp_path: Path, setup: Settings, n: int) -> FabricConfig:
    """The config of a run in the workspace of this number."""
    return fabric_config(
        from_inputs(code()),
        setup,
        name=f"m3-task-{n}",
        workspace=f"/sandbox/workspaces/workspace-{n}",
        timeout_seconds=60.0,
        descriptors=tmp_path,
    )


async def test_runs_at_once_take_turns_to_start_and_work_together(
    tmp_path: Path,
    setup: Settings,
    sandbox: OpenShellSandbox,
    gateway: Gateway,
    fabric: Environments,
) -> None:
    await sandbox.start()
    name = fabric.prepared[0].environment.settings["sandbox_name"]  # type: ignore[union-attr]
    configs = [in_workspace(tmp_path, setup, n) for n in (1, 2, 3)]
    fabric.together = 3
    gateway.steps.clear()
    for _ in range(2):
        runs = (sandbox.run_agent(config, "Review the pull request.") for config in configs)
        ended = await asyncio.wait_for(asyncio.gather(*runs), 5)
        assert [run.status for run in ended] == ["succeeded"] * 3
    assert gateway.steps.count("started") == 6
    assert gateway.steps.count("stopped") == 6
    # Each workspace is attached once, and detached with the sandbox, once no runtime is there.
    assert gateway.steps.count("attached") == 3
    gateway.steps.clear()
    await sandbox.close()
    assert gateway.steps[:4] == [
        "detached /sandbox/workspaces/workspace-1",
        "detached /sandbox/workspaces/workspace-2",
        "detached /sandbox/workspaces/workspace-3",
        f"no sandbox {name}",
    ]


async def test_a_run_that_ends_waits_on_no_other_runs_start(
    tmp_path: Path, setup: Settings, sandbox: OpenShellSandbox, fabric: Environments
) -> None:
    await sandbox.start()
    fabric.gates["Answer later."] = asyncio.Event()
    first = asyncio.create_task(
        sandbox.run_agent(in_workspace(tmp_path, setup, 1), "Answer later.")
    )
    await fabric.invoking.wait()
    # A second run starts its runtime, and the start goes on meanwhile.
    fabric.held = asyncio.Event()
    second = asyncio.create_task(sandbox.run_agent(in_workspace(tmp_path, setup, 2), "Go on."))
    await asyncio.sleep(0.05)
    fabric.gates["Answer later."].set()
    ended = await asyncio.wait_for(first, 5)
    assert ended.status == "succeeded"
    assert not second.done()
    fabric.held.set()
    assert (await asyncio.wait_for(second, 5)).status == "succeeded"


async def test_a_workspace_keeps_its_attachment_through_a_start_that_fails(
    tmp_path: Path,
    setup: Settings,
    sandbox: OpenShellSandbox,
    gateway: Gateway,
    fabric: Environments,
) -> None:
    await sandbox.start()
    config = in_workspace(tmp_path, setup, 1)
    fabric.starts_failing = 1
    gateway.steps.clear()
    with pytest.raises(FabricRuntimeError, match="the harness did not start"):
        await sandbox.run_agent(config, "Make the flaky test steady.")
    ended = await sandbox.run_agent(config, "Make the flaky test steady.")
    assert ended.status == "succeeded"
    assert gateway.steps == ["attached", "not started", "started", "invoked", "stopped"]


async def test_a_runtime_that_does_not_stop_keeps_the_run_and_the_sandbox_from_ending(
    tmp_path: Path,
    setup: Settings,
    sandbox: OpenShellSandbox,
    gateway: Gateway,
    fabric: Environments,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await sandbox.start()
    fabric.stops_fail = True
    ended = await sandbox.run_agent(in_workspace(tmp_path, setup, 1), "Make the flaky test steady.")
    # The run has its answer. Fabric holds the runtime, and refuses to detach the sandbox.
    assert ended.status == "succeeded"
    assert "the runtime did not stop" in caplog.text
    gateway.steps.clear()
    await sandbox.close()
    assert not any(step.startswith(("detached", "no sandbox")) for step in gateway.steps)
    assert "was not detached" in caplog.text
    assert "may be left behind" in caplog.text


async def test_a_sandbox_made_again_is_attached_anew(
    tmp_path: Path,
    setup: Settings,
    sandbox: OpenShellSandbox,
    gateway: Gateway,
    fabric: Environments,
) -> None:
    await sandbox.start()
    config = in_workspace(tmp_path, setup, 1)
    await sandbox.run_agent(config, "Make the flaky test steady.")
    gateway.gone = True
    await sandbox.start()
    name = fabric.prepared[-1].environment.settings["sandbox_name"]  # type: ignore[union-attr]
    gateway.steps.clear()
    await sandbox.run_agent(config, "Make the flaky test steady.")
    assert gateway.steps == ["attached", "started", "invoked", "stopped"]
    [(_, reference)] = fabric.attached[1:]
    assert reference["resource"]["sandbox_name"] == name


async def test_the_workers_commands_run_in_the_sandbox(
    sandbox: OpenShellSandbox, gateway: Gateway, fabric: Environments
) -> None:
    await sandbox.start()
    name = fabric.prepared[0].environment.settings["sandbox_name"]  # type: ignore[union-attr]
    done = await sandbox.exec(["git", "status"], timeout=12.2, cwd="/sandbox/repos", stdin=b"in")
    assert (done.exit_code, done.stdout, done.stderr) == (0, "out\n", "")
    assert gateway.commands == [
        {
            "sandbox": name,
            "command": ["git", "status"],
            "workspace": "default",
            "workdir": "/sandbox/repos",
            "stdin": b"in",
            "timeout_seconds": 13,
        }
    ]


async def test_a_gateway_that_runs_no_command_fails_the_task(
    sandbox: OpenShellSandbox, gateway: Gateway
) -> None:
    await sandbox.start()
    gateway.fails = True
    with pytest.raises(TaskFailedError, match="the sandbox ran no `git`: the gateway is away"):
        await sandbox.exec(["git", "status"], timeout=10)


async def test_the_sandbox_ends_with_its_token_and_its_provider(
    sandbox: OpenShellSandbox, authz: Authz, gateway: Gateway, fabric: Environments
) -> None:
    await sandbox.start()
    name = fabric.prepared[0].environment.settings["sandbox_name"]  # type: ignore[union-attr]
    gateway.steps.clear()
    await sandbox.close()
    assert gateway.steps == [f"no sandbox {name}", f"no provider {name}", "closed"]
    assert authz.requests[-1][:2] == ("DELETE", "/tokens/id-1")
    assert gateway.providers == {}


async def test_closing_a_sandbox_that_was_never_made_asks_nothing(
    sandbox: OpenShellSandbox, authz: Authz, gateway: Gateway
) -> None:
    await sandbox.close()
    assert authz.requests == []
    assert gateway.steps == ["closed"]


async def test_the_token_is_extended_while_the_sandbox_lives(
    tmp_path: Path, setup: Settings, authz: Authz, gateway: Gateway, fabric: Environments
) -> None:
    assert setup.credentials is not None
    # A token of a few milliseconds, so its extensions come at once.
    brief = setup.model_copy(
        update={"credentials": setup.credentials.model_copy(update={"token_hours": 0.00002})}
    )
    token = SandboxToken(brief, transport=authz.transport(), least_seconds=0.001)
    sandbox = OpenShellSandbox(
        brief,
        tmp_path,
        fabric=cast(Fabric, fabric),
        client=cast(SandboxClient, gateway),
        token=token,
    )
    await sandbox.start()
    await asyncio.sleep(0.2)
    extensions = [(method, path) for method, path, *_ in authz.requests if method == "PUT"]
    assert len(extensions) >= 2
    assert set(extensions) == {("PUT", "/tokens/id-1")}

    # cred-authz restarts, and knows the token no more: the next task gets a new sandbox.
    authz.forgets = True
    await asyncio.wait_for(token.lost.wait(), 5)
    authz.forgets = False
    await sandbox.start()
    assert len(fabric.prepared) == 2
    await sandbox.close()


async def test_a_gateway_that_gives_no_answer_keeps_the_sandbox(
    sandbox: OpenShellSandbox, authz: Authz, gateway: Gateway, fabric: Environments
) -> None:
    await sandbox.start()
    gateway.steps.clear()
    # The gateway is away for a moment. Only its word that the sandbox is gone ends the sandbox.
    gateway.refuses = grpc.StatusCode.UNAVAILABLE
    with pytest.raises(TaskFailedError, match="the gateway did not say whether the sandbox"):
        await sandbox.start()
    assert gateway.steps == []
    assert [method for method, *_ in authz.requests] == ["POST"]
    gateway.refuses = None
    await sandbox.start()
    assert len(fabric.prepared) == 1


async def test_a_cancelled_run_stops_its_agent_while_the_agent_works(
    tmp_path: Path,
    setup: Settings,
    sandbox: OpenShellSandbox,
    gateway: Gateway,
    fabric: Environments,
) -> None:
    await sandbox.start()
    config = fabric_config(
        from_inputs(code()),
        setup,
        name="m3-task-1",
        workspace="/sandbox/workspaces/workspace-1",
        timeout_seconds=7200.0,
        descriptors=tmp_path,
    )
    fabric.waits = True
    gateway.steps.clear()
    run = asyncio.create_task(sandbox.run_agent(config, "Make the flaky test steady."))
    await fabric.invoking.wait()
    run.cancel()
    # The invocation ends by the stop, well before its two hours.
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 5)
    assert gateway.steps == ["attached", "started", "invoked", "stopped"]


@pytest.mark.parametrize(
    ("address", "files", "endpoint", "secure"),
    [
        ("https://openshell-gateway:8080", {}, "openshell-gateway:8080", True),
        ("https://openshell-gateway", {}, "openshell-gateway:443", True),
        ("http://127.0.0.1:18080", {}, "127.0.0.1:18080", False),
        (
            "https://openshell-gateway:8080",
            {"ca_file": Path("/etc/m3/ca.crt")},
            "openshell-gateway:8080",
            True,
        ),
    ],
)
def test_an_https_gateway_gets_a_channel_with_tls(
    tmp_path: Path,
    setup: Settings,
    authz: Authz,
    monkeypatch: pytest.MonkeyPatch,
    address: str,
    files: dict[str, Path],
    endpoint: str,
    secure: bool,
) -> None:
    made: list[tuple[str, TlsConfig | None]] = []

    def client(endpoint: str, *, tls: TlsConfig | None, bearer_token: Any) -> Gateway:
        made.append((endpoint, tls))
        return Gateway()

    monkeypatch.setattr(sandbox_module, "SandboxClient", client)
    placed = setup.model_copy(
        update={
            "connection": {"gateway": address},
            "openshell": setup.openshell.model_copy(update=files),
        }
    )
    sandbox = OpenShellSandbox(
        placed, tmp_path, token=SandboxToken(placed, transport=authz.transport())
    )
    sandbox._gateway()
    [(asked, tls)] = made
    assert asked == endpoint
    if not secure:
        assert tls is None
    else:
        # TLS on the system's roots, unless the settings name a CA.
        assert tls == TlsConfig(ca_path=files.get("ca_file"), cert_path=None, key_path=None)
