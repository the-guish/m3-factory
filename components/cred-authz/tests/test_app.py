"""The server of cred-authz: the worker's token API, and the check that Envoy calls."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from authz_testing import (
    ADMIN_TOKEN,
    ANTHROPIC_API_KEY,
    OPENAI_API_KEY,
    WORKER_TOKEN,
    Clock,
    FakeGitHub,
)
from fastapi.testclient import TestClient

from m3_cred_authz.app import create_app
from m3_cred_authz.file_secrets import FileSecretSource
from m3_cred_authz.github import GitHubApp

WORKER = {"authorization": f"Bearer {WORKER_TOKEN}"}
FAR = "2999-01-01T00:00:00Z"

# The header where an allowed check names the client's headers that Envoy removes.
REMOVED = "x-envoy-auth-headers-to-remove"
# The headers where a client may write the task token.
SLOTS = {"x-task-token", "authorization", "x-api-key"}


@pytest.fixture
def client(
    secrets: FileSecretSource, roles_file: str, fake_github: FakeGitHub, authz_clock: Clock
) -> TestClient:
    github = GitHubApp(secrets, "1234", client=fake_github.client(), clock=authz_clock)
    return TestClient(create_app(secrets, github, roles_file, clock=authz_clock))


def mint(
    client: TestClient,
    clock: Clock,
    *repositories: str,
    task: str = "task-1",
    minutes: float = 30,
) -> dict[str, Any]:
    deadline = clock() + timedelta(minutes=minutes)
    response = client.post(
        "/tokens",
        headers=WORKER,
        json={
            "task": task,
            "repositories": list(repositories or ["acme/widgets"]),
            "deadline": deadline.isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    minted: dict[str, Any] = response.json()
    return minted


def move(client: TestClient, token_id: str, deadline: str) -> httpx2.Response:
    return client.put(f"/tokens/{token_id}", headers=WORKER, json={"deadline": deadline})


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def basic_app(app_token: str) -> str:
    """The credential of the git route: the GitHub App token, as git's own user sends it."""
    return basic("x-access-token", app_token)


def check(
    client: TestClient,
    path: str,
    token: str | None = None,
    method: str = "GET",
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    """A check as Envoy sends it. The token goes in `x-task-token`, unless `headers` holds it."""
    headers = dict(headers or {})
    if token:
        headers["x-task-token"] = token
    return client.request(method, "/check" + path, headers=headers)


def removed(response: httpx2.Response) -> set[str]:
    """The client's headers that the answer tells Envoy to remove."""
    return {name.strip() for name in response.headers[REMOVED].split(",")}


# The token API


def test_the_worker_mints_a_token_bound_to_a_task(client: TestClient, authz_clock: Clock) -> None:
    minted = mint(client, authz_clock)
    assert set(minted) == {"id", "token", "repositories", "expires"}
    assert len(minted["token"]) >= 43
    assert minted["repositories"] == ["acme/widgets"]

    response = check(client, "/tools/mcp", minted["token"])
    assert response.status_code == 200
    assert response.headers["x-m3-task"] == "task-1"


def test_a_token_names_a_list_of_repositories(client: TestClient, authz_clock: Clock) -> None:
    minted = mint(client, authz_clock, "acme/widgets", "acme/gadgets", task="sandbox-7")
    assert minted["repositories"] == ["acme/widgets", "acme/gadgets"]

    for path in (
        "/git/github.com/acme/widgets.git/info/refs?service=git-upload-pack",
        "/git/github.com/acme/gadgets.git/git-receive-pack",
        "/github-api/repos/acme/widgets/pulls",
        "/github-api/repos/Acme/Gadgets/pulls/7",
    ):
        response = check(client, path, minted["token"])
        assert response.status_code == 200, path
        # The label of the token's holder goes to Envoy's access log.
        assert response.headers["x-m3-task"] == "sandbox-7"

    for path in (
        "/git/github.com/acme/other.git/info/refs",
        "/github-api/repos/acme/other/pulls",
        "/github-api/repos/acme/widgets-and-more/pulls",
    ):
        assert check(client, path, minted["token"]).status_code == 403, path


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 401),
        ({"authorization": "Bearer unknown"}, 401),
        ({"authorization": f"Basic {WORKER_TOKEN}"}, 401),
        ({"authorization": f"Bearer {ADMIN_TOKEN}"}, 403),
    ],
)
def test_the_token_api_is_the_workers_alone(
    client: TestClient, headers: dict[str, str], status: int
) -> None:
    body = {"task": "t", "repositories": ["acme/widgets"], "deadline": FAR}
    assert client.post("/tokens", headers=headers, json=body).status_code == status
    moved = client.put("/tokens/some-id", headers=headers, json={"deadline": FAR})
    assert moved.status_code == status
    assert client.delete("/tokens/some-id", headers=headers).status_code == status


