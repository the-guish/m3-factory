"""The ``fabric-openshell`` runner: an agent's task on NeMo Fabric, in the worker's sandbox.

The runner keeps one OpenShell sandbox, with a clone of every repository and a workspace per
task in hand. A task takes a free workspace, runs its two executables there, and then its
agent (docs/architecture/components.md, "A run").
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import uuid
from collections.abc import Coroutine, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nemo_fabric import (
    DiscoveryConfig,
    EnvironmentConfig,
    FabricConfig,
    FabricConfigError,
    FabricError,
    HarnessConfig,
    MetadataConfig,
    ModelConfig,
    RunResult,
    RuntimeConfig,
    SessionRef,
    inspect_adapter,
)
from nemo_fabric_adapter_catalog import get_adapter_descriptor
from pydantic import JsonValue

from m3_core import DEADLINE_ERROR, Outcome, Runner, Task
from m3_worker.answers import (
    CODE_ANSWER,
    REVIEW_ANSWER,
    AnswerRefusedError,
    read,
    structured_answer,
)
from m3_worker.sandbox import HOME, Again, OpenShellSandbox, Ran, Sandbox, environment_settings
from m3_worker.settings import SETTINGS_VARIABLE, Settings
from m3_worker.tasks import (
    CodeTask,
    Repository,
    ReviewTask,
    TaskFailedError,
    TaskRefusedError,
    from_inputs,
)
from m3_worker.workspaces import PullRequest, Workspace, Workspaces

MAX_BODY = 60_000
"""The most of the agent's response that a pull request's description holds."""

PUBLISH_SECONDS = 60.0
"""The time that a code task keeps before its deadline, for its pushes and its drafts."""

SESSION_ERRORS = {
    "session_not_found": (
        "the session's state is not in this worker's sandbox. A session's state lives in the "
        "sandbox of the worker that ran it: it is lost when that sandbox is made again or the "
        "worker restarts, and another worker has none of it"
    ),
    "session_resume_unsupported": "the harness's Fabric adapter resumes no session",
    "session_storage_required": (
        "the harness resumes a session from kept state alone, and the run kept none"
    ),
    "session_adapter_mismatch": "the session is of another harness",
    "session_incompatible": "the session's kept state does not fit this run",
    "state_in_use": (
        "another task holds the session's state now: one task at a time resumes a session"
    ),
    # The worker does not acknowledge a cut-off turn for the task: whoever asked chooses to
    # start a new session, without the task's session.
    "session_recovery_required": (
        "the session's last turn was cut off before it ended, and the worker resumes no such "
        "session. Start a new session: leave the task's session out"
    ),
}
"""Fabric's errors of a session, and what they mean to whoever asked for the task."""

_log = logging.getLogger(__name__)


def fabric_config(
    task: CodeTask | ReviewTask,
    settings: Settings,
    *,
    name: str,
    workspace: str,
    timeout_seconds: float,
    descriptors: Path,
    home: str = HOME,
    keep_state: bool = False,
) -> FabricConfig:
    """Fabric's config of this task's agent: its harness, its model and its workspace.

    The harness and the model's provider come from the task, and their setup from the settings.
    A harness or a provider outside the settings raises ``TaskRefusedError``.

    ``keep_state`` keeps the harness's state in the sandbox's artifacts, in a folder of the
    agent's ``name``, so that a later task resumes its session.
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
        # The SDK's RuntimeConfig has no field of keep_state yet. Its core reads it.
        runtime=RuntimeConfig.model_validate(
            {"timeout_seconds": timeout_seconds, **({"keep_state": True} if keep_state else {})}
        ),
        # The worker owns the sandbox. A run attaches to it, with its own workspace's folder.
        environment=EnvironmentConfig(
            provider="openshell",
            ownership="caller_owned",
            control_location="in_env_control",
            workspace=workspace,
            artifacts=f"{home}/artifacts",
            connection=dict(settings.connection),
            settings=environment_settings(settings),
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


def keeps_sessions(adapter_id: str) -> bool:
    """Whether Fabric's descriptor of the adapter resumes sessions, from state that it keeps.

    Such an adapter declares ``session_resume``, and takes ``runtime.keep_state``.
    """
    descriptor = get_adapter_descriptor(adapter_id)
    capabilities = descriptor.get("capabilities") or {}
    accepts = (descriptor.get("config") or {}).get("accepts") or []
    return capabilities.get("session_resume") is True and "runtime.keep_state" in accepts


def agent_name(job: str) -> str:
    """A new agent's name, for a task whose harness keeps its state: one folder's name.

    Each run gets a name of its own, since one runtime at a time holds an agent's state, and the
    tasks of one neorc run share its id.
    """
    word = re.sub(r"[^A-Za-z0-9_-]", "-", job)[:80]
    return f"m3-task-{word}-{uuid.uuid4().hex[:8]}"


def check(config: FabricConfig) -> None:
    """Ask Fabric whether the harness takes this config, before a workspace is taken for it.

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


