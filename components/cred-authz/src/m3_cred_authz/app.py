"""The HTTP server of cred-authz: the check that Envoy calls, and the token API of the worker."""

from __future__ import annotations

import base64
import logging
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, Field, field_validator

from m3_core import AdapterNotFoundError, SecretSource
from m3_core.adapters import load
from m3_cred_authz import paths, roles, slots
from m3_cred_authz.github import GitHubApp, GitHubRefused, GitHubUnavailable, KeyUnusable
from m3_cred_authz.tokens import Grant, Repository, TaskTokens

ANTHROPIC_API_KEY = "anthropic-api-key"
OPENAI_API_KEY = "openai-api-key"

MAX_LIFETIME = timedelta(hours=6)
"""The longest a task token lives past the worker's last word, whatever deadline it asks for."""

# Envoy removes from a request the headers that an allowed check names here.
HEADERS_TO_REMOVE = "x-envoy-auth-headers-to-remove"

log = logging.getLogger("m3_cred_authz")


class TokenRequest(BaseModel):
    task: str = Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")
    repositories: list[str] = Field(min_length=1)
    deadline: AwareDatetime

    @field_validator("repositories")
    @classmethod
    def name_repositories(cls, value: list[str]) -> list[str]:
        for repository in value:
            if not paths.repository_name(repository):
                raise ValueError('a repository is "owner/name", without ".git"')
        return value


class TokenResponse(BaseModel):
    id: str
    token: str
    repositories: list[str]
    expires: datetime


class DeadlineRequest(BaseModel):
    deadline: AwareDatetime


class DeadlineResponse(BaseModel):
    id: str
    expires: datetime