@pytest.mark.parametrize(
    "body",
    [
        {"task": "t", "repositories": ["acme"], "deadline": FAR},
        {"task": "t", "repositories": ["acme/../other"], "deadline": FAR},
        {"task": "t", "repositories": ["https://github.com/acme/widgets"], "deadline": FAR},
        {"task": "t", "repositories": ["acme/widgets.git"], "deadline": FAR},
        # One name that is no repository refuses the whole list.
        {"task": "t", "repositories": ["acme/widgets", "acme"], "deadline": FAR},
        # A token names one repository at least, in a list.
        {"task": "t", "repositories": [], "deadline": FAR},
        {"task": "t", "repositories": "acme/widgets", "deadline": FAR},
        {"task": "t", "repository": "acme/widgets", "deadline": FAR},
        {"task": "t", "deadline": FAR},
        {"task": "a task\r\nx-api-key: mine", "repositories": ["acme/widgets"], "deadline": FAR},
        {"task": "t", "repositories": ["acme/widgets"], "deadline": "2999-01-01T00:00:00"},
        {"task": "t", "repositories": ["acme/widgets"], "deadline": "2001-01-01T00:00:00Z"},
        {"task": "t", "repositories": ["acme/widgets"]},
    ],
)
def test_a_malformed_request_mints_no_token(client: TestClient, body: dict[str, Any]) -> None:
    assert client.post("/tokens", headers=WORKER, json=body).status_code == 422


def test_a_token_lives_six_hours_at_most(client: TestClient, authz_clock: Clock) -> None:
    body = {"task": "t", "repositories": ["acme/widgets"], "deadline": FAR}
    minted = client.post("/tokens", headers=WORKER, json=body).json()
    assert minted["expires"] == "2026-01-01T06:00:00Z"

    authz_clock.advance(hours=5, minutes=59)
    assert check(client, "/tools/mcp", minted["token"]).status_code == 200
    authz_clock.advance(minutes=1)
    assert check(client, "/tools/mcp", minted["token"]).status_code == 403


def test_a_nearer_deadline_ends_the_token(client: TestClient, authz_clock: Clock) -> None:
    assert mint(client, authz_clock, minutes=30)["expires"] == "2026-01-01T00:30:00Z"


def test_the_token_api_answers_503_without_its_tokens_file(
    client: TestClient, roles_file: str
) -> None:
    Path(roles_file).unlink()
    body = {"task": "t", "repositories": ["acme/widgets"], "deadline": FAR}
    assert client.post("/tokens", headers=WORKER, json=body).status_code == 503
    assert move(client, "some-id", FAR).status_code == 503
    assert client.delete("/tokens/some-id", headers=WORKER).status_code == 503
    # A request without a token is refused before the file is read.
    assert client.post("/tokens", json=body).status_code == 401


def test_a_revoked_token_is_refused(client: TestClient, authz_clock: Clock) -> None:
    minted = mint(client, authz_clock)
    assert check(client, "/anthropic/v1/messages", minted["token"]).status_code == 200

    assert client.delete(f"/tokens/{minted['id']}", headers=WORKER).status_code == 204
    assert check(client, "/anthropic/v1/messages", minted["token"]).status_code == 403
    # The worker's cleanup may run twice.
    assert client.delete(f"/tokens/{minted['id']}", headers=WORKER).status_code == 204


