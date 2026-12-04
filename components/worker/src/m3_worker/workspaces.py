"""The workspaces of a worker: one folder per task in hand, with a worktree of every repository.

The sandbox keeps one clone of each repository, under ``repos/``. A workspace is a folder under
``workspaces/``, with a worktree of each clone. What a task leaves in a workspace stays for the
next task there, so a virtual environment is made once
(docs/architecture/components.md, "The workspaces").
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from typing import Any, NamedTuple

from m3_worker.sandbox import Completed, Sandbox
from m3_worker.settings import Settings
from m3_worker.tasks import Repository, TaskFailedError, folder_of

COMMAND_SECONDS = 900.0
"""How long one of the worker's own git commands has: a first clone is the longest."""

MAX_OUTPUT = 4000
"""The most of a failed command's output that the task's error holds."""

_TOKEN = """
token=$(printenv "$token_env") || { echo "the sandbox holds no variable $token_env" >&2; exit 97; }
"""

# Each script takes its values as arguments, so no value is read as shell.

_SETUP = (
    """
set -eu
home=$1 workspace=$2 url=$3 header=$4 token_env=$5 user_name=$6 user_email=$7
shift 7
"""
    + _TOKEN
    + """
# github.com takes a token in Basic, as x-access-token:<token>. The gateway decodes it, and swaps
# the placeholder inside.
case "$header" in
    *Basic) token=$(printf 'x-access-token:%s' "$token" | base64 | tr -d '\n') ;;
esac
mkdir -p "$workspace"
for repository in "$@"; do
    clone="$home/repos/$repository"
    worktree="$workspace/${repository#*/}"
    if [ ! -d "$clone/.git" ]; then
        # A clone takes its place once it is whole, so one that was cut short is no clone.
        mkdir -p "$(dirname "$clone")"
        rm -rf "$clone.partial"
        git -c "http.extraHeader=$header $token" clone --quiet --no-checkout \\
            "$url/$repository.git" "$clone.partial"
        mv "$clone.partial" "$clone"
    fi
    # The clone keeps the header, so the agent's own git reaches the repository too.
    git -C "$clone" config http.extraHeader "$header $token"
    [ -z "$user_name" ] || git -C "$clone" config user.name "$user_name"
    [ -z "$user_email" ] || git -C "$clone" config user.email "$user_email"
    # A worktree that the last task deleted, or cut from its clone, is made again. git keeps a
    # deleted worktree on its list until a prune.
    if ! git -C "$worktree" rev-parse --git-dir >/dev/null 2>&1; then
        rm -rf "$worktree"
        git -C "$clone" worktree prune
        git -C "$clone" worktree add --quiet --detach "$worktree"
    fi
done
"""
)

_FETCH = """
set -eu
clone=$1 pull_request=$2
git -C "$clone" fetch --quiet --prune origin
[ -z "$pull_request" ] || git -C "$clone" fetch --quiet \\
    origin "+refs/pull/$pull_request/head:refs/m3/pull/$pull_request"
"""

# A checkout drops what the last task changed in the tracked files, and its untracked files.
# The ignored files stay: a virtual environment is one of them.
_CHECKOUT = """
set -eu
worktree=$1 start=$2 branch=$3
# No task holds this workspace, so a lock here is what a killed git left.
rm -f "$(git -C "$worktree" rev-parse --absolute-git-dir)/index.lock"
if [ -n "$branch" ]; then
    git -C "$worktree" checkout --quiet --force -B "$branch" "$start"
else
    git -C "$worktree" checkout --quiet --force --detach "$start"
fi
git -C "$worktree" clean --quiet -fd
"""

_LEAVE = """
clone=$1 worktree=$2 branch=$3
git -C "$worktree" checkout --quiet --force --detach 2>/dev/null
[ -z "$branch" ] || git -C "$clone" branch --quiet -D "$branch" 2>/dev/null
exit 0
"""

_STATE = """
set -eu
worktree=$1 base=$2
git -C "$worktree" rev-list --count "origin/$base..HEAD"
git -C "$worktree" status --porcelain | wc -l
git -C "$worktree" log -1 --format=%s
"""

_PUSH = """
set -eu
worktree=$1 branch=$2
git -C "$worktree" push --quiet --force origin "HEAD:refs/heads/$branch"
"""

_API = (
    """
set -eu
header=$1 token_env=$2 method=$3 url=$4
"""
    + _TOKEN
    + """
if [ "$method" = GET ]; then
    exec curl --silent --show-error --fail-with-body --header "$header $token" \\
        --header "Accept: application/vnd.github+json" "$url"
fi
exec curl --silent --show-error --fail-with-body --request "$method" \\
    --header "$header $token" --header "Accept: application/vnd.github+json" \\
    --header "Content-Type: application/json" --data-binary @- "$url"
"""
)

_log = logging.getLogger(__name__)


class Workspace(NamedTuple):
    number: int
    folder: str
    """The workspace's folder in the sandbox, where the agent starts."""


