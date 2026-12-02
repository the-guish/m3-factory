"""The console's service: the UI under ``/ui/``, its API under ``/api/``."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlencode
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from oneberth_access import Access, Principal, require
from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints, ValidationError
from starlette.responses import Response

from m3_console import github
from m3_console.catalog import Catalog
from m3_console.extensions import URL_PATH as EXTENSIONS_PATH
from m3_console.extensions import Extensions
from m3_console.github import GitHub, GitHubError
from m3_console.guard import allowed_names, host_refusal, read_refusal, write_refusal
from m3_console.neorc import NeorcError, NeorcManager
from m3_console.settings import Settings
from m3_console.ui import STATIC, mount_extensions, mount_ui
from m3_core import task_branch

CODE_TASK_FLOW = "m3_code_task"
"""The neorc flow of a code task: components/worker-neorc/flows/m3_code_task.yaml."""

MAX_BODY_BYTES = 1024 * 1024
"""The largest request the console takes: 1 MiB of JSON."""

MAX_DEPTH = 64
"""The deepest a request's JSON may nest, counting its own object. Deeper JSON would run the
parser and the validators out of stack: the console refuses it before it parses."""

SCREEN_PARAM = "m3_screen"
"""The fixed param that names a task's screen in the console, such as ``x/multi-review/ack``: a
screen of a pack, off the menu, where a person completes the task. My Queue opens it in the place
of neorc's UI."""

QUEUE_TASKS = 500
"""How many tasks the console reads of each queue: the most neorc's manager answers at once."""

MY_RUNS = 25
"""How many runs a page of My Runs holds, unless the request says otherwise."""

MAX_MY_RUNS = 100
"""The most runs a page of My Runs holds."""

RUNS_READ = 100
"""How many runs the console reads of neorc's manager at once, to find a person's among them."""

RUN_READS = 5
"""How many times the console reads neorc's runs for one page of My Runs. neorc's list takes no
starter, so the console reads it page by page, and keeps the person's runs."""

MAX_INPUT_CHARACTERS = 280
"""The longest text of a run's input in My Runs: a description is cut there."""

RunStatus = Literal["active", "succeeded", "failed", "cancelled"]
"""neorc's statuses of a run."""

READ = "m3/console:read"
"""The permission of the console's reads: its lists, the queues, the tasks, the screens."""
START = "m3/runs:start"
"""The permission of the console's writes: a code task, a run of a screen's flow."""

MAX_PROMPT_CHARACTERS = 100_000
"""The longest description of a code task."""

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class NewCodeTask(BaseModel):
    """A code task, as a person chooses it in "+ Code Task": every value from the catalog's
    lists but the description."""

    model_config = ConfigDict(extra="forbid")

    repository: _Text
    base_branch: _Text
    branch: Annotated[str, StringConstraints(strip_whitespace=True), AfterValidator(task_branch)]
    """The branch of the task's work, under ``m3/``. The form proposes one from the
    description."""
    prompt: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_PROMPT_CHARACTERS),
    ]
    """The task's description: what the agent is to change."""
    harness: _Text
    model_provider: _Text
    model: _Text
    reasoning_effort: Annotated[str, StringConstraints(strip_whitespace=True)] = ""
    """One of the agent's efforts, or empty for the harness's default."""
    time_limit_minutes: int


def content_security_policy(shell_url: str | None = None) -> str:
    """Scripts, styles, images and connections from the console's own origin alone, with no
    inline script or style. A compromised file then neither loads more code nor sends what it
    reads to another host. oneberth's shell alone may frame the console, when one is set."""
    ancestors = shell_url or "'none'"
    return (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
        f"form-action 'self'; frame-ancestors {ancestors}"
    )


CONTENT_SECURITY_POLICY = content_security_policy()
"""The policy without a shell: no page may frame the console."""

APPLICATION_TITLE = "m3-factory"
"""The console's title on the icon rail of oneberth's shell."""
ICON = STATIC / "icon.svg"
"""The console's icon on the rail."""