# A token's deadline, moved


def test_the_worker_moves_a_tokens_deadline(client: TestClient, authz_clock: Clock) -> None:
    minted = mint(client, authz_clock, minutes=30)

    authz_clock.advance(minutes=20)
    moved = move(client, minted["id"], "2026-01-01T01:20:00Z")
    assert moved.status_code == 200
    assert moved.json() == {"id": minted["id"], "expires": "2026-01-01T01:20:00Z"}

    # The token outlives its first deadline, and ends at the new one.
    authz_clock.advance(minutes=59)
    assert check(client, "/anthropic/v1/messages", minted["token"]).status_code == 200
    authz_clock.advance(minutes=1)
    assert check(client, "/anthropic/v1/messages", minted["token"]).status_code == 403


def test_a_moved_deadline_stops_six_hours_from_now(client: TestClient, authz_clock: Clock) -> None:
    body = {"task": "sandbox-7", "repositories": ["acme/widgets"], "deadline": FAR}
    minted = client.post("/tokens", headers=WORKER, json=body).json()
    assert minted["expires"] == "2026-01-01T06:00:00Z"

    # A sandbox outlives six hours: its worker moves the deadline every hour or so.
    for hour in range(1, 9):
        authz_clock.advance(hours=1)
        moved = move(client, minted["id"], FAR)
        assert moved.json()["expires"] == f"2026-01-01T{hour + 6:02}:00:00Z"
        assert check(client, "/tools/mcp", minted["token"]).status_code == 200

    # A worker that died moves no deadline, and its token lapses on its own.
    authz_clock.advance(hours=5, minutes=59)
    assert check(client, "/tools/mcp", minted["token"]).status_code == 200
    authz_clock.advance(minutes=1)
    assert check(client, "/tools/mcp", minted["token"]).status_code == 403


def test_a_deadline_moves_nearer_too(client: TestClient, authz_clock: Clock) -> None:
    minted = mint(client, authz_clock, minutes=30)
    assert move(client, minted["id"], "2026-01-01T00:10:00Z").json()["expires"] == (
        "2026-01-01T00:10:00Z"
    )

    authz_clock.advance(minutes=10)
    assert check(client, "/anthropic/v1/messages", minted["token"]).status_code == 403


def test_a_token_gone_or_ended_takes_no_new_deadline(
    client: TestClient, authz_clock: Clock
) -> None:
    assert move(client, "some-id", FAR).status_code == 404

    revoked = mint(client, authz_clock)
    assert client.delete(f"/tokens/{revoked['id']}", headers=WORKER).status_code == 204
    assert move(client, revoked["id"], FAR).status_code == 404

    ended = mint(client, authz_clock, minutes=30)
    authz_clock.advance(minutes=30)
    assert move(client, ended["id"], FAR).status_code == 404
    # The token stays ended.
    assert check(client, "/anthropic/v1/messages", ended["token"]).status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"deadline": "soon"},
        {"deadline": "2999-01-01T00:00:00"},
        {"deadline": "2001-01-01T00:00:00Z"},
        {"expires": FAR},
    ],
)
def test_a_malformed_request_moves_no_deadline(
    client: TestClient, authz_clock: Clock, body: dict[str, str]
) -> None:
    minted = mint(client, authz_clock, minutes=30)
    response = client.put(f"/tokens/{minted['id']}", headers=WORKER, json=body)
    assert response.status_code == 422

    authz_clock.advance(minutes=29)
    assert check(client, "/anthropic/v1/messages", minted["token"]).status_code == 200
    authz_clock.advance(minutes=1)
    assert check(client, "/anthropic/v1/messages", minted["token"]).status_code == 403


# The check: where the task token is