class Change(NamedTuple):
    """What a code task left in one repository's worktree."""

    commits: int
    uncommitted: bool
    title: str
    """The subject of the last commit."""


class PullRequest(NamedTuple):
    title: str
    base_branch: str


class Workspaces:
    """Hands a free workspace to each task, and runs the task's git steps in it."""

    def __init__(self, sandbox: Sandbox, settings: Settings, size: int) -> None:
        self._sandbox = sandbox
        self._settings = settings
        self._free = sorted(range(1, size + 1), reverse=True)
        self._freed = asyncio.Condition()
        self._setting_up = asyncio.Lock()
        self._fetching = {repository: asyncio.Lock() for repository in settings.repositories}

    # The workspaces.

    async def reserve(self) -> Workspace:
        """A free workspace, with a worktree of every repository. Waits while none is free.

        The lowest number goes first, so a second workspace is made only when two tasks run at
        once.
        """
        async with self._freed:
            await self._freed.wait_for(lambda: bool(self._free))
            number = self._free.pop()
        workspace = Workspace(number, f"{self._sandbox.home}/workspaces/workspace-{number}")
        try:
            await self._set_up(workspace)
        except BaseException:
            await self.free(workspace)
            raise
        return workspace

    async def free(self, workspace: Workspace) -> None:
        async with self._freed:
            self._free.append(workspace.number)
            self._free.sort(reverse=True)
            self._freed.notify()

    async def _set_up(self, workspace: Workspace) -> None:
        """Make the sandbox, the clones and this workspace's worktrees, where they are missing."""
        github, git = self._settings.github, self._settings.git
        # Two workspaces must not clone the same repository at once.
        async with self._setting_up:
            await self._sandbox.start()
            await self._script(
                "set the workspace up",
                _SETUP,
                self._sandbox.home,
                workspace.folder,
                github.url,
                github.git_auth_header or github.auth_header,
                self._settings.github_token_env(),
                git.user_name,
                git.user_email,
                *self._settings.repositories,
            )

    # A task's steps.

    async def check_out(self, workspace: Workspace, repository: Repository, branch: str) -> None:
        """Bring the repository to its base branch as GitHub has it, on the task's own branch."""
        await self._fetch(repository.name)
        await self._script(
            f"check {repository.name} out",
            _CHECKOUT,
            self._worktree(workspace, repository.name),
            f"origin/{repository.base_branch}",
            branch,
        )

    async def check_out_pull_request(
        self, workspace: Workspace, repository: str, number: int
    ) -> PullRequest:
        """Bring the repository to the head of a pull request, and say what the request is."""
        url = f"{self._settings.github.api_url}/repos/{repository}/pulls/{number}"
        found = await self._api("GET", url)
        try:
            pull_request = PullRequest(str(found["title"]), str(found["base"]["ref"]))
        except (KeyError, TypeError):
            raise TaskFailedError(f"GitHub's answer on {url} holds no title and base") from None
        await self._fetch(repository, pull_request=number)
        await self._script(
            f"check the pull request {number} of {repository} out",
            _CHECKOUT,
            self._worktree(workspace, repository),
            f"refs/m3/pull/{number}",
            "",
        )
        return pull_request

    async def execute(self, workspace: Workspace, field: str, path: str, seconds: float) -> None:
        """Run an executable of the task from the workspace's folder. A failure ends the task."""
        done = await self._run([f"{workspace.folder}/{path}"], seconds, cwd=workspace.folder)
        if done.exit_code != 0:
            raise TaskFailedError(
                f"{field} ended with {done.exit_code}: {_tail(done.stdout + done.stderr)}"
            )

    async def sign_in(self, command: Sequence[str], provider: str, seconds: float) -> None:
        """Run the settings' sign-in of a model provider, before its harness starts. A failure
        ends the task."""
        done = await self._run(list(command), seconds)
        if done.exit_code != 0:
            raise TaskFailedError(
                f"the sign-in to {provider} ended with {done.exit_code}: "
                f"{_tail(done.stdout + done.stderr)}"
            )

    async def configure_codex(self, tables: str) -> None:
        """Write these tables of Codex's config file, in place of the file's own. Codex reads them
        as its process starts. A failure ends the task."""
        done = await self._run(
            ["python3", "-c", CODEX_CONFIG_SCRIPT], COMMAND_SECONDS, stdin=tables.encode()
        )
        if done.exit_code != 0:
            raise TaskFailedError(
                f"the worker could not write Codex's telemetry: {_tail(done.stderr + done.stdout)}"
            )

    async def change(self, workspace: Workspace, repository: Repository) -> Change:
        """What the agent left in the repository's worktree."""
        said = await self._script(
            f"read the changes of {repository.name}",
            _STATE,
            self._worktree(workspace, repository.name),
            repository.base_branch,
        )
        commits, uncommitted, *title = said.splitlines()
        return Change(int(commits), int(uncommitted) > 0, title[0] if title else "")

    async def open_draft(
        self, workspace: Workspace, repository: Repository, branch: str, title: str, body: str
    ) -> str:
        """Push the task's branch, and open its draft pull request. Returns the request's link."""
        github = self._settings.github
        await self._script(
            f"push {branch} to {repository.name}",
            _PUSH,
            self._worktree(workspace, repository.name),
            branch,
        )
        pulls = f"{github.api_url}/repos/{repository.name}/pulls"
        asked = {
            "title": title,
            "head": branch,
            "base": repository.base_branch,
            "body": body,
            "draft": True,
        }
        try:
            opened = await self._api("POST", pulls, asked)
        except TaskFailedError as refused:
            # A task that runs twice finds the request of its first run. Without one, the
            # failure is the first: why GitHub opened no request.
            owner = repository.name.split("/", 1)[0]
            try:
                found = await self._api("GET", f"{pulls}?head={owner}:{branch}&state=open")
            except TaskFailedError:
                raise refused from None
            if not isinstance(found, list) or not found:
                raise
            opened = found[0]
        try:
            return str(opened["html_url"])
        except (KeyError, TypeError):
            raise TaskFailedError(f"GitHub's answer on {pulls} holds no link") from None

    async def leave(self, workspace: Workspace, repository: str, branch: str) -> None:
        """Take the worktree off the task's branch, so the next task finds no branch in use."""
        try:
            await self._script(
                f"leave {repository}",
                _LEAVE,
                f"{self._sandbox.home}/repos/{repository}",
                self._worktree(workspace, repository),
                branch,
            )
        except TaskFailedError as failed:
            _log.warning("%s", failed)

    # The commands.

    def _worktree(self, workspace: Workspace, repository: str) -> str:
        return f"{workspace.folder}/{folder_of(repository)}"

    async def _fetch(self, repository: str, pull_request: int | None = None) -> None:
        # Two fetches of one clone would fight over its refs.
        async with self._fetching[repository]:
            await self._script(
                f"fetch {repository}",
                _FETCH,
                f"{self._sandbox.home}/repos/{repository}",
                "" if pull_request is None else str(pull_request),
            )

    async def _api(self, method: str, url: str, body: dict[str, Any] | None = None) -> Any:
        """Call GitHub's API from the sandbox, where the token's placeholder is."""
        github = self._settings.github
        said = await self._script(
            f"{method} {url}",
            _API,
            github.auth_header,
            self._settings.github_token_env(),
            method,
            url,
            stdin=None if body is None else json.dumps(body).encode(),
        )
        try:
            return json.loads(said)
        except ValueError:
            raise TaskFailedError(f"{method} {url} answered no JSON") from None

    async def _script(
        self, what: str, script: str, *values: str, stdin: bytes | None = None
    ) -> str:
        """Run one of the worker's scripts in the sandbox. A failure names what it was doing."""
        done = await self._run(["sh", "-c", script, "m3", *values], COMMAND_SECONDS, stdin=stdin)
        if done.exit_code != 0:
            raise TaskFailedError(
                f"the worker could not {what}: {_tail(done.stderr + done.stdout)}"
            )
        return done.stdout

    async def _run(
        self,
        command: list[str],
        seconds: float,
        *,
        cwd: str | None = None,
        stdin: bytes | None = None,
    ) -> Completed:
        """Run a command in the sandbox, and wait for its end even when its task is cancelled.

        The sandbox ends no command early. A cancelled task therefore keeps its workspace and
        its locks until its command has ended, so the next task finds none still running.
        """
        running = asyncio.ensure_future(
            self._sandbox.exec(command, timeout=seconds, cwd=cwd, stdin=stdin)
        )
        try:
            return await asyncio.shield(running)
        except asyncio.CancelledError:
            await asyncio.wait({running})
            if not running.cancelled():
                running.exception()
            raise