def code_input(task: CodeTask, workspace: Workspace, branch: str) -> str:
    """What the agent of a code task reads: where its repositories are, then the prompt."""
    repositories = "\n".join(_where(repository, branch) for repository in task.repositories)
    continued = (
        "The worker pushes a branch that continues another onto that other branch, without "
        "force, and keeps its pull request.\n\n"
        if any(repository.branch is not None for repository in task.repositories)
        else ""
    )
    return (
        f"You work in the folder {workspace.folder}. Each repository below is a folder there, "
        f"on a branch of this task.\n\n{repositories}\n\n"
        f"{_tests(task, workspace)}"
        "Commit your work on those branches. Do not push: the worker pushes each branch and "
        "opens its draft pull request.\n\n"
        f"{continued}"
        f"{CODE_ANSWER}\n\n"
        f"{task.prompt}"
    )


def _where(repository: Repository, branch: str) -> str:
    continues = "" if repository.branch is None else f"which continues {repository.branch}, "
    return (
        f"- {repository.name}: the folder {repository.folder}, on the branch {branch}, "
        f"{continues}from {repository.base_branch}"
    )


def review_input(task: ReviewTask, workspace: Workspace, pull_request: PullRequest) -> str:
    """What the agent of a review task reads: the pull request, where its head is, and its
    question when it has one.

    A task with an answer's schema runs nothing of the pull request's: its agent reads the code,
    and answers in the schema alone.
    """
    folder = task.repository.split("/", 1)[1]
    opening = "The pull request" if task.prompt else "Review the pull request"
    asked = f"{task.prompt}\n\n" if task.prompt else ""
    if task.answer_schema is not None:
        closing = (
            "Change no file, and run nothing of the pull request's: no tests, no scripts. "
            f"{structured_answer(task.answer_schema)}"
        )
    else:
        closing = f"{_on_demand(task, workspace)}Change no file. {REVIEW_ANSWER}"
    return (
        f"{opening} {task.pull_request}: {pull_request.title}\n\n"
        f"Its head is checked out in the folder {folder}, in {workspace.folder}. "
        f"Its base is the branch origin/{pull_request.base_branch}.\n\n"
        f"{asked}{closing}"
    )


def _tests(task: CodeTask, workspace: Workspace) -> str:
    if task.run_tests_exec is None:
        return ""
    return (
        f"The tests passed before you started. {task.run_tests_exec} runs them, "
        f"from {workspace.folder}.\n\n"
    )


def _on_demand(task: ReviewTask, workspace: Workspace) -> str:
    """The executables of a review, which the worker leaves to its agent.

    They are the pull request's own code. So nothing of it runs before the agent chooses to.
    """
    named = [
        f"{path} {does}"
        for path, does in (
            (task.prepare_env_exec, "sets the workspace up"),
            (task.run_tests_exec, "runs the tests"),
        )
        if path is not None
    ]
    if not named:
        return ""
    return (
        f"Nothing of the pull request has run. From {workspace.folder}, "
        f"{', and '.join(named)}. Run them when the review needs them.\n\n"
    )