@pytest.mark.parametrize("token", [None, "", "unknown"])
def test_a_request_without_a_valid_task_token_is_refused(
    client: TestClient, authz_clock: Clock, token: str | None
) -> None:
    mint(client, authz_clock)
    response = check(client, "/anthropic/v1/messages", token)
    assert response.status_code == 403
    assert "x-api-key" not in response.headers
    assert "x-m3-task" not in response.headers
    assert REMOVED not in response.headers


@pytest.mark.parametrize(
    "headers",
    [
        {"authorization": "Bearer unknown"},
        {"authorization": "token unknown"},
        {"authorization": basic("x-access-token", "unknown")},
        {"x-api-key": "unknown"},
        {"cookie": "x-task-token={token}"},
        {"proxy-authorization": "Bearer {token}"},
    ],
)
def test_no_slot_passes_a_request_without_a_valid_task_token(
    client: TestClient, authz_clock: Clock, headers: dict[str, str]
) -> None:
    token = mint(client, authz_clock)["token"]
    sent = {name: value.format(token=token) for name, value in headers.items()}
    for path in ("/anthropic/v1/messages", "/openai/v1/responses", "/tools/mcp"):
        response = check(client, path, headers=sent)
        assert response.status_code == 403, path
        assert "x-m3-task" not in response.headers


@pytest.mark.parametrize(
    "slot",
    [
        {"x-task-token": "{token}"},
        # Codex and OpenCode.
        {"authorization": "Bearer {token}"},
        # gh's own scheme.
        {"authorization": "token {token}"},
        # git, which sends Basic with a user's name of its own.
        {"authorization": "Basic {basic}"},
        # Claude Code.
        {"x-api-key": "{token}"},
    ],
)
def test_each_slot_of_a_client_carries_the_task_token(
    client: TestClient, authz_clock: Clock, slot: dict[str, str]
) -> None:
    token = mint(client, authz_clock)["token"]
    encoded = base64.b64encode(f"git:{token}".encode()).decode()
    headers = {name: value.format(token=token, basic=encoded) for name, value in slot.items()}

    for path, credential in (
        ("/anthropic/v1/messages", {"x-api-key": ANTHROPIC_API_KEY}),
        ("/openai/v1/responses", {"authorization": f"Bearer {OPENAI_API_KEY}"}),
        ("/git/github.com/acme/widgets.git/info/refs", {"authorization": basic_app("ghs_1")}),
        ("/github-api/repos/acme/widgets/pulls", {"authorization": "Bearer ghs_1"}),
        ("/tools/mcp", {"x-task-token": token}),
    ):
        response = check(client, path, headers=headers)
        assert response.status_code == 200, (path, response.text)
        assert response.headers["x-m3-task"] == "task-1"
        for name, value in credential.items():
            assert response.headers[name] == value, path


def test_x_task_token_goes_before_the_other_slots(client: TestClient, authz_clock: Clock) -> None:
    first = mint(client, authz_clock, task="task-1")["token"]
    second = mint(client, authz_clock, task="task-2")["token"]
    third = mint(client, authz_clock, task="task-3")["token"]

    headers = {
        "x-task-token": first,
        "authorization": f"Bearer {second}",
        "x-api-key": third,
    }
    assert check(client, "/tools/mcp", headers=headers).headers["x-m3-task"] == "task-1"
    # The tools server gets the token that the check took, and no other.
    assert check(client, "/tools/mcp", headers=headers).headers["x-task-token"] == first

    del headers["x-task-token"]
    assert check(client, "/tools/mcp", headers=headers).headers["x-m3-task"] == "task-2"

    del headers["authorization"]
    assert check(client, "/tools/mcp", headers=headers).headers["x-m3-task"] == "task-3"


def test_an_unknown_x_task_token_is_refused_whatever_the_other_slots_hold(
    client: TestClient, authz_clock: Clock
) -> None:
    token = mint(client, authz_clock)["token"]
    headers = {"x-task-token": "unknown", "authorization": f"Bearer {token}", "x-api-key": token}
    assert check(client, "/anthropic/v1/messages", headers=headers).status_code == 403