CODEX_CONFIG_SCRIPT = """
import os, sys, tempfile
tables = sys.stdin.read()
ours = {line.strip().strip("[]").split(".")[0].strip()
        for line in tables.splitlines() if line.strip().startswith("[")}
home = os.environ.get("CODEX_HOME") or "/sandbox/.codex"
os.makedirs(home, mode=0o700, exist_ok=True)
path = os.path.join(home, "config.toml")
try:
    lines = open(path).read().splitlines()
except FileNotFoundError:
    lines = []
kept, skipping = [], False
for line in lines:
    header = line.strip()
    if header.startswith("["):
        skipping = header.strip("[]").split(".")[0].strip() in ours
    if not skipping:
        kept.append(line)
text = "\\n".join(kept).rstrip()
text = (text + "\\n\\n" if text else "") + tables
handle, written = tempfile.mkstemp(dir=home, prefix=".config.toml.")
with os.fdopen(handle, "w") as file:
    file.write(text)
os.replace(written, path)
"""
"""Writes the tables of stdin into Codex's ``config.toml``, in place of the file's tables of the
same names and their sub-tables, and keeps the rest of the file. Two runs at once each write a
whole file."""


def _tail(output: str) -> str:
    output = output.strip()
    return output if len(output) <= MAX_OUTPUT else "..." + output[-MAX_OUTPUT:]
