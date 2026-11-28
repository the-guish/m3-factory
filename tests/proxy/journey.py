"""The journey of a task's credentials, as the worker and the agent make it.

The worker asks cred-authz for a task token. The agent then reaches Anthropic, GitHub and the
tools server through cred-proxy, with the task token alone. tests/proxy/run.sh starts the
servers, and upstream.py stands in for the upstreams.

Python's standard library alone, so the image `python` runs the file as it is.
"""

import hashlib
import http.client
import json
import os
import ssl
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

CLIENT = Path("/client")
TLS = ssl.create_default_context(cafile=str(CLIENT / "ca.crt"))
WORKER_TOKEN = (CLIENT / "worker-token").read_text().strip()
ANTHROPIC_API_KEY = "sk-ant-stand-in-key"
APP_TOKEN = "ghs_stand_in_token"


def call(
    host: str,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | str | None = None,
) -> tuple[int, bytes]:
    """One request, with its path sent as it is written. Returns the status and the body."""
    connection = http.client.HTTPSConnection(host, 8443, context=TLS, timeout=60)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def proxy(
    method: str,
    path: str,
    token: str | None = None,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, bytes]:
    headers = dict(headers or {})
    if token:
        headers["x-task-token"] = token
    return call("cred-proxy", method, path, headers, body)