def create_app(
    settings: Settings | None = None,
    *,
    ui: bool | Path = True,
    transport: httpx.AsyncBaseTransport | None = None,
    github_transport: httpx.AsyncBaseTransport | None = None,
    access_transport: Any = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    """The console's ASGI app.

    ``ui`` is ``True`` for the UI in the package or in ``settings.ui_dir``, a folder for
    another one, or ``False`` for the API alone. ``transport`` replaces the network to neorc's
    manager, ``github_transport`` the network to GitHub, ``access_transport`` the network to the
    identity provider (an ``httpx2`` transport), and ``clock`` the time a deadline starts from,
    for tests.

    With ``settings.access``, people sign in with oneberth-access. Each route of the API needs
    ``READ`` or ``START``, and ``GET /api/config`` answers anyone.
    """
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.neorc = None
        app.state.github = None
        async with AsyncExitStack() as stack:
            if settings.neorc_configured:
                client = await stack.enter_async_context(
                    httpx.AsyncClient(
                        base_url=settings.neorc_url or "",
                        headers={"authorization": f"Bearer {settings.neorc_token}"},
                        timeout=settings.neorc_timeout,
                        transport=transport,
                    )
                )
                app.state.neorc = NeorcManager(client)
            if settings.github_token:
                hub = await stack.enter_async_context(
                    github.client(settings.github_token, transport=github_transport)
                )
                app.state.github = GitHub(hub)
            yield

    # No docs pages: FastAPI's load Swagger UI from a CDN, with inline script, on the origin of
    # the console's secret. The spec stays.
    app = FastAPI(
        title="m3-factory console",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    allowed_hosts = allowed_names(settings.allowed_hosts)
    catalog = settings.catalog
    security_headers = {
        "content-security-policy": content_security_policy(settings.shell_url),
        "x-content-type-options": "nosniff",
        "referrer-policy": "same-origin",
    }
    # The shell's page asks from its own origin, with no credentials.
    shell_cors = {"access-control-allow-origin": settings.shell_url} if settings.shell_url else {}
    icon = ICON.read_bytes()
    access = (
        None if settings.access is None else Access(settings.access, transport=access_transport)
    )
    read: list[Any] = [] if access is None else [Depends(require(READ))]
    start: list[Any] = [] if access is None else [Depends(require(START))]

    async def user_of(request: Request) -> str | None:
        """The subject of the person who asks, or ``None``: see ``_user``."""
        return None if access is None else _user(await access.principal_of(request))

    @app.middleware("http")
    async def guard_and_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        refusal = host_refusal(request, allowed_hosts)
        response: Response = (
            JSONResponse({"detail": refusal}, status_code=400)
            if refusal
            else await call_next(request)
        )
        response.headers.update(security_headers)
        return response

    if access is None:
        # Without oneberth-access, the console says what an application on oneberth-access says
        # of itself to oneberth's shell: a title, and an icon on the console's own origin.
        @app.get("/auth/application", include_in_schema=False)
        async def application(request: Request) -> Response:
            described = {"title": APPLICATION_TITLE, "icon": str(request.url_for("icon"))}
            return JSONResponse(described, headers=shell_cors)

        @app.get("/auth/icon", name="icon", include_in_schema=False)
        async def icon_route() -> Response:
            return Response(icon, media_type="image/svg+xml")

    @app.get("/health", tags=["service"])
    async def health() -> dict[str, str]:
        """The service answers. It says nothing of neorc's manager."""
        return {"status": "ok"}

    @app.get("/api/config", tags=["console"])
    async def config() -> dict[str, Any]:
        """What the UI needs to know of the service."""
        return {
            "neorc_configured": settings.neorc_configured,
            "catalog_configured": bool(catalog.agents)
            and (bool(catalog.repositories) or bool(settings.github_token)),
            "repositories_from": "github" if settings.github_token else "catalog",
            "sign_in": access is not None,
        }

    @app.get(
        "/api/code-task/options",
        dependencies=read,
        tags=["console"],
        responses={403: {"description": "The read comes from another site."}},
    )
    async def code_task_options(request: Request) -> dict[str, Any]:
        """The lists of values of "+ Code Task": the repositories with their branches, the
        agents with their efforts and models, and the time limits in minutes."""
        refused = read_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        options = catalog.options()
        hub: GitHub | None = request.app.state.github
        if hub is not None:
            # GitHub's repositories, each with its default branch alone. The UI asks for the
            # branches of the one a person picks.
            try:
                found = await hub.repositories()
            except GitHubError as e:
                raise HTTPException(e.status, e.detail) from None
            options["repositories"] = [
                {"name": r.name, "branches": [r.default_branch]} for r in found
            ]
        return options

    @app.get(
        "/api/code-task/branches",
        dependencies=read,
        tags=["console"],
        responses={
            403: {"description": "The read comes from another site."},
            404: {"description": "The repository is not on the console's list."},
        },
    )
    async def code_task_branches(request: Request, repository: str) -> dict[str, Any]:
        """The branches a code task may start from in ``repository``, the default first."""
        refused = read_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        hub: GitHub | None = request.app.state.github
        try:
            if hub is None:
                listed = catalog.repository(repository)
                if listed is None:
                    raise HTTPException(404, "This repository is not on the console's list.")
                return {"branches": list(listed.branches)}
            found = await hub.repository(repository)
            if found is None:
                raise HTTPException(404, "This repository is not on the console's list.")
            return {"branches": await hub.branches(found)}
        except GitHubError as e:
            raise HTTPException(e.status, e.detail) from None

    @app.post(
        "/api/code-tasks",
        dependencies=start,
        status_code=201,
        tags=["console"],
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": NewCodeTask.model_json_schema()}},
            }
        },
        responses={
            403: {"description": "The write comes from another site."},
            413: {"description": "The body is larger than 1 MiB."},
            415: {"description": "The body is not sent as application/json."},
            422: {"description": "The body is not a code task, or names a value off the lists."},
            502: {"description": "neorc's manager failed, or refused the console's token."},
            503: {"description": "No neorc manager is configured."},
            504: {"description": "neorc's manager did not answer in time."},
        },
    )
    async def start_code_task(request: Request) -> JSONResponse:
        """Start a run of the neorc flow ``m3_code_task`` with the code task, and return it.

        The body is a ``NewCodeTask``. Each value but the description comes from the lists of
        ``GET /api/code-task/options``, and the console refuses another before any call. The
        run's deadline is the time limit from now.
        """
        refused = write_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        hub: GitHub | None = request.app.state.github
        task = _code_task(await _json_object(request), catalog, github_listed=hub is not None)
        if hub is not None:
            try:
                found = await hub.repository(task.repository)
                if found is None:
                    raise _refused("repository", "This repository is not on the console's list.")
                if not await hub.has_branch(found, task.base_branch):
                    raise _refused(
                        "base_branch", f"This branch is not one of {found.name}'s on GitHub."
                    )
            except GitHubError as e:
                raise HTTPException(e.status, e.detail) from None
        neorc = _configured(request)
        deadline = (clock() + timedelta(minutes=task.time_limit_minutes)).astimezone(UTC)
        inputs = {
            "repository": task.repository,
            "base_branch": task.base_branch,
            "branch": task.branch,
            "prompt": task.prompt,
            "harness": task.harness,
            "reasoning_effort": task.reasoning_effort,
            "model_provider": task.model_provider,
            "model": task.model,
            # neorc's form of a datetime, which its handler receives as a datetime.
            "deadline": {"$datetime": deadline.isoformat()},
            # "+ Code Task" runs on the code worker's default runner. A screen of an extension
            # starts m3_code_task with a runner of its own.
            "runner": "",
        }
        try:
            run = await neorc.start_run(CODE_TASK_FLOW, inputs, user=await user_of(request))
        except NeorcError as e:
            raise HTTPException(e.status, e.detail) from None
        base = settings.run_link_base
        return JSONResponse(
            {
                "run_id": run.id,
                "flow": run.flow,
                "status": run.status,
                "deadline": deadline.isoformat().replace("+00:00", "Z"),
                "branch": task.branch,
                "run_url": f"{base}/ui/#/runs/{run.id}" if base else None,
            },
            status_code=201,
        )

    neorc_read_errors: dict[int | str, dict[str, Any]] = {
        403: {"description": "The read comes from another site."},
        502: {"description": "neorc's manager failed, or refused the console's token."},
        503: {"description": "No neorc manager is configured."},
        504: {"description": "neorc's manager did not answer in time."},
    }

    @app.get("/api/queues", dependencies=read, tags=["neorc"], responses=neorc_read_errors)
    async def list_queues(request: Request) -> dict[str, Any]:
        """neorc's declared queues, each with its ``name`` and ``kind``."""
        refused = read_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        neorc = _configured(request)
        try:
            return {"queues": await neorc.queues()}
        except NeorcError as e:
            raise HTTPException(e.status, e.detail) from None

    @app.get("/api/tasks", dependencies=read, tags=["neorc"], responses=neorc_read_errors)
    async def list_tasks(request: Request) -> dict[str, Any]:
        """The tasks of every queue that changed in the last 24 hours, up to 500 of each queue,
        the last published first."""
        refused = read_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        neorc = _configured(request)
        try:
            queues = await neorc.queues()
            pages = await asyncio.gather(
                *(neorc.queue_tasks(str(q.get("name")), limit=QUEUE_TASKS) for q in queues)
            )
        except NeorcError as e:
            raise HTTPException(e.status, e.detail) from None
        tasks = [
            _task(listed["task"], settings.run_link_base, flow=listed.get("flow"))
            for page in pages
            for listed in page
            if isinstance(listed.get("task"), dict)
        ]
        tasks.sort(key=lambda t: t["created_at"] or "", reverse=True)
        return {"tasks": tasks}

    @app.get(
        "/api/tasks/{task_id}",
        dependencies=read,
        tags=["neorc"],
        responses={**neorc_read_errors, 404: {"description": "neorc holds no such task."}},
    )
    async def get_task(task_id: str, request: Request) -> dict[str, Any]:
        """One task, with its inputs."""
        refused = read_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        neorc = _configured(request)
        try:
            delivery = await neorc.task_inputs(task_id)
        except NeorcError as e:
            raise HTTPException(e.status, e.detail) from None
        if delivery is None:
            raise HTTPException(404, "neorc holds no such task.")
        task = _task(delivery["task"], settings.run_link_base)
        task["inputs"] = delivery.get("inputs") or {}
        return task

    @app.get(
        "/api/my-runs",
        dependencies=read,
        tags=["neorc"],
        responses={
            **neorc_read_errors,
            404: {"description": "neorc holds no run to go on from: `before` names none."},
        },
    )
    async def my_runs(
        request: Request,
        status: RunStatus | None = None,
        before: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=MAX_MY_RUNS)] = MY_RUNS,
    ) -> dict[str, Any]:
        """The runs that the person who asks started, of any flow, the newest first.

        neorc records who started each run, and the console keeps the runs of ``starter``: the
        person signed in, wherever they started the run, or the console's own caller for a
        program and without sign-in. ``status`` keeps the runs in that status. ``next`` is the
        ``before`` of the next page, or ``null`` at the end. A page may hold fewer than
        ``limit`` runs, or none, with a ``next``: the console reads 500 of neorc's runs at most
        for one page.
        """
        refused = read_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        neorc = _configured(request)
        runs: list[dict[str, Any]] = []
        cursor = str(before) if before else None
        older = True
        try:
            user = await user_of(request)
            starter = (
                {"kind": "user", "id": user}
                if user
                else {"kind": "service", "id": await neorc.caller()}
            )
            for _ in range(RUN_READS):
                page = await neorc.runs(limit=RUNS_READ, status=status, before=cursor)
                if page is None:
                    raise HTTPException(404, "neorc holds no run to go on from.")
                taken = 0
                for run in page:
                    if len(runs) == limit:
                        break
                    taken += 1
                    if isinstance(run.get("id"), str):
                        cursor = run["id"]
                    if _started_by(run, starter):
                        runs.append(_run(run, settings.run_link_base))
                # neorc's last page is a short one.
                older = taken < len(page) or len(page) == RUNS_READ
                if len(runs) == limit or not older:
                    break
        except NeorcError as e:
            raise HTTPException(e.status, e.detail) from None
        return {"starter": starter, "runs": runs, "next": cursor if older else None}

    @app.get("/api/my-queue", dependencies=read, tags=["neorc"], responses=neorc_read_errors)
    async def my_queue(request: Request) -> dict[str, Any]:
        """The pending tasks of the queues of My Queue, the one that waited longest first, up to
        500 of each queue: tasks for a person to complete.

        ``M3_FACTORY_CONSOLE_MY_QUEUES`` names the queues. Each comes with ``declared``: whether
        neorc's manager holds it. Each task links to its queue's page in neorc's UI, opened on it,
        in ``task_url``. A task whose fixed param ``m3_screen`` names a pack's screen that the
        console lists also has ``screen_url``: that screen's route in the console, for the task.
        """
        refused = read_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        if not settings.my_queues:
            return {"queues": [], "tasks": []}
        neorc = _configured(request)
        try:
            declared = {str(q.get("name")) for q in await neorc.queues()}
            pages = await asyncio.gather(
                *(neorc.pending_tasks(q, limit=QUEUE_TASKS) for q in settings.my_queues)
            )
        except NeorcError as e:
            raise HTTPException(e.status, e.detail) from None
        base = settings.run_link_base
        tasks = [
            {
                **_task(listed["task"], base, flow=listed.get("flow")),
                "task_url": _task_link(base, listed["task"]),
                "screen_url": _screen_link(settings.extensions, listed["task"]),
            }
            for page in pages
            for listed in page
            if isinstance(listed.get("task"), dict) and listed["task"].get("status") == "pending"
        ]
        tasks.sort(key=lambda t: t["created_at"] or "")
        return {
            "queues": [{"name": q, "declared": q in declared} for q in settings.my_queues],
            "tasks": tasks,
        }

    @app.post(
        "/api/tasks/{task_id}/complete",
        dependencies=start,
        tags=["neorc"],
        responses={
            403: {"description": "The write comes from another site."},
            404: {"description": "neorc holds no such task on a queue of My Queue."},
            409: {"description": "The task is no longer pending."},
            413: {"description": "The body is larger than 1 MiB."},
            422: {"description": "The body is no result, or neorc's manager refused it."},
            502: {"description": "neorc's manager failed, or refused the console's token."},
            503: {"description": "No neorc manager is configured."},
            504: {"description": "neorc's manager did not answer in time."},
        },
    )
    async def complete_task(task_id: str, request: Request) -> dict[str, Any]:
        """Complete a pending task of My Queue with a result, for the person who asks.

        The body is ``{"result": ...}``. The console completes the tasks of the queues of
        ``M3_FACTORY_CONSOLE_MY_QUEUES`` alone, and names the person to neorc's manager, as it
        does when it starts a run. Its caller needs ``neorc/queues/<queue>:respond`` on each.
        neorc checks the result against the task's form, when the task has one.
        """
        refused = write_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        body = await _json_object(request)
        if set(body) != {"result"}:
            raise _refused("result", "The body is an object with the task's result alone.")
        neorc = _configured(request)
        try:
            delivery = await neorc.task_inputs(task_id)
            wire = delivery["task"] if delivery is not None else {}
            if wire.get("queue") not in settings.my_queues:
                raise HTTPException(404, "neorc holds no such task on a queue of My Queue.")
            if wire.get("status") != "pending":
                raise HTTPException(409, "The task is no longer pending: someone completed it.")
            await neorc.complete_task(task_id, body["result"], user=await user_of(request))
        except NeorcError as e:
            raise HTTPException(e.status, e.detail) from None
        return {"id": task_id, "status": "completed"}

    extensions = settings.extensions

    @app.get(
        "/api/extensions",
        dependencies=read,
        tags=["extensions"],
        responses={403: {"description": "The read comes from another site."}},
    )
    async def extension_screens(request: Request) -> dict[str, Any]:
        """The screens of the extensions' packs: each with its module, its styles and the flows
        it may start."""
        refused = read_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        return {"screens": [screen.described() for screen in extensions.screens]}

    @app.post(
        "/api/flows/{flow}/runs",
        dependencies=start,
        status_code=201,
        tags=["extensions"],
        responses={
            403: {"description": "The write comes from another site."},
            404: {"description": "No screen of an extension starts this flow."},
            413: {"description": "The body is larger than 1 MiB."},
            422: {"description": "The body is not an object with the run's inputs."},
            502: {
                "description": "neorc's manager failed, refused the console's token or the inputs."
            },
            503: {"description": "No neorc manager is configured."},
            504: {"description": "neorc's manager did not answer in time."},
        },
    )
    async def start_flow_run(flow: str, request: Request) -> JSONResponse:
        """Start a run of a flow that a screen of an extension names, with its inputs.

        The body is ``{"inputs": {...}}``: the flow's inputs, a datetime as
        ``{"$datetime": "..."}``. neorc's manager checks them against the flow.
        """
        refused = write_refusal(request, allowed_hosts)
        if refused:
            raise HTTPException(*refused)
        if flow not in extensions.flows:
            raise HTTPException(404, "No screen of an extension starts this flow.")
        body = await _json_object(request)
        inputs = body.get("inputs")
        if set(body) != {"inputs"} or not isinstance(inputs, dict):
            raise _refused("inputs", "The body is an object with the run's inputs alone.")
        neorc = _configured(request)
        try:
            run = await neorc.start_run(
                flow,
                inputs,
                user=await user_of(request),
                upload="the flows/ of its extension's pack",
            )
        except NeorcError as e:
            raise HTTPException(e.status, e.detail) from None
        base = settings.run_link_base
        return JSONResponse(
            {
                "run_id": run.id,
                "flow": run.flow,
                "status": run.status,
                "run_url": f"{base}/ui/#/runs/{run.id}" if base else None,
            },
            status_code=201,
        )

    if access is not None:
        access.install(app)
    if extensions.directory is not None:
        mount_extensions(app, extensions.directory, EXTENSIONS_PATH)
    if ui:
        directory = ui if isinstance(ui, Path) else settings.ui_dir or STATIC
        mount_ui(app, directory)
    return app


