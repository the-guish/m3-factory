"""Stands in for the upstreams of cred-proxy: Anthropic, OpenAI, GitHub and the tools server.

One HTTPS server answers by the request's Host header:

- `github.com` serves git over HTTP, from bare repositories. A repository answers to the App
  token of its own alone.
- `api.github.com` serves the two calls that mint an App token, for acme/widgets and for
  acme/gadgets. The App is installed on no other repository, and the calls fail for acme/broken.
- `api.anthropic.com` answers to its API key alone. A request with another key in `x-api-key`,
  or with none, gets Anthropic's own `401`.
- Any other request gets its own method, host, path, headers and body back, as JSON.

Python's standard library alone, so the image `python` runs the file as it is.
"""

import base64
import hashlib
import json
import os
import ssl
import subprocess
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# The repositories of acme that hold the App, each with the App token that reaches it.
APP_TOKENS = {"widgets": "ghs_stand_in_widgets", "gadgets": "ghs_stand_in_gadgets"}
# The key that tests/proxy/run.sh gives cred-authz as the secret `anthropic-api-key`.
ANTHROPIC_API_KEY = "sk-ant-stand-in-key"
GIT_ROOT = "/srv/git"


def git_basic(app_token: str) -> str:
    return "Basic " + base64.b64encode(f"x-access-token:{app_token}".encode()).decode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle_request(self) -> None:
        body = self.read_body()
        host = self.headers.get("host", "").split(":")[0]
        path, _, query = self.path.partition("?")
        if host == "github.com":
            self.git(path, query, body)
        elif host == "api.anthropic.com" and self.headers.get("x-api-key") != ANTHROPIC_API_KEY:
            # As Anthropic answers a key it does not know. So a `200` proves cred-proxy's key.
            error = {"type": "authentication_error", "message": "invalid x-api-key"}
            self.json(401, {"type": "error", "error": error})
        elif host == "api.github.com" and path in [
            f"/repos/acme/{name}/installation" for name in APP_TOKENS
        ]:
            self.json(200 if self.signed_in_as_app() else 401, {"id": 42})
        elif host == "api.github.com" and path == "/repos/acme/broken/installation":
            self.json(500, {"message": "Server Error"})
        elif host == "api.github.com" and path.endswith("/installation"):
            self.json(404, {"message": "Not Found"})
        elif host == "api.github.com" and path == "/app/installations/42/access_tokens":
            expires = datetime.now(UTC) + timedelta(hours=1)
            asked = json.loads(body)
            # A token is asked for one repository, and reaches that repository alone.
            (name,) = asked["repositories"]
            assert asked["permissions"]["contents"] == "write", asked
            self.json(
                201 if self.signed_in_as_app() else 401,
                {"token": APP_TOKENS[name], "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ")},
            )
        else:
            self.json(
                200,
                {
                    "host": host,
                    "method": self.command,
                    "path": self.path,
                    "headers": {name.lower(): value for name, value in self.headers.items()},
                    "body_sha256": hashlib.sha256(body).hexdigest(),
                    "body_length": len(body),
                },
            )

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = handle_request

    def read_body(self) -> bytes:
        if "chunked" in self.headers.get("transfer-encoding", "").lower():
            body = b""
            while size := int(self.rfile.readline().split(b";")[0], 16):
                body += self.rfile.read(size)
                self.rfile.readline()
            while self.rfile.readline().strip():  # the trailers, up to the empty line
                pass
            return body
        return self.rfile.read(int(self.headers.get("content-length") or 0))

    def signed_in_as_app(self) -> bool:
        """The App's JWT has three parts. The unit tests of cred-authz check its signature."""
        scheme, _, jwt = self.headers.get("authorization", "").partition(" ")
        return scheme == "Bearer" and jwt.count(".") == 2

    def json(self, status: int, value: Any) -> None:
        self.answer(status, {"content-type": "application/json"}, json.dumps(value).encode())

    def answer(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def git(self, path: str, query: str, body: bytes) -> None:
        """Runs `git http-backend`, the CGI program of git's own HTTP server."""
        # The path is `/acme/<name>.git/...`. A repository without the App has no token.
        name = path.removeprefix("/acme/").partition("/")[0].removesuffix(".git")
        if self.headers.get("authorization") != git_basic(APP_TOKENS.get(name, "no token")):
            self.answer(401, {"www-authenticate": 'Basic realm="GitHub"'}, b"")
            return
        env = {
            "PATH": os.environ["PATH"],
            "GIT_PROJECT_ROOT": GIT_ROOT,
            "GIT_HTTP_EXPORT_ALL": "1",
            "REMOTE_USER": "x-access-token",
            "REQUEST_METHOD": self.command,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_TYPE": self.headers.get("content-type", ""),
            "CONTENT_LENGTH": str(len(body)),
            "HTTP_CONTENT_ENCODING": self.headers.get("content-encoding", ""),
            "GIT_PROTOCOL": self.headers.get("git-protocol", ""),
        }
        done = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True)
        head, _, answer = done.stdout.partition(b"\r\n\r\n")
        headers = {}
        for line in head.decode().split("\r\n"):
            name, _, value = line.partition(": ")
            headers[name] = value
        status = int(headers.pop("Status", "200").split()[0])
        self.answer(status, headers, answer)

    def log_message(self, format: str, *args: Any) -> None:
        print(self.headers.get("host"), format % args, flush=True)


def git(*arguments: str) -> None:
    subprocess.run(["git", *arguments], check=True)


def make_repository(name: str) -> None:
    """A bare repository under GIT_ROOT, with one commit on main."""
    bare = f"{GIT_ROOT}/{name}.git"
    if os.path.isdir(bare):  # the server starts again in its container, and keeps its repositories
        return
    git("init", "--quiet", "--bare", "--initial-branch=main", bare)
    with tempfile.TemporaryDirectory() as work:
        git("init", "--quiet", "--initial-branch=main", work)
        with open(f"{work}/README.md", "w") as readme:
            readme.write(f"# {name}\n")
        git("-C", work, "add", "README.md")
        git(
            "-C",
            work,
            "-c",
            "user.name=m3",
            "-c",
            "user.email=m3@example.com",
            "commit",
            "--quiet",
            "--message",
            "first commit",
        )
        git("-C", work, "push", "--quiet", bare, "main")


def serve(port: int) -> None:
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/etc/m3/tls/tls.crt", "/etc/m3/tls/tls.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    make_repository("acme/widgets")
    make_repository("acme/gadgets")
    make_repository("acme/other")
    # 443 for Anthropic, OpenAI and GitHub, 8443 for the tools server.
    threading.Thread(target=serve, args=(8443,), daemon=True).start()
    serve(443)
