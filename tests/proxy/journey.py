"""The journey of a task's credentials, as the worker and the agent make it.

The worker asks cred-authz for a task token. The agent then reaches Anthropic, OpenAI, GitHub
and the tools server through cred-proxy, with the task token alone. tests/proxy/run.sh starts
the servers, and upstream.py stands in for the upstreams.

Python's standard library alone, so the image `python` runs the file as it is.
"""

import base64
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
OPENAI_API_KEY = "sk-openai-stand-in-key"
# The stand-in mints an App token per repository, and a repository answers to its own alone.
APP_TOKENS = {"acme/widgets": "ghs_stand_in_widgets", "acme/gadgets": "ghs_stand_in_gadgets"}
# The headers where a client may write the task token.
SLOTS = ("x-task-token", "authorization", "x-api-key")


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
    """A request to cred-proxy. A token goes in `x-task-token`, unless `headers` holds it."""
    headers = dict(headers or {})
    if token:
        headers["x-task-token"] = token
    return call("cred-proxy", method, path, headers, body)


def echoed(
    method: str,
    path: str,
    token: str | None = None,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> dict[str, Any]:
    """A request that reaches the stand-in, which answers with what it got."""
    status, answer = proxy(method, path, token, headers, body)
    assert status == 200, (path, status, answer)
    got: dict[str, Any] = json.loads(answer)
    return got


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def slots(token: str) -> dict[str, dict[str, str]]:
    """The header of each client that carries the task token in a slot of its own."""
    return {
        "x-task-token": {"x-task-token": token},
        "Bearer, as Codex and OpenCode send it": {"authorization": f"Bearer {token}"},
        "token, as gh sends it": {"authorization": f"token {token}"},
        "Basic, as git sends it": {"authorization": basic("git", token)},
        "x-api-key, as Claude Code sends it": {"x-api-key": token},
    }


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
        "repositories": ["acme/widgets", "acme/gadgets"],
        "deadline": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
    }
    assert authz("POST", "/tokens", token=None, body=request)[0] == 401
    assert authz("POST", "/tokens", token="another", body=request)[0] == 401

    step("the worker mints a task token for two repositories")
    status, minted = authz("POST", "/tokens", body=request)
    assert status == 201, (status, minted)
    assert minted["repositories"] == ["acme/widgets", "acme/gadgets"], minted
    token = minted["token"]

    step("a request without a valid task token gets 403, in any slot")
    for path in (
        "/anthropic/v1/messages",
        "/openai/v1/responses",
        "/git/github.com/acme/widgets.git/info/refs",
        "/github-api/repos/acme/widgets",
        "/tools/mcp",
    ):
        assert proxy("GET", path)[0] == 403, path
        for slot, headers in slots("another").items():
            assert proxy("GET", path, headers=headers)[0] == 403, (path, slot)
        # A Basic value that holds no password, and a header that is no slot.
        assert proxy("GET", path, headers={"authorization": basic(token, "")})[0] == 403, path
        assert proxy("GET", path, headers={"cookie": f"x-task-token={token}"})[0] == 403, path
        assert proxy("GET", path, headers={"proxy-authorization": f"Bearer {token}"})[0] == 403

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
            "proxy-authorization": "Bearer placeholder",
            "cookie": "session=placeholder",
        },
        body,
    )
    assert got["host"] == "api.anthropic.com", got
    assert (got["method"], got["path"]) == ("POST", "/v1/messages?beta=true"), got
    assert got["headers"]["x-api-key"] == ANTHROPIC_API_KEY, got
    assert got["body_sha256"] == hashlib.sha256(body).hexdigest(), got
    for name in ("authorization", "proxy-authorization", "cookie", "x-task-token", "x-m3-task"):
        assert name not in got["headers"], (name, got)
    assert not [name for name in got["headers"] if name.startswith("x-envoy")], got
    assert token not in json.dumps(got), got
    assert "placeholder" not in json.dumps(got), got

    step("the OpenAI route adds the API key as Bearer, and drops the agent's own headers")
    body = json.dumps({"model": "gpt", "input": "hello"}).encode()
    got = echoed(
        "POST",
        "/openai/v1/responses",
        token,
        {
            "content-type": "application/json",
            "authorization": "Bearer placeholder",
            "x-api-key": "placeholder",
            "cookie": "session=placeholder",
        },
        body,
    )
    assert got["host"] == "api.openai.com", got
    assert (got["method"], got["path"]) == ("POST", "/v1/responses"), got
    assert got["headers"]["authorization"] == f"Bearer {OPENAI_API_KEY}", got
    assert got["body_sha256"] == hashlib.sha256(body).hexdigest(), got
    for name in ("x-api-key", "cookie", "x-task-token", "x-m3-task"):
        assert name not in got["headers"], (name, got)
    assert not [name for name in got["headers"] if name.startswith("x-envoy")], got
    assert token not in json.dumps(got) and "placeholder" not in json.dumps(got), got

    step("each client's own slot carries the task token, and no upstream gets the token")
    for slot, headers in slots(token).items():
        # An upstream gets the route's credential in one header, and neither of the two others.
        for path, host, name, credential in (
            ("/anthropic/v1/models", "api.anthropic.com", "x-api-key", ANTHROPIC_API_KEY),
            ("/openai/v1/models", "api.openai.com", "authorization", f"Bearer {OPENAI_API_KEY}"),
            (
                "/github-api/repos/acme/gadgets/pulls",
                "api.github.com",
                "authorization",
                f"Bearer {APP_TOKENS['acme/gadgets']}",
            ),
        ):
            got = echoed("GET", path, headers=headers)
            assert got["host"] == host, (slot, got)
            assert got["headers"][name] == credential, (slot, path, got)
            kept = [header for header in SLOTS if header in got["headers"]]
            assert kept == [name], (slot, path, got)
            assert token not in json.dumps(got), (slot, path, got)
        # git's stand-in answers to the App token alone, so a 200 holds the swap.
        refs = "/git/github.com/acme/widgets.git/info/refs?service=git-upload-pack"
        status, answer = proxy("GET", refs, headers=headers)
        assert status == 200 and b"git-upload-pack" in answer, (slot, status, answer)

    step("x-task-token goes before the other slots")
    status, second = authz("POST", "/tokens", body=request | {"repositories": ["acme/other"]})
    assert status == 201, (status, second)
    # The first token names acme/gadgets, and the second one does not.
    path = "/github-api/repos/acme/gadgets/pulls"
    mixed = {"authorization": f"Bearer {second['token']}", "x-api-key": second["token"]}
    assert proxy("GET", path, token, mixed)[0] == 200
    assert proxy("GET", path, headers=mixed)[0] == 403
    assert proxy("GET", path, second["token"], {"authorization": f"Bearer {token}"})[0] == 403
    assert authz("DELETE", f"/tokens/{second['id']}")[0] == 204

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

    step("git clones the token's second repository, with an App token of its own")
    git("clone", "--quiet", "https://github.com/acme/gadgets.git", "/tmp/gadgets")
    assert Path("/tmp/gadgets/README.md").read_text() == "# acme/gadgets\n"

    step("git sends the task token as its own password, with no header of ours")
    # A stock git: no extra header, and a credential helper. cred-proxy answers no 401 that asks
    # for a credential, so `http.proactiveAuth` makes git send its Basic at the first request.
    helper = f"!f() {{ echo username=git; echo password={token}; }}; f"
    listed = git(
        "-c",
        "http.extraHeader=",
        "-c",
        "http.proactiveAuth=basic",
        "-c",
        f"credential.helper={helper}",
        "ls-remote",
        "https://github.com/acme/widgets.git",
        "refs/heads/m3/task-1",
    ).stdout
    assert listed.split() == [pushed, "refs/heads/m3/task-1"], listed
    # Without a credential, the same git is refused.
    bare = git(
        "-c", "http.extraHeader=", "ls-remote", "https://github.com/acme/widgets.git", check=False
    )
    assert bare.returncode != 0 and "403" in bare.stderr, bare.stderr

    step("git gets 403 on another repository")
    refused = git("clone", "https://github.com/acme/other.git", "/tmp/other", check=False)
    assert refused.returncode != 0 and "403" in refused.stderr, refused.stderr

    step("the GitHub API route adds the App token of each repository of the token")
    for repository, app_token in APP_TOKENS.items():
        got = echoed("GET", f"/github-api/repos/{repository}/pulls?state=open", token)
        assert got["host"] == "api.github.com", got
        assert got["path"] == f"/repos/{repository}/pulls?state=open", got
        assert got["headers"]["authorization"] == f"Bearer {app_token}", got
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
        "/openai/../github-api/repos/acme/other/pulls",
    ):
        status, answer = proxy("GET", path, token)
        assert status in (400, 403), (path, status, answer)
        for app_token in APP_TOKENS.values():
            assert app_token.encode() not in answer, path
    # Envoy has no route for another path, and answers it without asking cred-authz.
    assert proxy("GET", "/elsewhere", token)[0] == 404

    step("the tools route gets the task token in x-task-token, from any slot")
    for slot, headers in slots(token).items():
        got = echoed("POST", "/tools/mcp", headers=headers, body=b"{}")
        assert (got["method"], got["path"]) == ("POST", "/mcp"), (slot, got)
        assert got["headers"]["x-task-token"] == token, (slot, got)
        assert "authorization" not in got["headers"], (slot, got)
        assert "x-api-key" not in got["headers"], (slot, got)

    step("a repository without the App gets 403, and a failing GitHub 503")
    for repository, expected in (("acme/other", 403), ("acme/broken", 503)):
        # The token names a repository that holds the App too.
        named = request | {"repositories": [repository, "acme/widgets"]}
        status, other = authz("POST", "/tokens", body=named)
        assert status == 201, (status, other)
        status, answer = proxy("GET", f"/github-api/repos/{repository}/pulls", other["token"])
        assert status == expected, (repository, status, answer)
        # The token's other repository and its other routes still work.
        assert proxy("GET", "/github-api/repos/acme/widgets/pulls", other["token"])[0] == 200
        assert proxy("GET", "/anthropic/v1/models", other["token"])[0] == 200

    step("the worker moves the task token's deadline")
    deadline = datetime.now(UTC) + timedelta(hours=1)
    status, moved = authz("PUT", f"/tokens/{minted['id']}", body={"deadline": deadline.isoformat()})
    assert status == 200, (status, moved)
    assert moved["id"] == minted["id"], moved
    assert datetime.fromisoformat(moved["expires"]) == deadline, moved
    # A token lives six hours at most from the worker's last word.
    far = {"deadline": (datetime.now(UTC) + timedelta(days=2)).isoformat()}
    status, moved = authz("PUT", f"/tokens/{minted['id']}", body=far)
    assert status == 200, (status, moved)
    assert datetime.fromisoformat(moved["expires"]) < datetime.now(UTC) + timedelta(hours=7), moved
    assert authz("PUT", "/tokens/another-id", body=far)[0] == 404
    assert authz("PUT", f"/tokens/{minted['id']}", token="another", body=far)[0] == 401
    assert proxy("GET", "/anthropic/v1/models", token)[0] == 200

    step("the worker revokes the task token")
    assert authz("DELETE", f"/tokens/{minted['id']}")[0] == 204
    assert proxy("GET", "/anthropic/v1/messages", token)[0] == 403
    for slot, headers in slots(token).items():
        assert proxy("GET", "/openai/v1/models", headers=headers)[0] == 403, slot
    assert git("ls-remote", "https://github.com/acme/widgets.git", check=False).returncode != 0
    assert authz("PUT", f"/tokens/{minted['id']}", body=far)[0] == 404

    print("The journey is complete.")


if __name__ == "__main__":
    main()