def _configured(request: Request) -> NeorcManager:
    neorc: NeorcManager | None = request.app.state.neorc
    if neorc is None:
        raise HTTPException(
            503,
            "No neorc manager is configured: set M3_FACTORY_CONSOLE_NEORC_URL and "
            "M3_FACTORY_CONSOLE_NEORC_TOKEN_FILE.",
        )
    return neorc


def _user(principal: Principal | None) -> str | None:
    """The subject of the person who asks: someone signed in, or the user that a caller names.
    ``None`` for a caller's system user, and for nobody. The console starts a run for that
    person, and lists their runs; without one, its own caller at neorc stands for them."""
    if principal is None or principal.subject == principal.application:
        return None
    return principal.subject


def _started_by(run: dict[str, Any], starter: dict[str, str]) -> bool:
    """Whether neorc records ``starter`` as the one who started ``run``."""
    by = run.get("started_by")
    return (
        isinstance(by, dict) and by.get("kind") == starter["kind"] and by.get("id") == starter["id"]
    )


def _run(wire: dict[str, Any], run_link_base: str | None) -> dict[str, Any]:
    """A run of neorc's, as My Runs shows it: no output, and each input cut short."""
    run_id = wire.get("id")
    inputs = wire.get("inputs")
    return {
        "id": run_id,
        "run_url": f"{run_link_base}/ui/#/runs/{run_id}" if run_link_base and run_id else None,
        "flow": wire.get("flow"),
        "version": wire.get("version"),
        "status": wire.get("status"),
        "reason": wire.get("reason"),
        "created_at": wire.get("created_at"),
        "finished_at": wire.get("finished_at"),
        "inputs": {
            name: _short(value)
            for name, value in (inputs.items() if isinstance(inputs, dict) else ())
            if isinstance(value, str | int | float | bool)
        },
    }