def test_a_malformed_basic_value_is_refused(client: TestClient, authz_clock: Clock) -> None:
    token = mint(client, authz_clock)["token"]
    padded = base64.b64encode(f"git:{token}".encode()).decode()
    assert padded.endswith("=")

    for authorization in (
        "Basic",
        "Basic !!!!",
        # The token itself, in no base64.
        f"Basic {token}",
        # The token as the user's name, with no password.
        basic(token, ""),
        # No colon between a user and a password.
        "Basic " + base64.b64encode(token.encode()).decode(),
        # Base64 without its padding.
        "Basic " + padded.rstrip("="),
    ):
        # A later slot does not stand in for a malformed one.
        headers = {"authorization": authorization, "x-api-key": token}
        response = check(client, "/git/github.com/acme/widgets.git/info/refs", headers=headers)
        assert response.status_code == 403, authorization
        assert "authorization" not in response.headers
        assert "x-m3-task" not in response.headers


# The check: the credential of each route


def test_the_anthropic_route_gets_the_api_key(client: TestClient, authz_clock: Clock) -> None:
    token = mint(client, authz_clock)["token"]
    response = check(client, "/anthropic/v1/messages?beta=true", token, "POST")
    assert response.status_code == 200
    assert response.headers["x-api-key"] == ANTHROPIC_API_KEY
    assert "authorization" not in response.headers


def test_the_openai_route_gets_the_api_key_as_bearer(
    client: TestClient, authz_clock: Clock
) -> None:
    token = mint(client, authz_clock)["token"]
    for path in ("/openai/v1/responses", "/openai/v1/chat/completions", "/openai/v1/models?x=1"):
        response = check(client, path, token, "POST")
        assert response.status_code == 200, path
        assert response.headers["authorization"] == f"Bearer {OPENAI_API_KEY}"
        assert "x-api-key" not in response.headers


def test_the_git_route_gets_the_app_token_as_basic(client: TestClient, authz_clock: Clock) -> None:
    token = mint(client, authz_clock)["token"]
    for path in (
        "/git/github.com/acme/widgets.git/info/refs?service=git-upload-pack",
        "/git/github.com/Acme/Widgets/git-receive-pack",
    ):
        response = check(client, path, token)
        assert response.status_code == 200
        scheme, value = response.headers["authorization"].split()
        assert scheme == "Basic"
        assert base64.b64decode(value) == b"x-access-token:ghs_1"


def test_the_github_api_route_gets_the_app_token_as_bearer(
    client: TestClient, authz_clock: Clock
) -> None:
    token = mint(client, authz_clock)["token"]
    response = check(client, "/github-api/repos/acme/widgets/pulls", token)
    assert response.status_code == 200
    assert response.headers["authorization"] == "Bearer ghs_1"
    assert "x-api-key" not in response.headers


def test_the_tools_route_gets_the_task_token_and_no_credential(
    client: TestClient, authz_clock: Clock
) -> None:
    token = mint(client, authz_clock)["token"]
    for headers in (
        {"x-task-token": token},
        {"authorization": f"Bearer {token}"},
        {"authorization": basic("git", token)},
        {"x-api-key": token},
    ):
        response = check(client, "/tools/mcp", method="POST", headers=headers)
        assert response.status_code == 200
        # The tools server reads the token in this header, whichever header the client wrote.
        assert response.headers["x-task-token"] == token
        assert "authorization" not in response.headers
        assert "x-api-key" not in response.headers


