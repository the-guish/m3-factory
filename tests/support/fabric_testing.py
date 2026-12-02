"""What the tests of the ``fabric-openshell`` runner share.

A stand-in for the worker's sandbox, which is a folder of this machine, and a stand-in for
GitHub, which is a folder of bare repositories and the API of their pull requests. The worker's
git commands and a task's executables run for real on both.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import threading
from collections.abc import Awaitable, Callable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from nemo_fabric import FabricConfig, RunResult, SessionRef
from nemo_fabric_adapter_catalog import get_adapter_descriptor

from m3_worker.sandbox import Again, Completed, Ran, Sandbox
from m3_worker.settings import Settings

CLAUDE = "nvidia.fabric.claude"
CODEX = "nvidia.fabric.codex"
OPENCODE = "nvidia.fabric.opencode"

POLICY = "version: 1\nnetwork_policies: {}\n"

TOKEN = "the-token-s-placeholder"
"""What the sandbox holds in the token's variable."""

_GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}
"""git as a fresh machine has it: this machine's own settings stay out of the tests."""

Agent = Callable[[FabricConfig, str], Awaitable[RunResult]]

DONE = '{"summary": "Done."}'
"""An answer that every task takes: a JSON object, with the summary of a code task."""


def result(**fields: Any) -> RunResult:
    """Fabric's result of one invocation."""
    return RunResult.from_mapping(
        {
            "agent_name": "m3-task",
            "harness": "claude",
            "adapter_kind": "python",
            "adapter_id": CLAUDE,
            "runtime_id": "runtime-1",
            "invocation_id": "invocation-1",
            "request_id": "request-1",
            **fields,
        }
    )


def resumable(adapter_id: str) -> dict[str, Any]:
    """The catalog's descriptor of the adapter, as an adapter that resumes sessions has it: it
    declares ``session_resume``, and takes ``runtime.keep_state``."""
    descriptor = without_sessions(adapter_id)
    descriptor["capabilities"]["session_resume"] = True
    descriptor["config"]["accepts"].append("runtime.keep_state")
    return descriptor


def without_sessions(adapter_id: str) -> dict[str, Any]:
    """The catalog's descriptor of the adapter, as an adapter that resumes no session has it."""
    descriptor = get_adapter_descriptor(adapter_id)
    descriptor["capabilities"] = {
        name: value
        for name, value in descriptor.get("capabilities", {}).items()
        if name != "session_resume"
    }
    accepts = descriptor["config"]["accepts"]
    descriptor["config"]["accepts"] = [field for field in accepts if field != "runtime.keep_state"]
    return descriptor


def use_catalog(monkeypatch: pytest.MonkeyPatch, resuming: Sequence[str] = ()) -> None:
    """The worker's catalog of descriptors: the adapters of ``resuming`` resume sessions, and
    the others resume none, whatever the installed catalog says."""
    from m3_worker import fabric

    monkeypatch.setattr(
        fabric,
        "get_adapter_descriptor",
        lambda adapter_id: (
            resumable(adapter_id) if adapter_id in resuming else without_sessions(adapter_id)
        ),
    )


def session_ref(session_id: str = "session-1", adapter_id: str = CLAUDE) -> dict[str, str]:
    """A ``SessionRef`` of Fabric's, as a task's input and its result hold it."""
    return {
        "schema_version": "fabric.session_ref/v1alpha1",
        "adapter_id": adapter_id,
        "session_id": session_id,
    }


def keeps_state(config: FabricConfig) -> bool:
    return config.runtime.extra_fields.get("keep_state") is True