def _short(value: str | int | float | bool) -> str | int | float | bool:
    if isinstance(value, str) and len(value) > MAX_INPUT_CHARACTERS:
        return value[:MAX_INPUT_CHARACTERS].rstrip() + "…"
    return value


def _task(wire: dict[str, Any], run_link_base: str | None, flow: Any = None) -> dict[str, Any]:
    """A task of neorc's, as the console's screens show it."""
    run_id = wire.get("run_id")
    return {
        "id": wire.get("id"),
        "run_id": run_id,
        "run_url": f"{run_link_base}/ui/#/runs/{run_id}" if run_link_base and run_id else None,
        "flow": flow,
        "queue": wire.get("queue"),
        "handler": wire.get("handler"),
        "status": wire.get("status"),
        "attempts": wire.get("attempts"),
        "lease_expires_at": wire.get("lease_expires_at"),
        "created_at": wire.get("created_at"),
        "started_at": wire.get("started_at"),
        "finished_at": wire.get("finished_at"),
        "result": wire.get("result"),
        "error": wire.get("error"),
    }


def _task_link(run_link_base: str | None, wire: dict[str, Any]) -> str | None:
    """Where a person completes a task: its queue's page in neorc's UI, opened on the task, over
    a year back, so a task that waited long stays on the page."""
    queue, task_id = wire.get("queue"), wire.get("id")
    if not run_link_base or not isinstance(queue, str) or not isinstance(task_id, str):
        return None
    query = urlencode({"window": "1y", "task": task_id})
    return f"{run_link_base}/ui/#/queues/{quote(queue, safe='')}?{query}"