@pytest.mark.parametrize(
    ("path", "set_by_the_answer"),
    [
        ("/anthropic/v1/messages", "x-api-key"),
        ("/openai/v1/responses", "authorization"),
        ("/git/github.com/acme/widgets.git/info/refs", "authorization"),
        ("/github-api/repos/acme/widgets/pulls", "authorization"),
        ("/tools/mcp", "x-task-token"),
    ],
)
def test_no_header_of_the_client_passes_an_allowed_check(
    client: TestClient, authz_clock: Clock, path: str, set_by_the_answer: str
) -> None:
    token = mint(client, authz_clock)["token"]
    mine = {"x-task-token": token, "authorization": f"Bearer {token}", "x-api-key": token}

    response = check(client, path, headers=mine)

    assert response.status_code == 200
    # Envoy sets one of the three headers over the client's, and removes the two others.
    assert removed(response) == SLOTS - {set_by_the_answer}
    assert SLOTS & set(response.headers) == {set_by_the_answer}


@pytest.mark.parametrize(
    "path",
    [
        "/git/github.com/acme/other.git/info/refs",
        "/github-api/repos/acme/other/pulls",
        "/github-api/repos/acme/widgets/../other/pulls",
        "/github-api/repos/acme/widgets/%2e%2e/other/pulls",
        "/github-api/user",
        "/unknown",
    ],
)
def test_a_path_outside_the_tasks_repositories_is_refused(
    client: TestClient, authz_clock: Clock, fake_github: FakeGitHub, path: str
) -> None:
    token = mint(client, authz_clock, "acme/widgets", "acme/gadgets")["token"]
    response = check(client, path, token)
    assert response.status_code == 403
    assert "authorization" not in response.headers
    # The refusal still names the task, for Envoy's access log.
    assert response.headers["x-m3-task"] == "task-1"
    assert fake_github.requests == []


def test_a_task_token_past_its_deadline_is_refused(client: TestClient, authz_clock: Clock) -> None:
    token = mint(client, authz_clock, minutes=30)["token"]
    authz_clock.advance(minutes=29)
    assert check(client, "/anthropic/v1/messages", token).status_code == 200
    authz_clock.advance(minutes=1)
    assert check(client, "/anthropic/v1/messages", token).status_code == 403


# The check: the GitHub App tokens


def test_one_app_token_serves_a_task_until_it_nears_its_end(
    client: TestClient, authz_clock: Clock, fake_github: FakeGitHub
) -> None:
    token = mint(client, authz_clock, minutes=120)["token"]
    other = mint(client, authz_clock, task="task-2")["token"]

    for _ in range(3):
        check(client, "/github-api/repos/acme/widgets/pulls", token)
        check(client, "/git/github.com/acme/widgets.git/info/refs", token)
    assert fake_github.minted == 1

    # Each task has a token of its own.
    answer = check(client, "/github-api/repos/acme/widgets", other)
    assert answer.headers["authorization"] == "Bearer ghs_2"

    # Five minutes before the hour ends, the next request gets a new token.
    authz_clock.advance(minutes=55)
    answer = check(client, "/github-api/repos/acme/widgets", token)
    assert answer.headers["authorization"] == "Bearer ghs_3"


def test_each_repository_of_a_token_has_an_app_token_of_its_own(
    client: TestClient, authz_clock: Clock, fake_github: FakeGitHub
) -> None:
    token = mint(client, authz_clock, "acme/widgets", "acme/gadgets", minutes=120)["token"]
    # No request yet needs a repository, so GitHub has minted nothing.
    assert check(client, "/anthropic/v1/messages", token).status_code == 200
    assert fake_github.requests == []

    def app_token(path: str) -> str:
        return check(client, path, token).headers["authorization"]

    assert app_token("/github-api/repos/acme/widgets/pulls") == "Bearer ghs_1"
    assert fake_github.minted == 1
    assert app_token("/github-api/repos/acme/gadgets/pulls") == "Bearer ghs_2"
    assert app_token("/git/github.com/acme/gadgets.git/info/refs") == basic_app("ghs_2")
    assert app_token("/git/github.com/Acme/Widgets.git/info/refs") == basic_app("ghs_1")
    assert fake_github.minted == 2

    # Each App token reaches its own repository alone, with the three permissions of a task.
    asked = [json.loads(request.content) for request in fake_github.requests if request.content]
    permissions = {"contents": "write", "pull_requests": "write", "metadata": "read"}
    assert asked == [
        {"repositories": ["widgets"], "permissions": permissions},
        {"repositories": ["gadgets"], "permissions": permissions},
    ]

    # A token near its end is replaced at the next request for its repository, and not before.
    authz_clock.advance(minutes=55)
    assert app_token("/github-api/repos/acme/gadgets/pulls") == "Bearer ghs_3"
    assert fake_github.minted == 3
    assert app_token("/github-api/repos/acme/widgets/pulls") == "Bearer ghs_4"
    assert app_token("/github-api/repos/acme/gadgets/pulls") == "Bearer ghs_3"