def git(folder: Path, *arguments: str) -> str:
    """Run git in a folder, as a person at a fresh machine would."""
    env = {
        **os.environ,
        **_GIT,
        "GIT_AUTHOR_NAME": "A Developer",
        "GIT_AUTHOR_EMAIL": "developer@example.com",
        "GIT_COMMITTER_NAME": "A Developer",
        "GIT_COMMITTER_EMAIL": "developer@example.com",
    }
    done = subprocess.run(
        ["git", "-C", str(folder), *arguments], env=env, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


class GitHub:
    """Stands in for GitHub: bare repositories in a folder, and their pull requests' API."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self.url = f"file://{folder}/remotes"
        self.requests: list[tuple[str, str, str | None]] = []
        """Each API request: its method, its path and its ``Authorization`` header."""
        self.opened: list[dict[str, Any]] = []
        """The pull requests that the API opened, with their repository."""
        self.existing: dict[tuple[str, int], dict[str, Any]] = {}
        """The pull requests that were there before, by repository and number."""
        self.down: set[str] = set()
        """The repositories whose pull requests the API answers 500 for."""
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.api_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def repository(self, name: str, files: dict[str, str]) -> Path:
        """Make a repository with one commit on ``main``, and return its bare folder."""
        bare = self._folder / "remotes" / f"{name}.git"
        bare.mkdir(parents=True)
        git(bare, "init", "--quiet", "--bare", "--initial-branch=main")
        self.commit(name, "main", files, "Start the repository")
        return bare

    def commit(self, name: str, branch: str, files: dict[str, str], message: str) -> str:
        """Commit files on a branch of the repository, as a person who pushed them."""
        bare = self._folder / "remotes" / f"{name}.git"
        work = self._folder / "work" / name
        if not work.exists():
            work.mkdir(parents=True)
            git(work, "init", "--quiet", "--initial-branch=main")
            git(work, "remote", "add", "origin", str(bare))
        heads = git(bare, "for-each-ref", "--format=%(refname:short)", "refs/heads")
        if branch in heads.split():
            git(work, "fetch", "--quiet", "origin")
            git(work, "checkout", "--quiet", "-B", branch, f"origin/{branch}")
        elif heads:
            git(work, "checkout", "--quiet", "-b", branch)
        for path, text in files.items():
            file = work / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
            if path.endswith(".sh"):
                file.chmod(0o755)
        git(work, "add", "--all")
        git(work, "commit", "--quiet", "--message", message)
        git(work, "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
        return git(work, "rev-parse", "HEAD")

    def pull_request(
        self, name: str, number: int, title: str, files: dict[str, str], base: str = "main"
    ) -> None:
        """Open a pull request from a branch with one commit, as a person would."""
        bare = self._folder / "remotes" / f"{name}.git"
        head = self.commit(name, f"change-{number}", files, title)
        git(bare, "update-ref", f"refs/pull/{number}/head", head)
        self.existing[name, number] = {"title": title, "base": {"ref": base}, "number": number}

    def read(self, name: str, branch: str, path: str) -> str:
        """A file of the repository, as a branch holds it."""
        return git(self._folder / "remotes" / f"{name}.git", "show", f"{branch}:{path}")

    def branches(self, name: str) -> list[str]:
        bare = self._folder / "remotes" / f"{name}.git"
        return git(bare, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        github = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self._answer("GET", None)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                self._answer("POST", json.loads(self.rfile.read(length)))

            def _answer(self, method: str, body: dict[str, Any] | None) -> None:
                url = urlsplit(self.path)
                github.requests.append((method, self.path, self.headers.get("Authorization")))
                status, said = github._respond(method, url.path, parse_qs(url.query), body)
                payload = json.dumps(said).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        return Handler

    def _respond(
        self, method: str, path: str, query: dict[str, list[str]], body: dict[str, Any] | None
    ) -> tuple[int, Any]:
        parts = path.strip("/").split("/")
        if len(parts) < 4 or parts[0] != "repos" or parts[3] != "pulls":
            return 404, {"message": "Not Found"}
        name = f"{parts[1]}/{parts[2]}"
        if name in self.down:
            return 500, {"message": "Server Error"}
        if method == "GET" and len(parts) == 5:
            found = self.existing.get((name, int(parts[4])))
            return (200, found) if found else (404, {"message": "Not Found"})
        if method == "GET":
            head = query.get("head", [""])[0].split(":", 1)[-1]
            return 200, [
                opened
                for opened in self.opened
                if opened["repository"] == name and opened["head"] == head
            ]
        assert body is not None
        if any(o["repository"] == name and o["head"] == body["head"] for o in self.opened):
            return 422, {"message": "A pull request already exists"}
        number = len(self.opened) + 1
        opened = {
            **body,
            "repository": name,
            "number": number,
            "html_url": f"https://github.com/{name}/pull/{number}",
        }
        self.opened.append(opened)
        return 201, opened


class LocalSandbox(Sandbox):
    """Stands in for the worker's sandbox: a folder of this machine, where commands really run.

    ``agent`` is what the harness does in a run. It gets Fabric's config and the agent's input.
    A run whose config keeps its state confirms a session, as Fabric does: the one it resumes,
    or a new one.
    """

    def __init__(self, home: Path) -> None:
        self.home = str(home)
        self.starts = 0
        self.closed = False
        self.configs: list[FabricConfig] = []
        self.inputs: list[str] = []
        self.resumed: list[SessionRef | None] = []
        """The session that each run resumed, or ``None``."""
        self.agent: Agent = self._answers

    async def _answers(self, config: FabricConfig, text: str) -> RunResult:
        return result(status="succeeded", output={"response": DONE})

    async def start(self) -> None:
        self.starts += 1
        Path(self.home).mkdir(parents=True, exist_ok=True)

    async def exec(
        self,
        command: Sequence[str],
        *,
        timeout: float,
        cwd: str | None = None,
        stdin: bytes | None = None,
    ) -> Completed:
        env = {
            **_GIT,
            "PATH": os.environ["PATH"],
            "HOME": self.home,
            "TASK_TOKEN": TOKEN,
        }
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                env=env,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                # A group of its own, so the command ends with all that it started.
                start_new_session=True,
            )
        except OSError as error:
            # A shell says this of a command that it cannot start.
            return Completed(127, "", f"{command[0]}: {error.strerror}")
        try:
            out, err = await asyncio.wait_for(process.communicate(stdin), timeout)
        except TimeoutError:
            os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
            return Completed(124, "", "the command passed its time")
        except BaseException:
            os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
            raise
        assert process.returncode is not None
        return Completed(process.returncode, out.decode(), err.decode())

    async def run_agent(
        self,
        config: FabricConfig,
        text: str,
        again: Again | None = None,
        *,
        session: SessionRef | None = None,
    ) -> Ran:
        self.configs.append(config)
        self.resumed.append(session)
        self.inputs.append(text)
        ended = await self.agent(config, text)
        more = None if again is None else again(ended)
        if more is not None:
            # The same harness answers once more, as a sandbox has it.
            self.inputs.append(more)
            ended = await self.agent(config, more)
        if not keeps_state(config):
            return Ran(ended)
        assert config.harness is not None
        confirmed = session or SessionRef.from_mapping(
            session_ref(f"session-{len(self.configs)}", config.harness.adapter_id)
        )
        return Ran(ended, confirmed)

    async def close(self) -> None:
        self.closed = True


def settings_text(github: GitHub | None = None, repositories: Sequence[str] = ()) -> str:
    """The text of a settings file with the three harnesses."""
    named = list(repositories) or ["the-guish/m3-factory", "the-guish/fa1"]
    url = "https://cred-proxy:8443/git/github.com" if github is None else github.url
    api_url = "https://cred-proxy:8443/github-api" if github is None else github.api_url
    return f"""
policy_file = "sandbox-policy.yaml"
repositories = {json.dumps(named)}

[connection]
gateway = "https://openshell-gateway:8080"
workspace = "default"

[sandbox]
image = "sha256:{"a" * 64}"
providers = ["m3-cred-proxy"]
task_discovery_paths = ["/opt/opencode/node_modules/nemo-fabric-adapters-opencode"]

[credentials]
url = "https://cred-authz:8443"
token_file = "worker-token"

[github]
url = "{url}"
api_url = "{api_url}"

[git]
user_name = "The Agent"
user_email = "agent@example.com"

[harnesses."{CLAUDE}"]
settings = {{ permission_mode = "bypassPermissions" }}

[harnesses."{CLAUDE}".models.anthropic]
api_key_env = "TASK_TOKEN_KEY"
base_url = "https://cred-proxy:8443/anthropic"

[harnesses."{CODEX}"]
settings = {{ sandbox = "danger-full-access", reasoning_effort = "medium" }}

[harnesses."{CODEX}".models.openai]
api_key_env = "TASK_TOKEN"
base_url = "https://cred-proxy:8443/openai/v1"

[harnesses."{OPENCODE}".models.openai]
api_key_env = "TASK_TOKEN"
base_url = "https://cred-proxy:8443/openai/v1"
"""


def settings_file(
    folder: Path, github: GitHub | None = None, repositories: Sequence[str] = ()
) -> Path:
    """A settings file with the three harnesses, and the sandbox's policy next to it."""
    (folder / "sandbox-policy.yaml").write_text(POLICY)
    (folder / "worker-token").write_text("the-worker-token\n")
    file = folder / "fabric-openshell.toml"
    file.write_text(settings_text(github, repositories))
    return file


def settings(
    folder: Path, github: GitHub | None = None, repositories: Sequence[str] = ()
) -> Settings:
    return Settings.from_file(settings_file(folder, github, repositories))


def code(adapter_id: str = CLAUDE, provider: str = "anthropic", **chosen: str) -> dict[str, Any]:
    """The inputs of a code task on this harness. ``chosen`` holds the task's harness settings."""
    return {
        "kind": "code",
        "repositories": [{"name": "the-guish/m3-factory", "base_branch": "main"}],
        "prompt": "Make the flaky test steady.",
        "harness": {"adapter_id": adapter_id, "settings": chosen},
        "model": {"provider": provider, "model": "a-model"},
    }


def review(adapter_id: str = CLAUDE, provider: str = "anthropic") -> dict[str, Any]:
    """The inputs of a review task on this harness."""
    return {
        "kind": "review",
        "pull_request": "https://github.com/the-guish/m3-factory/pull/7",
        "harness": {"adapter_id": adapter_id},
        "model": {"provider": provider, "model": "a-model"},
    }