def echoed(
    method: str,
    path: str,
    token: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> dict[str, Any]:
    """A request that reaches the stand-in, which answers with what it got."""
    status, answer = proxy(method, path, token, headers, body)
    assert status == 200, (status, answer)
    got: dict[str, Any] = json.loads(answer)
    return got


def authz(
    method: str,
    path: str,
    token: str | None = WORKER_TOKEN,
    body: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    headers = {"content-type": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    status, answer = call("cred-authz", method, path, headers, json.dumps(body) if body else None)
    return status, json.loads(answer) if answer else None


def step(title: str) -> None:
    print(f"- {title}", flush=True)


def wait_for_the_servers() -> None:
    deadline = time.monotonic() + 90
    while True:
        try:
            assert call("cred-authz", "GET", "/healthz")[0] == 204
            assert proxy("GET", "/healthz")[0] == 200
            return
        except (OSError, AssertionError):
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def git(
    *arguments: str, cwd: str | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True)
    if check and done.returncode != 0:
        sys.exit(f"git {' '.join(arguments)} failed:\n{done.stdout}{done.stderr}")
    return done


def main() -> None:
    wait_for_the_servers()

    step("the token API is the worker's alone")
    request = {
        "task": "task-1",
        "repository": "acme/widgets",
        "deadline": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
    }
    assert authz("POST", "/tokens", token=None, body=request)[0] == 401
    assert authz("POST", "/tokens", token="another", body=request)[0] == 401

    step("the worker mints a task token")
    status, minted = authz("POST", "/tokens", body=request)
    assert status == 201, (status, minted)
    token = minted["token"]

    step("a request without a valid task token gets 403")
    for path in (
        "/anthropic/v1/messages",
        "/git/github.com/acme/widgets.git/info/refs",
        "/github-api/repos/acme/widgets",
        "/tools/mcp",
    ):
        assert proxy("GET", path)[0] == 403, path
        assert proxy("GET", path, token="another")[0] == 403, path

    step("the Anthropic route adds the API key, and drops the agent's own headers")
    body = json.dumps({"model": "claude", "messages": []}).encode()
    got = echoed(
        "POST",
        "/anthropic/v1/messages?beta=true",
        token,
        {
            "content-type": "application/json",
            "x-api-key": "placeholder",
            "authorization": "Bearer placeholder",
            "cookie": "session=placeholder",
        },
        body,
    )
    assert got["host"] == "api.anthropic.com", got
    assert (got["method"], got["path"]) == ("POST", "/v1/messages?beta=true"), got
    assert got["headers"]["x-api-key"] == ANTHROPIC_API_KEY, got
    assert got["body_sha256"] == hashlib.sha256(body).hexdigest(), got
    for name in ("authorization", "cookie", "x-task-token", "x-m3-task"):
        assert name not in got["headers"], (name, got)
    assert not [name for name in got["headers"] if name.startswith("x-envoy")], got
    assert token not in json.dumps(got), got

    step("git clones the task's repository through the proxy")
    home = Path("/tmp/home")
    home.mkdir()
    os.environ.update(
        HOME=str(home),
        GIT_TERMINAL_PROMPT="0",
        GIT_SSL_CAINFO=str(CLIENT / "ca.crt"),
    )
    # The settings of the sandbox image: git reaches github.com through cred-proxy.
    git(
        "config",
        "--global",
        "url.https://cred-proxy:8443/git/github.com/.insteadOf",
        "https://github.com/",
    )
    git("config", "--global", "http.extraHeader", f"x-task-token: {token}")
    git("config", "--global", "user.name", "m3 agent")
    git("config", "--global", "user.email", "agent@example.com")
    git("clone", "--quiet", "https://github.com/acme/widgets.git", "/tmp/widgets")
    assert Path("/tmp/widgets/README.md").read_text() == "# acme/widgets\n"

    step("git pushes a branch, with a pack larger than git's buffer")
    git("switch", "--quiet", "--create", "m3/task-1", cwd="/tmp/widgets")
    Path("/tmp/widgets/blob.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    git("add", "blob.bin", cwd="/tmp/widgets")
    git("commit", "--quiet", "--message", "the agent's work", cwd="/tmp/widgets")
    git("push", "--quiet", "origin", "m3/task-1", cwd="/tmp/widgets")
    pushed = git("rev-parse", "HEAD", cwd="/tmp/widgets").stdout.strip()
    remote = git("ls-remote", "https://github.com/acme/widgets.git", "refs/heads/m3/task-1").stdout
    assert remote.split() == [pushed, "refs/heads/m3/task-1"], remote

    step("git gets 403 on another repository")
    refused = git("clone", "https://github.com/acme/other.git", "/tmp/other", check=False)
    assert refused.returncode != 0 and "403" in refused.stderr, refused.stderr

    step("the GitHub API route adds the App token, for the task's repository alone")
    got = echoed("GET", "/github-api/repos/acme/widgets/pulls?state=open", token)
    assert got["host"] == "api.github.com", got
    assert got["path"] == "/repos/acme/widgets/pulls?state=open", got
    assert got["headers"]["authorization"] == f"Bearer {APP_TOKEN}", got
    assert "x-task-token" not in got["headers"], got
    for path in (
        "/github-api/repos/acme/other/pulls",
        "/github-api/user",
        "/github-api/graphql",
        "/github-api/repos/acme/widgets/../other/pulls",
        "/github-api/repos/acme/widgets/%2e%2e/other/pulls",
        "/github-api/repos/acme/widgets/..%2fother/pulls",
        "/github-api/repos/acme/widgets/%252e%252e/other/pulls",
        "/github-api//repos/acme/other/pulls",
        "/anthropic/../github-api/repos/acme/other/pulls",
    ):
        status, answer = proxy("GET", path, token)
        assert status in (400, 403), (path, status, answer)
        assert APP_TOKEN.encode() not in answer, path
    # Envoy has no route for another path, and answers it without asking cred-authz.
    assert proxy("GET", "/elsewhere", token)[0] == 404

    step("the tools route keeps the task token, and adds no credential")
    got = echoed("POST", "/tools/mcp", token, {"authorization": "Bearer placeholder"}, b"{}")
    assert (got["method"], got["path"]) == ("POST", "/mcp"), got
    assert got["headers"]["x-task-token"] == token, got
    assert "authorization" not in got["headers"] and "x-api-key" not in got["headers"], got

    step("a repository without the App gets 403, and a failing GitHub 503")
    for repository, expected in (("acme/other", 403), ("acme/broken", 503)):
        status, other = authz("POST", "/tokens", body=request | {"repository": repository})
        assert status == 201, (status, other)
        status, answer = proxy("GET", f"/github-api/repos/{repository}/pulls", other["token"])
        assert status == expected, (repository, status, answer)
        # The task's other routes still work.
        assert proxy("GET", "/anthropic/v1/models", other["token"])[0] == 200

    step("the worker revokes the task token")
    assert authz("DELETE", f"/tokens/{minted['id']}")[0] == 204
    assert proxy("GET", "/anthropic/v1/messages", token)[0] == 403
    assert git("ls-remote", "https://github.com/acme/widgets.git", check=False).returncode != 0

    print("The journey is complete.")


if __name__ == "__main__":
    main()