def create_app(
    secrets: SecretSource,
    github: GitHubApp,
    roles_file: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    max_lifetime: timedelta = MAX_LIFETIME,
) -> FastAPI:
    tokens = TaskTokens(clock)
    app = FastAPI(title="m3 cred-authz")

    def worker(authorization: Annotated[str | None, Header()] = None) -> None:
        scheme, _, token = (authorization or "").partition(" ")
        role = None
        if scheme.lower() == "bearer" and token:
            try:
                role = roles.role_of(token, roles_file)
            except OSError as error:
                log.error("the tokens file is unreadable: %s", error)
                raise HTTPException(503, "the tokens file is unreadable") from error
        if role is None:
            raise HTTPException(401, "no known token", {"WWW-Authenticate": "Bearer"})
        if role != "worker":
            raise HTTPException(403, "the token API is the worker's")

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> Response:
        return Response(status_code=204)

    def end(deadline: datetime) -> datetime:
        """The end of a token that asks for this deadline: no further than the longest life."""
        now = clock()
        if deadline <= now:
            raise HTTPException(422, "the deadline has passed")
        return min(deadline, now + max_lifetime)

    @app.post("/tokens", status_code=201, dependencies=[Depends(worker)])
    def mint(request: TokenRequest) -> TokenResponse:
        """Mints a task token, bound to a task and its repositories until a deadline.

        A token lives no longer than the server's maximum: `expires` holds its true end.
        """
        grant, token = tokens.mint(request.task, request.repositories, end(request.deadline))
        log.info(
            "minted %s: task %s, %s, until %s",
            grant.id,
            grant.task,
            ", ".join(request.repositories),
            grant.expires.isoformat(),
        )
        return TokenResponse(
            id=grant.id, token=token, repositories=request.repositories, expires=grant.expires
        )

    @app.put("/tokens/{token_id}", dependencies=[Depends(worker)])
    def move(token_id: str, request: DeadlineRequest) -> DeadlineResponse:
        """Moves the end of a task token to a deadline, nearer or further.

        The end is no further than the server's maximum from now: `expires` holds the true end.
        A token that is gone, or has ended, gets `404`.
        """
        grant = tokens.move(token_id, end(request.deadline))
        if grant is None:
            raise HTTPException(404, "no token of this id is alive")
        log.info("moved %s: task %s, until %s", grant.id, grant.task, grant.expires.isoformat())
        return DeadlineResponse(id=grant.id, expires=grant.expires)

    @app.delete("/tokens/{token_id}", status_code=204, dependencies=[Depends(worker)])
    def revoke(token_id: str) -> None:
        """Revokes a task token by its id. A token already gone gets `204` too."""
        grant = tokens.revoke(token_id)
        if grant is not None:
            log.info("revoked %s: task %s", grant.id, grant.task)

    def app_token(repository: Repository) -> str:
        """The GitHub App token of one repository of a grant, minted at its first use."""
        with repository.lock:
            if repository.github_token is None or not repository.github_token.fresh(clock()):
                repository.github_token = github.token(repository.name)
            return repository.github_token.token

    def credential(route: str, token: str, repository: Repository | None) -> dict[str, str]:
        """The header that Envoy sets on a request of this route."""
        if route == paths.ANTHROPIC:
            return {"x-api-key": secrets.get(ANTHROPIC_API_KEY)}
        if route == paths.OPENAI:
            return {"authorization": "Bearer " + secrets.get(OPENAI_API_KEY)}
        if route == paths.TOOLS:
            # The tools server calls GitHub with the task token, through cred-proxy. The token
            # goes on in this header, whichever header the client wrote it in.
            return {"x-task-token": token}
        if repository is None:
            return {}
        if route == paths.GIT:
            basic = base64.b64encode(f"x-access-token:{app_token(repository)}".encode())
            return {"authorization": "Basic " + basic.decode()}
        if route == paths.GITHUB_API:
            return {"authorization": "Bearer " + app_token(repository)}
        return {}

    def refuse(
        status: int, reason: str, grant: Grant | None = None, error: Exception | None = None
    ) -> Response:
        log.warning(
            "refused, %d: %s%s%s",
            status,
            reason,
            f", task {grant.task}" if grant else "",
            f" ({error})" if error else "",
        )
        headers = {"x-m3-task": grant.task} if grant else {}
        return Response(reason + "\n", status, headers, media_type="text/plain")

    # Envoy's ext_authz filter sends each request here, with its method, its path after
    # `/check` and the headers of `slots.HEADERS`. A `200` allows the request: its headers hold
    # the credential that Envoy sets, and the names of the client's own headers that Envoy
    # removes. Any other status reaches the client as it is.
    @app.api_route(
        "/check/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    def check(request: Request) -> Response:
        token = slots.task_token(request.headers) or ""
        grant = tokens.check(token)
        if grant is None:
            return refuse(403, "no valid task token")
        raw_path: bytes = request.scope["raw_path"]
        target = paths.parse(raw_path.decode("latin-1").removeprefix("/check"))
        if target is None:
            return refuse(403, "no route accepts this path", grant)
        repository = grant.repository(target.repository) if target.repository else None
        if target.repository and repository is None:
            return refuse(403, "the task token does not name this repository", grant)
        try:
            headers = credential(target.route, token, repository)
        except GitHubRefused as error:
            return refuse(403, f"GitHub refused the App on {target.repository}", grant, error)
        except GitHubUnavailable as error:
            return refuse(503, "GitHub gave no token", grant, error)
        except KeyError as error:
            return refuse(503, "a secret is missing", grant, error)
        except KeyUnusable as error:
            return refuse(503, "the GitHub App's key is unusable", grant, error)
        # The client's own credential goes no further: Envoy sets the header of the route's
        # credential over it, and removes the other headers that may hold one.
        removed = ", ".join(name for name in slots.HEADERS if name not in headers)
        answer = headers | {"x-m3-task": grant.task, HEADERS_TO_REMOVE: removed}
        return Response(status_code=200, headers=answer)

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    env = os.environ
    try:
        max_lifetime = timedelta(hours=float(env.get("M3_AUTHZ_TOKEN_MAX_HOURS") or 6))
    except ValueError:
        max_lifetime = timedelta(0)
    if max_lifetime <= timedelta(0):
        sys.exit("M3_AUTHZ_TOKEN_MAX_HOURS holds no number of hours above zero")
    try:
        # A missing file stops the server here, and not at the worker's first request.
        Path(env["M3_AUTHZ_TOKENS_FILE"]).read_text()
        secrets = load(SecretSource)()
        app = create_app(
            secrets,
            GitHubApp(
                secrets,
                env["M3_GITHUB_APP_ID"],
                env.get("M3_GITHUB_API_URL") or "https://api.github.com",
            ),
            env["M3_AUTHZ_TOKENS_FILE"],
            max_lifetime=max_lifetime,
        )
    except (AdapterNotFoundError, OSError) as error:
        sys.exit(str(error))
    except KeyError as error:
        sys.exit(f"the variable {error.args[0]} is not set")
    # Envoy's log holds each request, and this log holds each token and each refusal.
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(env.get("M3_AUTHZ_PORT") or 8443),
        ssl_certfile=env.get("M3_AUTHZ_TLS_CERT") or "/etc/m3/tls/tls.crt",
        ssl_keyfile=env.get("M3_AUTHZ_TLS_KEY") or "/etc/m3/tls/tls.key",
        access_log=False,
    )
