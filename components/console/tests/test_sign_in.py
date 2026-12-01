"""The console with oneberth-access: a person signs in, and the API answers what their roles
permit. The identity provider is oneberth-access's stand-in, and the roles are those of the
console of examples/extensions.

A person's runs start in their name at neorc's manager, and My Runs lists the runs that the
manager records as theirs."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from console_testing import CATALOG, NEORC_URL, TOKEN, NeorcRuns, code_task
from oneberth_access import load_roles
from oneberth_access.testing import StandInIdentityProvider, sign_in
from starlette.testclient import TestClient

from m3_console import Settings, create_app
from m3_console.extensions import Extensions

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


# A person's runs, on a stand-in manager that records who started each run.


@pytest.fixture
def neorc() -> NeorcRuns:
    return NeorcRuns()


@pytest.fixture
def with_neorc(
    idp: StandInIdentityProvider, neorc: NeorcRuns, tmp_path: Path
) -> Iterator[TestClient]:
    """The console of ``console``, before the stand-in manager of ``neorc``, with the screen of
    a pack that starts the flow ``acme_word_count``."""
    screen = {"id": "words", "title": "Words", "module": "words.ts", "flows": ["acme_word_count"]}
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "manifest.json").write_text(json.dumps({"screens": [screen]}))
    (tmp_path / "acme" / "words.js").write_text("export function mount(root, host) {}\n")
    access = idp.config(PUBLIC_URL, roles=load_roles(ROLES), callers={"m3-tests": CALLER_SECRET})
    app = create_app(
        Settings(
            neorc_url=NEORC_URL,
            neorc_token=TOKEN,
            catalog=CATALOG,
            access=access,
            extensions=Extensions.from_directory(tmp_path),
        ),
        ui=False,
        transport=httpx.MockTransport(neorc.handle),
        access_transport=idp.transport,
    )
    with TestClient(app, base_url=PUBLIC_URL) as client:
        yield client


def _ids(listed: dict[str, Any]) -> list[str]:
    """The ids of the runs of an answer of ``GET /api/my-runs``."""
    return [run["id"] for run in listed["runs"]]


def test_a_person_starts_a_run_in_their_name_and_finds_it_in_my_runs(
    with_neorc: TestClient, idp: StandInIdentityProvider, neorc: NeorcRuns
) -> None:
    in_neorc = neorc.add("user", "ada-1", flow="word_picker")
    neorc.add("user", "grace-2")
    neorc.add("service", "m3-console")
    sign_in(with_neorc, idp, sub="ada-1", name="Ada Lovelace", groups=["m3-users"])

    started = with_neorc.post("/api/code-tasks", json=code_task(), headers={"origin": PUBLIC_URL})
    listed = with_neorc.get("/api/my-runs")

    assert started.status_code == 201, started.text
    # The console calls with its own secret, and names the person by their subject.
    sent = neorc.received[0]
    assert sent.headers["authorization"] == f"Bearer {TOKEN}"
    assert sent.headers["oneberth-user"] == "ada-1"
    assert listed.json()["starter"] == {"kind": "user", "id": "ada-1"}
    # Hers alone: the one from the console, and the one she started in neorc itself.
    assert _ids(listed.json()) == [started.json()["run_id"], in_neorc["id"]]
    # A person's runs need no name of the console's caller.
    assert "/auth/session" not in neorc.paths()


def test_a_screen_s_run_starts_in_the_person_s_name_too(
    with_neorc: TestClient, idp: StandInIdentityProvider, neorc: NeorcRuns
) -> None:
    sign_in(with_neorc, idp, sub="ada-1", name="Ada Lovelace", groups=["m3-users"])

    started = with_neorc.post(
        "/api/flows/acme_word_count/runs",
        json={"inputs": {"text": "to be or not to be"}},
        headers={"origin": PUBLIC_URL},
    )
    [run] = with_neorc.get("/api/my-runs").json()["runs"]

    assert started.status_code == 201, started.text
    assert neorc.received[0].headers["oneberth-user"] == "ada-1"
    assert (run["id"], run["flow"]) == (started.json()["run_id"], "acme_word_count")
    assert run["inputs"] == {"text": "to be or not to be"}


def test_each_person_finds_their_own_runs(
    with_neorc: TestClient, idp: StandInIdentityProvider, neorc: NeorcRuns
) -> None:
    sign_in(with_neorc, idp, sub="ada-1", name="Ada Lovelace", groups=["m3-users"])
    hers = with_neorc.post(
        "/api/code-tasks", json=code_task(), headers={"origin": PUBLIC_URL}
    ).json()
    assert with_neorc.post("/auth/logout", headers={"origin": PUBLIC_URL}).status_code == 204

    sign_in(with_neorc, idp, sub="grace-2", name="Grace Hopper", groups=["m3-users"])
    theirs = with_neorc.post(
        "/api/code-tasks", json=code_task(), headers={"origin": PUBLIC_URL}
    ).json()

    assert _ids(with_neorc.get("/api/my-runs").json()) == [theirs["run_id"]]
    assert hers["run_id"] != theirs["run_id"]


def test_a_caller_s_runs_are_those_of_the_console_s_caller_at_neorc(
    with_neorc: TestClient, neorc: NeorcRuns
) -> None:
    neorc.add("user", "ada-1")
    as_caller = {"authorization": f"Bearer {CALLER_SECRET}"}

    started = with_neorc.post("/api/code-tasks", json=code_task(), headers=as_caller)
    listed = with_neorc.get("/api/my-runs", headers=as_caller)

    assert started.status_code == 201, started.text
    assert "oneberth-user" not in neorc.received[0].headers
    assert listed.json()["starter"] == {"kind": "service", "id": "m3-console"}
    assert _ids(listed.json()) == [started.json()["run_id"]]


def test_a_caller_that_names_a_user_starts_and_reads_for_them(
    with_neorc: TestClient, neorc: NeorcRuns
) -> None:
    neorc.add("service", "m3-console")
    for_ada = {"authorization": f"Bearer {CALLER_SECRET}", "oneberth-user": "ada-1"}

    started = with_neorc.post("/api/code-tasks", json=code_task(), headers=for_ada)
    listed = with_neorc.get("/api/my-runs", headers=for_ada)

    assert neorc.received[0].headers["oneberth-user"] == "ada-1"
    assert listed.json()["starter"] == {"kind": "user", "id": "ada-1"}
    assert _ids(listed.json()) == [started.json()["run_id"]]


def test_my_runs_need_the_permission_of_the_console_s_reads(
    with_neorc: TestClient, idp: StandInIdentityProvider, neorc: NeorcRuns
) -> None:
    assert with_neorc.get("/api/my-runs").status_code == 401

    sign_in(with_neorc, idp, name="Eve", groups=["visitors"])

    assert with_neorc.get("/api/my-runs").status_code == 403
    assert neorc.received == []


def test_a_person_completes_a_task_of_my_queue_in_their_name(
    idp: StandInIdentityProvider,
) -> None:
    received: list[httpx.Request] = []

    def neorc_answer(request: httpx.Request) -> httpx.Response:
        received.append(request)
        if request.url.path.endswith("/inputs"):
            task = {"id": "t-1", "queue": "review-ack", "status": "pending"}
            return httpx.Response(200, json={"task": task, "inputs": {}})
        return httpx.Response(204)

    access = idp.config(PUBLIC_URL, roles=load_roles(ROLES), callers={"m3-tests": CALLER_SECRET})
    app = create_app(
        Settings(neorc_url=NEORC_URL, neorc_token=TOKEN, access=access, my_queues=("review-ack",)),
        ui=False,
        transport=httpx.MockTransport(neorc_answer),
        access_transport=idp.transport,
    )
    with TestClient(app, base_url=PUBLIC_URL) as client:
        sign_in(client, idp, sub="ada-1", name="Ada Lovelace", groups=["m3-users"])
        response = client.post(
            "/api/tasks/t-1/complete",
            json={"result": {"status": "acknowledged"}},
            headers={"origin": PUBLIC_URL},
        )

    assert response.status_code == 200, response.text
    completed = received[-1]
    assert completed.url.path == "/neorc/tasks/t-1/complete"
    assert completed.headers["authorization"] == f"Bearer {TOKEN}"
    assert completed.headers["oneberth-user"] == "ada-1"
