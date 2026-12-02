"""The adapter ``m3.cursor``: a NeMo Fabric runtime is one Cursor chat, and an invocation is one
run of Cursor's CLI, ``cursor-agent``, in print mode, in the runtime's workspace.

The first invocation starts the chat, and the CLI names it in its first line. A later
invocation resumes the chat with ``--resume``. The CLI keeps its chats under its home, in
``~/.cursor/chats/<the workspace's MD5>/<chat>``. The runtime deletes its own chats as it stops:
a workspace outlives the runtime, and nothing resumes a chat of an earlier runtime.

The CLI gets a session's token, never an API key. The CLI trades a key for a token, and Cursor
answers with the token in the response's body, where no gateway swaps a placeholder. So the key
stays outside the sandbox, with m3-factory's token keeper, and the sandbox holds a placeholder of
the token alone (components/worker/, ``cursor_token.py``).

Fabric's lifecycle host starts the module as a program: ``python -m m3_fabric_cursor.adapter``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from nemo_fabric_adapter_contract import models as contract
from nemo_fabric_adapters.common import lifecycle
from nemo_fabric_adapters.common import utils as common_utils

from m3_fabric_cursor.stream import Turn

CLI = "cursor-agent"
"""Cursor's CLI, as ``PATH`` finds it."""
TOKEN_VARIABLE = "CURSOR_AUTH_TOKEN"
"""Where the CLI reads a session's token, and the model's ``api_key_env`` by default."""
KEY_VARIABLE = "CURSOR_API_KEY"
"""Where the CLI reads an API key. The CLI gets none: with one, it would trade it for a token."""
CREDENTIAL_STORE = {"AGENT_CLI_CREDENTIAL_STORE": "memory"}
"""The CLI keeps its credentials in its memory alone, and writes none in its home."""
STOP_SECONDS = 5.0
"""How long a CLI that is stopped gets to end before it is killed."""
EXIT_SECONDS = 15.0
"""How long the CLI gets to exit after its result."""
LINE_LIMIT = 64 * 1024 * 1024
"""The longest line that the CLI may print: a file that the agent writes comes whole, in one."""
STDERR_LINES = 20
"""How many of the CLI's last lines on its standard error a failure keeps."""
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
"""The colours that the CLI writes on its standard error."""


def _refused(code: str, message: str, field: str) -> lifecycle.LifecycleError:
    return lifecycle.LifecycleError(f"cursor_{code}", message, metadata={"field": field})


def chats_of(workspace: Path, home: Path | None = None) -> Path:
    """The folder of a workspace's chats, one folder per chat."""
    root = Path.home() if home is None else home
    return root / ".cursor" / "chats" / hashlib.md5(str(workspace).encode()).hexdigest()


def arguments(
    workspace: Path, model: str, chat: str | None, prompt: str, *, force: bool
) -> list[str]:
    """The CLI's command line for one invocation."""
    line = [CLI, "--print", "--output-format", "stream-json", "--trust"]
    if force:
        line.append("--force")
    line += ["--workspace", str(workspace), "--model", model]
    if chat is not None:
        line.append(f"--resume={chat}")
    # A prompt that opens with a dash would read as an option.
    line.append("\n" + prompt if prompt.startswith("-") else prompt)
    return line


def _model(config: contract.AgentConfig) -> contract.AgentModelConfig:
    model = config.models.get("default")
    if model is None and len(config.models) == 1:
        model = next(iter(config.models.values()))
    if model is None:
        raise _refused("missing_model", "Cursor needs a default model, or one model", "models")
    if model.provider != "cursor":
        raise _refused(
            "invalid_model", "Cursor runs the models of the provider cursor alone", "models"
        )
    return model


