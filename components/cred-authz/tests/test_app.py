"""The server of cred-authz: the worker's token API, and the check that Envoy calls."""

from __future__ import annotations

import base64
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from authz_testing import ADMIN_TOKEN, ANTHROPIC_API_KEY, WORKER_TOKEN, Clock, FakeGitHub
from fastapi.testclient import TestClient

from m3_cred_authz.app import create_app
from m3_cred_authz.file_secrets import FileSecretSource
from m3_cred_authz.github import GitHubApp

WORKER = {"authorization": f"Bearer {WORKER_TOKEN}"}
FAR = "2999-01-01T00:00:00Z"


@pytest.fixture
def client(
    secrets: FileSecretSource, roles_file: str, fake_github: FakeGitHub, authz_clock: Clock
) -> TestClient:
    github = GitHubApp(secrets, "1234", client=fake_github.client(), clock=authz_clock)
    return TestClient(create_app(secrets, github, roles_file, clock=authz_clock))


def mint(
    client: TestClient,
    clock: Clock,
    repository: str = "acme/widgets",
    task: str = "task-1",
    minutes: float = 30,
) -> dict[str, Any]:
    deadline = clock() + timedelta(minutes=minutes)
    response = client.post(
        "/tokens",
        headers=WORKER,
        json={"task": task, "repository": repository, "deadline": deadline.isoformat()},
    )
    assert response.status_code == 201, response.text
    minted: dict[str, Any] = response.json()
    return minted


def check(
    client: TestClient, path: str, token: str | None = None, method: str = "GET"
) -> httpx2.Response:
    headers = {"x-task-token": token} if token else {}
    return client.request(method, "/check" + path, headers=headers)


# The token API


def test_the_worker_mints_a_token_bound_to_a_task(client: TestClient, authz_clock: Clock) -> None:
    minted = mint(client, authz_clock)
    assert set(minted) == {"id", "token", "expires"}
    assert len(minted["token"]) >= 43

    response = check(client, "/tools/mcp", minted["token"])
    assert response.status_code == 200
    assert response.headers["x-m3-task"] == "task-1"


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
    body = {"task": "t", "repository": "acme/widgets", "deadline": FAR}
    assert client.post("/tokens", headers=headers, json=body).status_code == status
    assert client.delete("/tokens/some-id", headers=headers).status_code == status


@pytest.mark.parametrize(
    "body",
    [
        {"task": "t", "repository": "acme", "deadline": FAR},
        {"task": "t", "repository": "acme/../other", "deadline": FAR},
        {"task": "t", "repository": "https://github.com/acme/widgets", "deadline": FAR},
        {"task": "t", "repository": "acme/widgets.git", "deadline": FAR},
        {"task": "a task\r\nx-api-key: mine", "repository": "acme/widgets", "deadline": FAR},
        {"task": "t", "repository": "acme/widgets", "deadline": "2999-01-01T00:00:00"},
        {"task": "t", "repository": "acme/widgets", "deadline": "2001-01-01T00:00:00Z"},
        {"task": "t", "repository": "acme/widgets"},
    ],
)
def test_a_malformed_request_mints_no_token(client: TestClient, body: dict[str, str]) -> None:
    assert client.post("/tokens", headers=WORKER, json=body).status_code == 422


def test_a_token_lives_six_hours_at_most(client: TestClient, authz_clock: Clock) -> None:
    body = {"task": "t", "repository": "acme/widgets", "deadline": FAR}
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
    body = {"task": "t", "repository": "acme/widgets", "deadline": FAR}
    assert client.post("/tokens", headers=WORKER, json=body).status_code == 503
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


# The check


@pytest.mark.parametrize("token", [None, "", "unknown"])
def test_a_request_without_a_valid_task_token_is_refused(
    client: TestClient, authz_clock: Clock, token: str | None
) -> None:
    mint(client, authz_clock)
    response = check(client, "/anthropic/v1/messages", token)
    assert response.status_code == 403
    assert "x-api-key" not in response.headers
    assert "x-m3-task" not in response.headers


def test_the_anthropic_route_gets_the_api_key(client: TestClient, authz_clock: Clock) -> None:
    token = mint(client, authz_clock)["token"]
    response = check(client, "/anthropic/v1/messages?beta=true", token, "POST")
    assert response.status_code == 200
    assert response.headers["x-api-key"] == ANTHROPIC_API_KEY
    assert "authorization" not in response.headers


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


def test_the_tools_route_gets_no_credential(client: TestClient, authz_clock: Clock) -> None:
    response = check(client, "/tools/mcp", mint(client, authz_clock)["token"], "POST")
    assert response.status_code == 200
    assert "authorization" not in response.headers
    assert "x-api-key" not in response.headers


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
def test_a_path_outside_the_tasks_repository_is_refused(
    client: TestClient, authz_clock: Clock, fake_github: FakeGitHub, path: str
) -> None:
    response = check(client, path, mint(client, authz_clock)["token"])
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


def test_a_repository_without_the_app_is_refused(client: TestClient, authz_clock: Clock) -> None:
    token = mint(client, authz_clock, "acme/other")["token"]
    response = check(client, "/github-api/repos/acme/other/pulls", token)
    assert response.status_code == 403
    assert "GitHub refused" in response.text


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
    assert check(client, "/github-api/repos/acme/widgets", token).status_code == 503
    assert check(client, "/tools/mcp", token).status_code == 200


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


def test_no_answer_holds_the_task_token(client: TestClient, authz_clock: Clock) -> None:
    token = mint(client, authz_clock)["token"]
    for path in ("/anthropic/v1/messages", "/tools/mcp", "/github-api/repos/acme/other"):
        response = check(client, path, token)
        assert token not in response.text
        assert token not in str(response.headers)