def outcome_of(
    result: RunResult, *, summary: bool = False, schema: dict[str, Any] | None = None
) -> Outcome:
    """The task's outcome of Fabric's result: the agent's answer, or the run's error.

    The answer is a JSON object, with a ``summary`` when ``summary`` asks for one, and that
    ``schema`` accepts when there is one. A run whose answer is refused ends with an error.
    """
    # The plain form: a result holds only the fields that its adapter filled.
    data = result.to_mapping()
    if data.get("status") == "succeeded":
        try:
            response = read(_response(data), summary=summary, schema=schema)
        except AnswerRefusedError as refused:
            return Outcome(error=f"the agent's answer is refused: {refused}")
        return Outcome(result={"response": response, "usage": data.get("usage")})
    error = data.get("error")
    if not isinstance(error, dict):
        return Outcome(error=f"the run ended as {data.get('status')}")
    code = error.get("code")
    if code in SESSION_ERRORS:
        return Outcome(error=f"{code}: {SESSION_ERRORS[code]} ({error.get('message')})")
    return Outcome(error=f"{code}: {error.get('message')}")


def fabric_error(error: FabricError) -> str:
    """The task's error of an error that Fabric raised. A session's error says what it means."""
    where = f"fabric, at {error.stage or 'an unknown stage'}: {error}"
    if error.code in SESSION_ERRORS:
        return f"{error.code}: {SESSION_ERRORS[error.code]} ({where})"
    return where


def asks_again(*, summary: bool, schema: dict[str, Any] | None = None) -> Again:
    """What the agent is asked once more, when the worker refuses its first answer."""
    asked = (
        CODE_ANSWER
        if summary
        else structured_answer(schema)
        if schema is not None
        else REVIEW_ANSWER
    )

    def again(result: RunResult) -> str | None:
        data = result.to_mapping()
        if data.get("status") != "succeeded":
            return None
        try:
            read(_response(data), summary=summary, schema=schema)
        except AnswerRefusedError as refused:
            return f"Your answer is refused: {refused}. {asked}"
        return None

    return again


def _response(data: Mapping[str, Any]) -> object:
    output = data.get("output")
    return output.get("response") if isinstance(output, dict) else output