class CursorRuntime:
    """One Cursor chat, in the workspace of one NeMo Fabric runtime."""

    def __init__(self) -> None:
        self._workspace: Path | None = None
        self._model = ""
        self._force = False
        self._token = ""
        self._environment: dict[str, str] = {}
        self._runtime_id: str | None = None
        self._chat: str | None = None
        self._chats: set[str] = set()
        self._process: asyncio.subprocess.Process | None = None

    async def start(self, payload: dict[str, Any]) -> None:
        config: contract.AgentConfig = payload["config"]
        context = contract.RuntimeContext.from_mapping(payload["runtime_context"])
        settings = config.harness.settings if config.harness is not None else {}
        force = settings.get("force", False)
        if not isinstance(force, bool):
            raise _refused("invalid_settings", "force is true or false", "harness.settings.force")
        model = _model(config)
        variable = model.api_key_env or TOKEN_VARIABLE
        environment = dict(context.environment.env)
        token = environment.get(variable) or os.environ.get(variable)
        if not token:
            raise lifecycle.LifecycleError(
                "cursor_missing_token",
                f"Cursor's token variable {variable} is not set",
                metadata={"field": "models.api_key_env"},
            )
        workspace = context.environment.workspace
        if workspace is None or not Path(workspace).is_dir():
            raise lifecycle.LifecycleError(
                "cursor_missing_workspace", "Cursor runs in a workspace, and none is there"
            )
        self._workspace = Path(workspace)
        self._model = model.model
        self._force = force
        self._token = token
        self._environment = environment
        self._runtime_id = context.runtime_id

    async def invoke(
        self,
        request: contract.AgentRunRequest,
        context: contract.RuntimeContext,
    ) -> contract.AgentRunResult:
        if self._workspace is None:
            raise lifecycle.LifecycleError("cursor_not_started", "The runtime is not started")
        if context.runtime_id != self._runtime_id:
            raise lifecycle.LifecycleError(
                "cursor_runtime_mismatch", "The invocation does not match the active runtime"
            )
        prompt = common_utils.normalize_user_input(request.input)
        line = arguments(self._workspace, self._model, self._chat, prompt, force=self._force)
        environment = {
            **os.environ,
            **self._environment,
            **CREDENTIAL_STORE,
            TOKEN_VARIABLE: self._token,
            "NO_COLOR": "1",
        }
        environment.pop(KEY_VARIABLE, None)
        try:
            process = await asyncio.create_subprocess_exec(
                *line,
                cwd=self._workspace,
                env=environment,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=LINE_LIMIT,
                # Its own group: the end of an invocation ends every command the CLI started.
                start_new_session=True,
            )
        except OSError as error:
            raise lifecycle.LifecycleError(
                "cursor_cli_missing", f"Cursor's CLI did not start: {error.strerror}"
            ) from None
        self._process = process
        turn = Turn()
        said: deque[str] = deque(maxlen=STDERR_LINES)
        listening = asyncio.create_task(_collect(process.stderr, said))
        try:
            async with asyncio.timeout_at(lifecycle.invocation_deadline(context)):
                await _read(process, turn)
        except TimeoutError:
            return _failed("timeout", "Cursor's CLI ran past the invocation's deadline")
        finally:
            await _stop(process)
            self._process = None
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(listening, STOP_SECONDS)
            if turn.chat is not None:
                self._chats.add(turn.chat)
        failure = turn.failure()
        if failure is not None:
            heard = ANSI.sub("", " ".join(text for text in said if text))
            heard = heard.replace(self._token, "[the token]")
            message = f"{failure} (exit code {process.returncode})"
            return _failed("cli_failed", f"{message}: {heard}" if heard else message)
        self._chat = turn.chat
        return contract.AgentRunResult(
            status=contract.AgentRunStatus.SUCCEEDED,
            output={"response": turn.answer()},
            usage=turn.usage(),
        )

    async def stop(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            await _stop(process)
        if self._workspace is not None:
            chats = chats_of(self._workspace)
            for chat in self._chats:
                shutil.rmtree(chats / chat, ignore_errors=True)
        self._chats = set()
        self._chat = None
        self._workspace = None
        self._token = ""
        self._environment = {}
        self._runtime_id = None


def _failed(code: str, message: str) -> contract.AgentRunResult:
    return contract.AgentRunResult(
        status=contract.AgentRunStatus.FAILED,
        output={},
        error=contract.AgentRunError(code=f"cursor_{code}", message=message),
    )


async def _read(process: asyncio.subprocess.Process, turn: Turn) -> None:
    """Reads the CLI's lines up to its result, then waits a while for it to exit."""
    assert process.stdout is not None
    while turn.result is None:
        raw = await process.stdout.readline()
        if not raw:
            break
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        if isinstance(parsed, Mapping):
            turn.read(parsed)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), EXIT_SECONDS)


async def _collect(stream: asyncio.StreamReader | None, into: deque[str]) -> None:
    """Reads the CLI's standard error to its end, and keeps its last lines."""
    if stream is None:
        return
    while True:
        try:
            raw = await stream.readline()
        except ValueError:
            continue
        if not raw:
            return
        into.append(raw.decode(errors="replace").strip())


async def _stop(process: asyncio.subprocess.Process) -> None:
    """Ends the CLI and the commands that it started: a signal to its group, a bounded wait,
    then a kill. A command that the CLI left running ends with the invocation."""
    if process.returncode is not None:
        common_utils.signal_process_group(process.pid, signal.SIGKILL, fallback_to_pid=False)
        return
    for signum in (signal.SIGTERM, signal.SIGKILL):
        common_utils.signal_process_group(process.pid, signum)
        try:
            await asyncio.wait_for(asyncio.shield(process.wait()), STOP_SECONDS)
            return
        except TimeoutError:
            continue


def main() -> None:
    lifecycle.serve(CursorRuntime, config_loader=contract.AgentConfig.from_mapping)


# What the lifecycle host reports of the software that it runs.
PROVENANCE_PACKAGES = (("adapter", "m3-fabric-cursor", "m3_fabric_cursor.adapter"),)


if __name__ == "__main__":
    main()
