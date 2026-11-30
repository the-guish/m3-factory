"""The console with oneberth-access: a person signs in, and the API answers what their roles
permit. The identity provider is oneberth-access's stand-in, and the roles are those of the
console of examples/extensions."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from oneberth_access import load_roles
from oneberth_access.testing import StandInIdentityProvider, sign_in
from starlette.testclient import TestClient

from m3_console import Settings, create_app

PUBLIC_URL = "http://localhost"
ROLES = Path(__file__).parents[3] / "examples" / "extensions" / "console" / "roles.toml"
CALLER_SECRET = "m3-tests caller secret, of 32 characters or more"


@pytest.fixture
def idp() -> StandInIdentityProvider:
    return StandInIdentityProvider()


@pytest.fixture
def console(idp: StandInIdentityProvider) -> Iterator[TestClient]:
    access = idp.config(PUBLIC_URL, roles=load_roles(ROLES), callers={"m3-tests": CALLER_SECRET})
    app = create_app(Settings(access=access), ui=False, access_transport=idp.transport)
    with TestClient(app, base_url=PUBLIC_URL) as client:
        yield client


def test_a_person_signs_in_and_reads_what_the_console_holds(
    console: TestClient, idp: StandInIdentityProvider
) -> None:
    assert console.get("/api/config").json()["sign_in"] is True
    assert console.get("/auth/session").json() == {"principal": None}
    assert console.get("/api/code-task/options").status_code == 401
    assert console.post("/api/code-tasks", json={}).status_code == 401

    sign_in(console, idp, name="Ada Lovelace", groups=["m3-users"])

    principal = console.get("/auth/session").json()["principal"]
    assert principal["name"] == "Ada Lovelace"
    assert principal["roles"] == ["user"]
    assert console.get("/api/code-task/options").status_code == 200
    # Past the check of its permission: the console has no neorc manager.
    assert console.get("/api/queues").status_code == 503

    assert console.post("/auth/logout", headers={"origin": PUBLIC_URL}).status_code == 204
    assert console.get("/api/code-task/options").status_code == 401


def test_a_person_outside_the_groups_reads_nothing(
    console: TestClient, idp: StandInIdentityProvider
) -> None:
    sign_in(console, idp, name="Eve", groups=["visitors"])

    assert console.get("/api/code-task/options").status_code == 403
    assert console.get("/api/tasks").status_code == 403


@pytest.mark.parametrize(("secret", "status"), [(CALLER_SECRET, 200), ("another secret", 401)])
def test_a_caller_reads_with_its_secret(console: TestClient, secret: str, status: int) -> None:
    answer = console.get("/api/code-task/options", headers={"authorization": f"Bearer {secret}"})

    assert answer.status_code == status


def test_without_oneberth_access_nobody_signs_in() -> None:
    with TestClient(create_app(Settings(), ui=False), base_url=PUBLIC_URL) as console:
        assert console.get("/api/config").json()["sign_in"] is False
        assert console.get("/api/code-task/options").status_code == 200
