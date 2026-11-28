"""The worker's sandbox on OpenShell, on stand-ins for Fabric, the gateway and ``cred-authz``.

No gateway runs here: these tests hold what the worker asks of each, and in which order.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import grpc
import httpx
import pytest
from fabric_testing import Waits, code, result, settings
from nemo_fabric import Fabric, FabricConfig, RunResult
from openshell import GatewayError, SandboxClient, SandboxError, TlsConfig

from m3_worker import sandbox as sandbox_module
from m3_worker.credentials import SandboxToken
from m3_worker.fabric import fabric_config, write_descriptors
from m3_worker.sandbox import OpenShellSandbox
from m3_worker.settings import Settings
from m3_worker.tasks import TaskFailedError, from_inputs


class Authz:
    """Stands in for ``cred-authz``: mints, extends and revokes tokens, and keeps the requests."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any, str | None]] = []
        self.forgets = False
        """Whether the next extension finds no token, as after a restart of ``cred-authz``."""
        self.down = False
        """Whether ``cred-authz`` answers 503 to an extension."""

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
            if self.down:
                return httpx.Response(503, json={"detail": "a secret is missing"})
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
    """Stands in for Fabric: keeps the sandboxes it made and the runs it attached."""

    def __init__(self, gateway: Gateway) -> None:
        self._gateway = gateway
        self.prepared: list[FabricConfig] = []
        self.attached: list[tuple[FabricConfig, Any]] = []
        self.inputs: list[str] = []
        self.result = result(status="succeeded", output={"response": "Done."})
        self.invoking = asyncio.Event()
        self.stopped = asyncio.Event()
        self.waits = False
        """Whether an invocation goes on until the runtime is stopped."""

    async def prepare_environment(self, config: FabricConfig) -> Any:
        assert config.environment is not None
        self.prepared.append(config)
        name = config.environment.settings["sandbox_name"]
        self._gateway.steps.append(f"sandbox {name}")
        return SimpleNamespace(kind="owned", name=name, connection={"sandbox_id": f"id-of-{name}"})

    async def attach_environment(self, config: FabricConfig, reference: Any) -> Any:
        self.attached.append((config, reference.to_mapping()))
        self._gateway.steps.append("attached")
        return SimpleNamespace(kind="attached")

    async def start_runtime_in(self, config: FabricConfig, environment: Any) -> Environments:
        assert environment.kind == "attached"
        self._gateway.steps.append("started")
        return self

    async def invoke(self, *, input: str) -> RunResult:
        self.inputs.append(input)
        self._gateway.steps.append("invoked")
        self.invoking.set()
        if self.waits:
            # As Fabric's own: a cancellation is answered only once the native call has ended,
            # and a stop from another task ends the call.
            native = asyncio.ensure_future(self.stopped.wait())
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

    async def stop(self) -> None:
        if not self.stopped.is_set():
            self._gateway.steps.append("stopped")
        self.stopped.set()

    async def release_environment(self, environment: Any) -> None:
        if environment.kind == "owned":
            self._gateway.steps.append(f"no sandbox {environment.name}")
        else:
            self._gateway.steps.append("detached")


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
    # The runtime stops and the run detaches. The sandbox stays.
    assert gateway.steps == ["attached", "started", "invoked", "stopped", "detached"]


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
    # The token's waits move the clock, so two lives of the token pass at once.
    waits = Waits(hours=2 * setup.credentials.token_hours)
    token = SandboxToken(setup, transport=authz.transport(), clock=waits, sleep=waits.sleep)
    sandbox = OpenShellSandbox(
        setup,
        tmp_path,
        fabric=cast(Fabric, fabric),
        client=cast(SandboxClient, gateway),
        token=token,
    )
    await sandbox.start()
    await asyncio.wait_for(waits.passed.wait(), 60)
    extensions = [(method, path) for method, path, *_ in authz.requests if method == "PUT"]
    assert len(extensions) >= 2
    assert set(extensions) == {("PUT", "/tokens/id-1")}

    # cred-authz restarts, and knows the token no more: the next task gets a new sandbox.
    authz.forgets = True
    waits.go_on(hours=setup.credentials.token_hours)
    await asyncio.wait_for(token.lost.wait(), 60)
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
    assert gateway.steps == ["attached", "started", "invoked", "stopped", "detached"]


async def test_a_second_cancellation_still_waits_for_the_agents_end(
    tmp_path: Path,
    setup: Settings,
    sandbox: OpenShellSandbox,
    gateway: Gateway,
    fabric: Environments,
    monkeypatch: pytest.MonkeyPatch,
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

    async def slow_stop() -> None:
        """A stop that the agent takes a while to follow."""

    monkeypatch.setattr(fabric, "stop", slow_stop)
    gateway.steps.clear()
    run = asyncio.create_task(sandbox.run_agent(config, "Make the flaky test steady."))
    await fabric.invoking.wait()
    # The deadline cancels the task, and then the worker's loop cancels it again.
    run.cancel()
    await asyncio.sleep(0.05)
    run.cancel()
    await asyncio.sleep(0.05)
    # The agent still works in the workspace, so the run has not ended.
    assert not run.done()
    assert "detached" not in gateway.steps
    fabric.stopped.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 30)
    assert gateway.steps == ["attached", "started", "invoked", "detached"]


@pytest.mark.parametrize("hangs", ["stop", "release_environment"])
async def test_a_stop_or_a_detaching_without_an_answer_ends_at_its_limit(
    tmp_path: Path,
    setup: Settings,
    sandbox: OpenShellSandbox,
    gateway: Gateway,
    fabric: Environments,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    hangs: str,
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

    async def no_answer(*arguments: Any) -> None:
        """The gateway takes the call, and never answers it."""
        fabric.stopped.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(fabric, hangs, no_answer)
    monkeypatch.setattr(sandbox_module, "STOP_SECONDS", 0.05)
    run = asyncio.create_task(sandbox.run_agent(config, "Make the flaky test steady."))
    await fabric.invoking.wait()
    run.cancel()
    await asyncio.wait({run}, timeout=10)
    # The run ends, so its workspace is freed for the next task.
    assert run.cancelled()
    said = (
        "the runtime did not stop" if hangs == "stop" else "the run did not detach from the sandbox"
    )
    assert f"{said} within" in caplog.text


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


async def test_a_token_that_ended_without_an_extension_is_lost(
    setup: Settings, authz: Authz
) -> None:
    # cred-authz answers no extension for longer than the token lives.
    authz.down = True
    waits = Waits(hours=2 * setup.credentials.token_hours)
    token = SandboxToken(setup, transport=authz.transport(), clock=waits, sleep=waits.sleep)
    await token.mint("m3-0123456789ab")
    # The token has ended, so the sandbox holds a dead one: the next task makes both again.
    await asyncio.wait_for(token.lost.wait(), 60)
    assert waits.now < datetime(2026, 1, 1, tzinfo=UTC) + timedelta(
        hours=setup.credentials.token_hours, seconds=2
    )
    await token.close()
