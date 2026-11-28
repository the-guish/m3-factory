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
from m3_cred_authz import paths, roles
from m3_cred_authz.github import GitHubApp, GitHubRefused, GitHubUnavailable, KeyUnusable
from m3_cred_authz.tokens import Grant, TaskTokens

ANTHROPIC_API_KEY = "anthropic-api-key"

MAX_LIFETIME = timedelta(hours=6)
"""The longest life of a task token, whatever deadline the worker asks for."""

log = logging.getLogger("m3_cred_authz")


class TokenRequest(BaseModel):
    task: str = Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")
    repository: str
    deadline: AwareDatetime

    @field_validator("repository")
    @classmethod
    def names_a_repository(cls, value: str) -> str:
        if not paths.repository_name(value):
            raise ValueError('a repository is "owner/name", without ".git"')
        return value


class TokenResponse(BaseModel):
    id: str
    token: str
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

    @app.post("/tokens", status_code=201, dependencies=[Depends(worker)])
    def mint(request: TokenRequest) -> TokenResponse:
        """Mints a task token, bound to a task and its repository until the task's deadline.

        A token lives no longer than the server's maximum: `expires` holds its true end.
        """
        now = clock()
        if request.deadline <= now:
            raise HTTPException(422, "the deadline has passed")
        expires = min(request.deadline, now + max_lifetime)
        grant, token = tokens.mint(request.task, request.repository, expires)
        log.info(
            "minted %s: task %s, %s, until %s",
            grant.id,
            grant.task,
            grant.repository,
            grant.expires.isoformat(),
        )
        return TokenResponse(id=grant.id, token=token, expires=grant.expires)

    @app.delete("/tokens/{token_id}", status_code=204, dependencies=[Depends(worker)])
    def revoke(token_id: str) -> None:
        """Revokes a task token by its id. A token already gone gets `204` too."""
        grant = tokens.revoke(token_id)
        if grant is not None:
            log.info("revoked %s: task %s", grant.id, grant.task)

    def repository_token(grant: Grant) -> str:
        with grant.lock:
            if grant.github_token is None or not grant.github_token.fresh(clock()):
                grant.github_token = github.token(grant.repository)
            return grant.github_token.token

    def credential(route: str, grant: Grant) -> dict[str, str]:
        """The header that Envoy adds to a request of this route."""
        if route == paths.ANTHROPIC:
            return {"x-api-key": secrets.get(ANTHROPIC_API_KEY)}
        if route == paths.GIT:
            basic = base64.b64encode(f"x-access-token:{repository_token(grant)}".encode())
            return {"authorization": "Basic " + basic.decode()}
        if route == paths.GITHUB_API:
            return {"authorization": "Bearer " + repository_token(grant)}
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
    # `/check` and its `x-task-token`. A `200` allows the request, and its headers hold the
    # credential. Any other status reaches the client as it is.
    @app.api_route(
        "/check/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    def check(request: Request) -> Response:
        grant = tokens.check(request.headers.get("x-task-token", ""))
        if grant is None:
            return refuse(403, "no valid task token")
        raw_path: bytes = request.scope["raw_path"]
        target = paths.parse(raw_path.decode("latin-1").removeprefix("/check"))
        if target is None:
            return refuse(403, "no route accepts this path", grant)
        if target.repository and target.repository.lower() != grant.repository.lower():
            return refuse(403, "the task token names another repository", grant)
        try:
            headers = credential(target.route, grant)
        except GitHubRefused as error:
            return refuse(403, f"GitHub refused the App on {grant.repository}", grant, error)
        except GitHubUnavailable as error:
            return refuse(503, "GitHub gave no token", grant, error)
        except KeyError as error:
            return refuse(503, "a secret is missing", grant, error)
        except KeyUnusable as error:
            return refuse(503, "the GitHub App's key is unusable", grant, error)
        return Response(status_code=200, headers=headers | {"x-m3-task": grant.task})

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