def test_a_repository_without_the_app_is_refused(client: TestClient, authz_clock: Clock) -> None:
    token = mint(client, authz_clock, "acme/widgets", "acme/other")["token"]
    response = check(client, "/github-api/repos/acme/other/pulls", token)
    assert response.status_code == 403
    assert "GitHub refused" in response.text
    # The token's other repository still gets its App token.
    assert check(client, "/github-api/repos/acme/widgets/pulls", token).status_code == 200


def test_a_failing_github_answers_503(
    client: TestClient, authz_clock: Clock, fake_github: FakeGitHub
) -> None:
    fake_github.status = 502
    token = mint(client, authz_clock)["token"]
    response = check(client, "/git/github.com/acme/widgets.git/info/refs", token)
    assert response.status_code == 503
    assert "authorization" not in response.headers


def test_a_missing_secret_answers_503(
    tmp_path: Path, roles_file: str, fake_github: FakeGitHub, authz_clock: Clock
) -> None:
    empty = FileSecretSource(tmp_path / "empty")
    github = GitHubApp(empty, "1234", client=fake_github.client(), clock=authz_clock)
    client = TestClient(create_app(empty, github, roles_file, clock=authz_clock))
    token = mint(client, authz_clock)["token"]
    assert check(client, "/anthropic/v1/messages", token).status_code == 503
    assert check(client, "/openai/v1/responses", token).status_code == 503
    assert check(client, "/github-api/repos/acme/widgets", token).status_code == 503
    assert check(client, "/tools/mcp", token).status_code == 200


def test_a_route_needs_its_own_secret_alone(
    client: TestClient, tmp_path: Path, authz_clock: Clock
) -> None:
    (tmp_path / "secrets" / "openai-api-key").unlink()
    token = mint(client, authz_clock)["token"]
    response = check(client, "/openai/v1/responses", token)
    assert response.status_code == 503
    assert "authorization" not in response.headers
    # A worker that runs Claude Code alone holds no key of OpenAI.
    assert check(client, "/anthropic/v1/messages", token).status_code == 200


def test_an_unusable_key_answers_503(
    client: TestClient, secrets: FileSecretSource, tmp_path: Path, authz_clock: Clock
) -> None:
    (tmp_path / "secrets" / "github-app-private-key").write_text("not a key")
    token = mint(client, authz_clock)["token"]
    response = check(client, "/github-api/repos/acme/widgets", token)
    assert response.status_code == 503
    assert "key is unusable" in response.text
    # The routes that need no key of the App still work.
    assert check(client, "/anthropic/v1/messages", token).status_code == 200


def test_the_tools_route_alone_gets_the_task_token_back(
    client: TestClient, authz_clock: Clock
) -> None:
    token = mint(client, authz_clock)["token"]
    for path in (
        "/anthropic/v1/messages",
        "/openai/v1/responses",
        "/git/github.com/acme/widgets.git/info/refs",
        "/github-api/repos/acme/widgets",
        "/github-api/repos/acme/other",
    ):
        for headers in ({"x-task-token": token}, {"authorization": f"Bearer {token}"}):
            response = check(client, path, headers=headers)
            assert token not in response.text, path
            assert token not in str(response.headers), path

    # A refusal on the tools route holds no token either.
    refused = check(client, "/tools", token)
    assert refused.status_code == 403
    assert token not in refused.text and token not in str(refused.headers)