def _screen_link(extensions: Extensions, wire: dict[str, Any]) -> str | None:
    """The console's route of the task's screen, which its fixed param ``m3_screen`` names, with
    the task's id. ``None`` unless the console lists that screen: a flow names no other page."""
    fixed = wire.get("fixed_params")
    route = fixed.get(SCREEN_PARAM) if isinstance(fixed, dict) else None
    task_id = wire.get("id")
    if not isinstance(route, str) or not isinstance(task_id, str):
        return None
    screen = extensions.screen(route)
    if screen is None:
        return None
    return f"#/{screen.route}?{urlencode({'task': task_id})}"


def _refused(field: str, message: str) -> HTTPException:
    """A refusal of one field, in FastAPI's form, which the UI reads."""
    return HTTPException(422, [{"loc": [field], "msg": message, "type": "value_error"}])


def _code_task(
    body: dict[str, Any], catalog: Catalog, *, github_listed: bool = False
) -> NewCodeTask:
    """The code task in ``body``, once each value is on the catalog's lists. With
    ``github_listed``, GitHub lists the repositories, and the caller checks them."""
    try:
        task = NewCodeTask.model_validate(body)
    except ValidationError as e:
        # Without the input: it may hold what JSON cannot carry, such as NaN.
        errors = e.errors(include_url=False, include_context=False, include_input=False)
        raise HTTPException(422, jsonable_encoder(errors)) from None
    if not github_listed:
        repository = catalog.repository(task.repository)
        if repository is None:
            raise _refused("repository", "This repository is not on the console's list.")
        if task.base_branch not in repository.branches:
            raise _refused("base_branch", f"This branch is not on the list of {repository.name}.")
    agent = catalog.agent(task.harness)
    if agent is None:
        raise _refused("harness", "This agent is not on the console's list.")
    if not any(m.provider == task.model_provider and m.model == task.model for m in agent.models):
        raise _refused("model", f"This model is not on the list of {agent.label or agent.harness}.")
    if task.reasoning_effort and task.reasoning_effort not in agent.efforts:
        raise _refused(
            "reasoning_effort", f"This effort is not one of {agent.label or agent.harness}'s."
        )
    if task.time_limit_minutes not in catalog.time_limits:
        raise _refused("time_limit_minutes", "This time limit is not on the console's list.")
    return task


async def _json_object(request: Request) -> dict[str, Any]:
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_BODY_BYTES:
        raise HTTPException(413, "A request is at most 1 MiB of JSON.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, "A request is at most 1 MiB of JSON.")
    if _depth(body) > MAX_DEPTH:
        raise HTTPException(422, f"A request nests at most {MAX_DEPTH} levels deep.")
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(422, "The body is not valid JSON.") from None
    except ValueError:
        # Python refuses to read an integer longer than its limit, 4300 digits by default.
        raise HTTPException(
            422, f"An integer has more than {sys.get_int_max_str_digits()} digits."
        ) from None
    if not isinstance(value, dict):
        raise HTTPException(422, "A request is a JSON object.")
    return value


def _depth(body: bytes | bytearray) -> int:
    """How deep the JSON in ``body`` nests, in one pass and without recursion.

    Brackets inside strings do not count. Invalid JSON gets a number all the same, and the
    parser refuses it next.
    """
    deepest = depth = 0
    in_string = escaped = False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # quote
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):  # [ {
            depth += 1
            deepest = max(deepest, depth)
        elif byte in (0x5D, 0x7D):  # ] }
            depth -= 1
    return deepest