class FabricOpenShellRunner(Runner):
    """Runs an agent's task with the harness that the task names, in a workspace of its own."""

    def __init__(
        self, settings: Settings, *, workspaces: int = 1, sandbox: Sandbox | None = None
    ) -> None:
        self._settings = settings
        self._descriptors = tempfile.TemporaryDirectory(prefix="m3-fabric-descriptors-")
        write_descriptors(settings, Path(self._descriptors.name))
        # The harnesses whose adapters keep their state, and so resume sessions.
        self._sessions = {
            adapter_id for adapter_id in settings.harnesses if keeps_sessions(adapter_id)
        }
        self._sandbox = (
            OpenShellSandbox(settings, Path(self._descriptors.name)) if sandbox is None else sandbox
        )
        self._workspaces = Workspaces(self._sandbox, settings, workspaces)
        self._leaving: set[asyncio.Task[None]] = set()

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> FabricOpenShellRunner:
        from m3_worker.__main__ import max_concurrency

        path = environ.get(SETTINGS_VARIABLE)
        if not path:
            raise SystemExit(f"{SETTINGS_VARIABLE} names no file with the runner's settings")
        # A workspace per task in hand: as many as the worker's loop runs at once.
        return cls(Settings.from_file(Path(path)), workspaces=max_concurrency(environ))

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        try:
            asked = from_inputs(task.inputs)
        except TaskRefusedError as refused:
            return Outcome(error=str(refused))
        return await self.run_task(asked, deadline, task_id=task.id)

    async def run_task(
        self, task: CodeTask | ReviewTask, deadline: datetime, *, task_id: str | None = None
    ) -> Outcome:
        """Run the task in a free workspace, and end the run at ``deadline``."""
        seconds = _left(deadline)
        # A code task that has no time for its drafts would lose its agent's work.
        if seconds <= _kept(task):
            return Outcome(error=DEADLINE_ERROR)
        job = task_id or uuid.uuid4().hex[:12]
        try:
            self._refuse_what_cannot_run(task)
        except TaskRefusedError as refused:
            return Outcome(error=str(refused))
        _log.info("task %s runs on %s", job, task.harness.adapter_id)
        try:
            async with asyncio.timeout(seconds):
                return await self._run(task, deadline, job)
        except TimeoutError:
            # The deadline came, or the two executables left the agent no time before it.
            return Outcome(error=DEADLINE_ERROR)
        except TaskFailedError as failed:
            return Outcome(error=str(failed))
        except FabricError as error:
            return Outcome(error=fabric_error(error))

    async def close(self) -> None:
        await self._sandbox.close()

    def _refuse_what_cannot_run(self, task: CodeTask | ReviewTask) -> None:
        """Refuse a repository, a harness, a provider or a setting that this worker lacks."""
        named = (
            [repository.name for repository in task.repositories]
            if isinstance(task, CodeTask)
            else [task.repository]
        )
        for repository in named:
            if repository not in self._settings.repositories:
                raise TaskRefusedError(
                    f"{repository}: this worker keeps no clone of this repository. "
                    f"It keeps: {', '.join(sorted(self._settings.repositories))}."
                )
        if len(set(named)) < len(named):
            raise TaskRefusedError("repositories names a repository twice")
        config = self._config(task, "m3-task", f"{self._sandbox.home}/workspaces", 1.0)
        adapter_id = task.harness.adapter_id
        if task.session is not None and not self._keeps_sessions(adapter_id):
            raise TaskRefusedError(
                f"session: {adapter_id} resumes no session here. Its Fabric adapter declares "
                "no session_resume, or takes no runtime.keep_state."
            )
        check(config)

    def _keeps_sessions(self, adapter_id: str) -> bool:
        # A harness outside the settings is in no list: the config refuses it first.
        return adapter_id in self._sessions

    def _config(
        self, task: CodeTask | ReviewTask, name: str, workspace: str, seconds: float
    ) -> FabricConfig:
        return fabric_config(
            task,
            self._settings,
            name=name,
            workspace=workspace,
            timeout_seconds=seconds,
            descriptors=Path(self._descriptors.name),
            home=self._sandbox.home,
            keep_state=self._keeps_sessions(task.harness.adapter_id),
        )

    def _agent(self, task: CodeTask | ReviewTask, job: str) -> str:
        """The agent's name: the resumed session's, a new one for a harness that keeps its
        state, or the task's."""
        if task.session is not None:
            return task.session.agent
        if self._keeps_sessions(task.harness.adapter_id):
            return agent_name(job)
        return f"m3-task-{job}"

    async def _run(self, task: CodeTask | ReviewTask, deadline: datetime, job: str) -> Outcome:
        workspace = await self._workspaces.reserve()
        code_task = isinstance(task, CodeTask)
        branch = f"m3/task-{job}" if code_task else ""
        try:
            if isinstance(task, CodeTask):
                for repository in task.repositories:
                    await self._workspaces.check_out(workspace, repository, branch)
                text = code_input(task, workspace, branch)
            else:
                pull_request = await self._workspaces.check_out_pull_request(
                    workspace, task.repository, task.number
                )
                text = review_input(task, workspace, pull_request)
            # A code task's workspace is set up and its tests pass before its agent starts. A
            # review's executables are the pull request's own code, so its agent runs them.
            for field in ("prepare_env_exec", "run_tests_exec") if code_task else ():
                path = getattr(task, field)
                if path is not None:
                    await self._workspaces.execute(workspace, field, path, _left(deadline))
            # The agent ends before the deadline, by the time that its drafts take.
            seconds = _left(deadline) - _kept(task)
            if seconds <= 0:
                raise TimeoutError
            agent = self._agent(task, job)
            config = self._config(task, agent, workspace.folder, seconds)
            # The agent answers a second time, when its first answer is refused.
            schema = None if isinstance(task, CodeTask) else task.answer_schema
            again = asks_again(summary=code_task, schema=schema)
            resumed = (
                None
                if task.session is None
                else SessionRef.from_mapping(task.session.ref.model_dump())
            )
            ran = await self._sandbox.run_agent(config, text, again, session=resumed)
            outcome = outcome_of(ran.result, summary=code_task, schema=schema)
            if outcome.error is None and isinstance(task, CodeTask):
                outcome = await self._open_drafts(task, workspace, branch, outcome)
            return _with_session(outcome, agent, ran)
        finally:
            await self._finish(self._leave(task, workspace, branch))

    async def _open_drafts(
        self, task: CodeTask, workspace: Workspace, branch: str, outcome: Outcome
    ) -> Outcome:
        """Open a draft pull request for each repository that the agent committed to.

        A repository whose draft fails leaves the others their drafts. The result names each
        draft that opened and each failure, since an opened draft stays on GitHub.
        """
        assert isinstance(outcome.result, dict)
        # The answer's summary, which its reading has checked.
        answer = outcome.result["response"]
        assert isinstance(answer, dict)
        body = str(answer["summary"])[:MAX_BODY]
        pull_requests: list[dict[str, str]] = []
        uncommitted: list[str] = []
        failed: list[dict[str, str]] = []
        for repository in task.repositories:
            # The task's own branch, or the branch that it continues.
            pushed = repository.branch or branch
            try:
                change = await self._workspaces.change(workspace, repository)
                if change.uncommitted:
                    uncommitted.append(repository.name)
                if change.commits == 0:
                    continue
                link = await self._workspaces.open_draft(
                    workspace, repository, pushed, change.title, body
                )
            except TaskFailedError as failure:
                failed.append(
                    {"repository": repository.name, "branch": pushed, "error": str(failure)}
                )
                continue
            pull_requests.append({"repository": repository.name, "branch": pushed, "url": link})
        if failed and not pull_requests:
            # No draft opened: the task failed, and its error says where.
            raise TaskFailedError(
                "; ".join(f"{failure['repository']}: {failure['error']}" for failure in failed)
            )
        result: dict[str, Any] = {
            **outcome.result,
            "pull_requests": pull_requests,
            "uncommitted": uncommitted,
            "failed": failed,
        }
        return Outcome(result=result)

    async def _leave(self, task: CodeTask | ReviewTask, workspace: Workspace, branch: str) -> None:
        """Take the worktrees off the task's branch, and free the workspace for the next task."""
        named = (
            [repository.name for repository in task.repositories]
            if isinstance(task, CodeTask)
            else [task.repository]
        )
        try:
            for repository in named:
                await self._workspaces.leave(workspace, repository, branch)
        finally:
            await self._workspaces.free(workspace)

    async def _finish(self, leaving: Coroutine[Any, Any, None]) -> None:
        """Carry the leaving through, even when the run is cancelled while it goes on."""
        left = asyncio.create_task(leaving)
        self._leaving.add(left)
        left.add_done_callback(self._leaving.discard)
        await asyncio.shield(left)


def _with_session(outcome: Outcome, agent: str, ran: Ran) -> Outcome:
    """The outcome, with the session that a later task resumes, when the harness kept one.

    The task's ``session`` input takes it as it is.
    """
    if outcome.error is not None or ran.session is None or not isinstance(outcome.result, dict):
        return outcome
    ref = ran.session
    session: dict[str, JsonValue] = {
        "agent": agent,
        "ref": {
            "schema_version": ref.schema_version,
            "adapter_id": ref.adapter_id,
            "session_id": ref.session_id,
        },
    }
    return Outcome(result={**outcome.result, "session": session})


def _left(deadline: datetime) -> float:
    return (deadline - datetime.now(UTC)).total_seconds()


def _kept(task: CodeTask | ReviewTask) -> float:
    """The time before its deadline that a task keeps from its agent."""
    return PUBLISH_SECONDS if isinstance(task, CodeTask) else 0.0


def _listed(names: Mapping[str, object]) -> str:
    return ", ".join(sorted(names))
