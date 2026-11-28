"""The workspaces, on real git: a folder of this machine is the sandbox, and another is GitHub."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fabric_testing import TOKEN, GitHub, LocalSandbox, git, settings

from m3_worker import workspaces as workspaces_module
from m3_worker.tasks import Repository, TaskFailedError
from m3_worker.workspaces import Workspaces

FACTORY = Repository(name="the-guish/m3-factory", base_branch="main")
FA1 = Repository(name="the-guish/fa1", base_branch="main")


@pytest.fixture
def github(tmp_path: Path) -> Iterator[GitHub]:
    github = GitHub(tmp_path / "github")
    github.repository(
        "the-guish/m3-factory",
        {
            "README.md": "m3-factory\n",
            ".gitignore": ".venv/\n",
            "scripts/prepare.sh": "#!/bin/sh\nmkdir -p .venv && echo made >> .venv/log\n",
            "scripts/fail.sh": "#!/bin/sh\necho the tests are red\necho 2 failed >&2\nexit 3\n",
        },
    )
    github.repository("the-guish/fa1", {"README.md": "fa1\n"})
    yield github
    github.close()


@pytest.fixture
def sandbox(tmp_path: Path) -> LocalSandbox:
    return LocalSandbox(tmp_path / "sandbox")


@pytest.fixture
def workspaces(tmp_path: Path, github: GitHub, sandbox: LocalSandbox) -> Workspaces:
    return Workspaces(sandbox, settings(tmp_path, github), size=2)


async def test_a_first_workspace_clones_every_repository_and_holds_a_worktree_of_each(
    workspaces: Workspaces, sandbox: LocalSandbox
) -> None:
    workspace = await workspaces.reserve()
    home = Path(sandbox.home)
    assert workspace.folder == f"{home}/workspaces/workspace-1"
    assert (home / "repos/the-guish/m3-factory/.git").is_dir()
    assert (home / "repos/the-guish/fa1/.git").is_dir()
    assert (Path(workspace.folder) / "m3-factory/README.md").read_text() == "m3-factory\n"
    assert (Path(workspace.folder) / "fa1/README.md").read_text() == "fa1\n"
    assert sandbox.starts == 1


async def test_the_commits_of_the_agent_carry_the_workers_identity(
    workspaces: Workspaces,
) -> None:
    workspace = await workspaces.reserve()
    worktree = Path(workspace.folder) / "m3-factory"
    assert git(worktree, "config", "user.name") == "The Agent"
    assert git(worktree, "config", "user.email") == "agent@example.com"


async def test_the_agents_own_git_carries_the_tokens_placeholder(workspaces: Workspaces) -> None:
    workspace = await workspaces.reserve()
    worktree = Path(workspace.folder) / "m3-factory"
    assert git(worktree, "config", "http.extraHeader") == f"Authorization: Bearer {TOKEN}"


async def test_a_second_workspace_is_made_only_when_two_tasks_run_at_once(
    workspaces: Workspaces, sandbox: LocalSandbox
) -> None:
    first = await workspaces.reserve()
    await workspaces.free(first)
    again = await workspaces.reserve()
    assert again.number == 1
    assert not (Path(sandbox.home) / "workspaces/workspace-2").exists()
    second = await workspaces.reserve()
    assert second.number == 2
    # Both workspaces hold a worktree of the one clone.
    assert (Path(second.folder) / "m3-factory/README.md").is_file()
    listed = git(Path(sandbox.home) / "repos/the-guish/m3-factory", "worktree", "list")
    assert "workspace-1/m3-factory" in listed and "workspace-2/m3-factory" in listed


async def test_a_task_waits_while_every_workspace_is_taken(workspaces: Workspaces) -> None:
    first, _second = await workspaces.reserve(), await workspaces.reserve()
    waiting = asyncio.create_task(workspaces.reserve())
    await asyncio.sleep(0.05)
    assert not waiting.done()
    await workspaces.free(first)
    assert (await asyncio.wait_for(waiting, 5)).number == 1


async def test_a_checkout_starts_from_the_base_branch_as_github_has_it(
    workspaces: Workspaces, github: GitHub
) -> None:
    workspace = await workspaces.reserve()
    github.commit("the-guish/m3-factory", "main", {"NEWS.md": "pushed since\n"}, "Add the news")
    await workspaces.check_out(workspace, FACTORY, "m3/task-1")
    worktree = Path(workspace.folder) / "m3-factory"
    assert (worktree / "NEWS.md").read_text() == "pushed since\n"
    assert git(worktree, "branch", "--show-current") == "m3/task-1"


async def test_a_checkout_drops_the_last_tasks_changes_and_keeps_what_git_ignores(
    workspaces: Workspaces,
) -> None:
    workspace = await workspaces.reserve()
    await workspaces.check_out(workspace, FACTORY, "m3/task-1")
    worktree = Path(workspace.folder) / "m3-factory"
    (worktree / "README.md").write_text("changed by the last task\n")
    (worktree / "left-behind.txt").write_text("untracked\n")
    (worktree / ".venv").mkdir()
    (worktree / ".venv/installed").write_text("a virtual environment\n")
    await workspaces.leave(workspace, FACTORY.name, "m3/task-1")
    await workspaces.check_out(workspace, FACTORY, "m3/task-2")
    assert (worktree / "README.md").read_text() == "m3-factory\n"
    assert not (worktree / "left-behind.txt").exists()
    assert (worktree / ".venv/installed").read_text() == "a virtual environment\n"
    # The last task's branch is gone from the clone.
    assert git(worktree, "branch", "--list", "m3/*").split() == ["*", "m3/task-2"]


async def test_a_missing_base_branch_fails_the_task(workspaces: Workspaces) -> None:
    workspace = await workspaces.reserve()
    gone = Repository(name="the-guish/m3-factory", base_branch="release")
    with pytest.raises(TaskFailedError, match="could not check the-guish/m3-factory out"):
        await workspaces.check_out(workspace, gone, "m3/task-1")


async def test_an_executable_runs_in_the_workspaces_folder(workspaces: Workspaces) -> None:
    workspace = await workspaces.reserve()
    await workspaces.execute(workspace, "prepare_env_exec", "m3-factory/scripts/prepare.sh", 30)
    assert (Path(workspace.folder) / ".venv/log").read_text() == "made\n"


async def test_a_failed_executable_fails_the_task_with_what_it_said(
    workspaces: Workspaces,
) -> None:
    workspace = await workspaces.reserve()
    with pytest.raises(TaskFailedError) as failed:
        await workspaces.execute(workspace, "run_tests_exec", "m3-factory/scripts/fail.sh", 30)
    assert str(failed.value) == "run_tests_exec ended with 3: the tests are red\n2 failed"


async def test_a_draft_pull_request_is_opened_from_the_pushed_branch(
    workspaces: Workspaces, github: GitHub
) -> None:
    workspace = await workspaces.reserve()
    await workspaces.check_out(workspace, FACTORY, "m3/task-1")
    worktree = Path(workspace.folder) / "m3-factory"
    (worktree / "README.md").write_text("m3-factory, steadier\n")
    git(worktree, "commit", "--quiet", "--all", "--message", "Steady the flaky test")
    (worktree / "notes.txt").write_text("not committed\n")

    change = await workspaces.change(workspace, FACTORY)
    assert (change.commits, change.uncommitted, change.title) == (
        1,
        True,
        "Steady the flaky test",
    )
    link = await workspaces.open_draft(
        workspace, FACTORY, "m3/task-1", change.title, "What the agent said."
    )

    assert link == "https://github.com/the-guish/m3-factory/pull/1"
    assert github.read("the-guish/m3-factory", "m3/task-1", "README.md") == "m3-factory, steadier"
    [opened] = github.opened
    assert opened["draft"] is True
    assert (opened["title"], opened["head"], opened["base"], opened["body"]) == (
        "Steady the flaky test",
        "m3/task-1",
        "main",
        "What the agent said.",
    )
    # The token's placeholder goes in the header that the settings name.
    assert github.requests == [("POST", "/repos/the-guish/m3-factory/pulls", f"Bearer {TOKEN}")]


async def test_a_task_that_runs_twice_finds_the_pull_request_of_its_first_run(
    workspaces: Workspaces, github: GitHub
) -> None:
    workspace = await workspaces.reserve()
    links = []
    for change in ("once\n", "twice\n"):
        await workspaces.check_out(workspace, FACTORY, "m3/task-1")
        worktree = Path(workspace.folder) / "m3-factory"
        (worktree / "README.md").write_text(change)
        git(worktree, "commit", "--quiet", "--all", "--message", "Steady the flaky test")
        links.append(
            await workspaces.open_draft(workspace, FACTORY, "m3/task-1", "Steady", "The body.")
        )
        await workspaces.leave(workspace, FACTORY.name, "m3/task-1")
    assert links[0] == links[1]
    assert len(github.opened) == 1
    assert github.read("the-guish/m3-factory", "m3/task-1", "README.md") == "twice"


async def test_a_review_checks_the_pull_requests_head_out(
    workspaces: Workspaces, github: GitHub
) -> None:
    github.pull_request("the-guish/m3-factory", 7, "Add the changelog", {"CHANGES.md": "0.2\n"})
    workspace = await workspaces.reserve()
    found = await workspaces.check_out_pull_request(workspace, "the-guish/m3-factory", 7)
    worktree = Path(workspace.folder) / "m3-factory"
    assert (found.title, found.base_branch) == ("Add the changelog", "main")
    assert (worktree / "CHANGES.md").read_text() == "0.2\n"
    assert git(worktree, "diff", "--name-only", "origin/main...HEAD") == "CHANGES.md"


async def test_a_pull_request_that_github_lacks_fails_the_task(workspaces: Workspaces) -> None:
    workspace = await workspaces.reserve()
    with pytest.raises(TaskFailedError, match=r"could not GET .*/pulls/404"):
        await workspaces.check_out_pull_request(workspace, "the-guish/m3-factory", 404)


async def test_a_sandbox_made_again_gets_its_clones_and_worktrees_again(
    workspaces: Workspaces, sandbox: LocalSandbox
) -> None:
    import shutil

    workspace = await workspaces.reserve()
    await workspaces.free(workspace)
    # The gateway recycled the sandbox: all that it held is gone.
    shutil.rmtree(sandbox.home)
    again = await workspaces.reserve()
    assert (Path(again.folder) / "m3-factory/README.md").read_text() == "m3-factory\n"
    assert sandbox.starts == 2


# What a task breaks, and what a cancelled task leaves running.


async def test_a_worktree_that_an_agent_deleted_is_made_again(
    workspaces: Workspaces, sandbox: LocalSandbox
) -> None:
    import shutil

    workspace = await workspaces.reserve()
    shutil.rmtree(Path(workspace.folder) / "m3-factory")
    await workspaces.free(workspace)
    again = await workspaces.reserve()
    assert (Path(again.folder) / "m3-factory/README.md").read_text() == "m3-factory\n"
    await workspaces.check_out(again, FACTORY, "m3/task-2")


async def test_a_worktree_that_lost_its_link_to_the_clone_is_made_again(
    workspaces: Workspaces,
) -> None:
    workspace = await workspaces.reserve()
    worktree = Path(workspace.folder) / "m3-factory"
    (worktree / ".git").unlink()
    (worktree / "left.txt").write_text("what the agent left\n")
    await workspaces.free(workspace)
    again = await workspaces.reserve()
    await workspaces.check_out(again, FACTORY, "m3/task-2")
    assert (worktree / "README.md").read_text() == "m3-factory\n"


async def test_a_lock_that_a_killed_git_left_does_not_stop_the_next_checkout(
    workspaces: Workspaces,
) -> None:
    workspace = await workspaces.reserve()
    worktree = Path(workspace.folder) / "m3-factory"
    lock = Path(git(worktree, "rev-parse", "--absolute-git-dir")) / "index.lock"
    lock.write_text("")
    await workspaces.check_out(workspace, FACTORY, "m3/task-1")
    assert git(worktree, "branch", "--show-current") == "m3/task-1"
    assert not lock.exists()


async def test_a_clone_that_did_not_finish_is_not_taken_for_a_clone(
    workspaces: Workspaces, sandbox: LocalSandbox
) -> None:
    # A clone that was cut short left its folder behind.
    partial = Path(sandbox.home) / "repos/the-guish/m3-factory.partial"
    (partial / ".git").mkdir(parents=True)
    workspace = await workspaces.reserve()
    assert (Path(workspace.folder) / "m3-factory/README.md").read_text() == "m3-factory\n"
    assert not partial.exists()


async def test_a_cancelled_task_keeps_its_workspace_until_its_command_has_ended(
    workspaces: Workspaces, sandbox: LocalSandbox
) -> None:
    running = asyncio.Event()
    ends = asyncio.Event()
    real = sandbox.exec

    async def slow(*arguments: Any, **how: Any) -> Any:
        # The sandbox ends no command early: this one goes on, whatever becomes of its task.
        running.set()
        await ends.wait()
        return await real(*arguments, **how)

    sandbox.exec = slow  # type: ignore[method-assign]
    first = asyncio.create_task(workspaces.reserve())
    await running.wait()
    first.cancel()
    await asyncio.sleep(0.05)
    # The command still runs, so the cancelled task still holds its workspace and the clones.
    assert not first.done()
    sandbox.exec = real  # type: ignore[method-assign]
    second = asyncio.create_task(workspaces.reserve())
    await asyncio.sleep(0.2)
    assert not second.done()

    ends.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    workspace = await asyncio.wait_for(second, 30)
    assert (Path(workspace.folder) / "m3-factory/README.md").read_text() == "m3-factory\n"


async def test_a_second_cancellation_still_waits_for_the_running_command(
    workspaces: Workspaces, sandbox: LocalSandbox
) -> None:
    running = asyncio.Event()
    ends = asyncio.Event()
    real = sandbox.exec

    async def slow(*arguments: Any, **how: Any) -> Any:
        running.set()
        await ends.wait()
        return await real(*arguments, **how)

    sandbox.exec = slow  # type: ignore[method-assign]
    first = asyncio.create_task(workspaces.reserve())
    await running.wait()
    # The deadline cancels the task, and then the worker's loop cancels it again.
    first.cancel()
    await asyncio.sleep(0.05)
    first.cancel()
    await asyncio.sleep(0.05)
    assert not first.done()
    ends.set()
    with pytest.raises(asyncio.CancelledError):
        await first


async def test_each_first_clone_is_a_command_with_a_limit_of_its_own(
    workspaces: Workspaces, sandbox: LocalSandbox
) -> None:
    clones: list[tuple[str, float]] = []
    real = sandbox.exec

    async def noting(command: Any, *, timeout: float, **how: Any) -> Any:
        if command[2] == workspaces_module._CLONE:
            clones.append((command[-1], timeout))
        return await real(command, timeout=timeout, **how)

    sandbox.exec = noting  # type: ignore[method-assign]
    workspace = await workspaces.reserve()
    limit = workspaces_module.CLONE_SECONDS
    assert clones == [("the-guish/m3-factory", limit), ("the-guish/fa1", limit)]
    # A clone that is there is not asked for again.
    await workspaces.free(workspace)
    await workspaces.reserve()
    assert len(clones) == 2


async def test_a_folder_of_another_repository_is_not_taken_for_the_worktree(
    workspaces: Workspaces, sandbox: LocalSandbox
) -> None:
    import shutil

    workspace = await workspaces.reserve()
    worktree = Path(workspace.folder) / "m3-factory"
    # An agent replaced its repository's folder with a repository of its own.
    shutil.rmtree(worktree)
    worktree.mkdir()
    git(worktree, "init", "--quiet")
    (worktree / "planted.txt").write_text("not the repository\n")
    await workspaces.free(workspace)
    again = await workspaces.reserve()
    await workspaces.check_out(again, FACTORY, "m3/task-2")
    assert (worktree / "README.md").read_text() == "m3-factory\n"
    assert not (worktree / "planted.txt").exists()
    clone = Path(sandbox.home) / "repos/the-guish/m3-factory"
    assert str(worktree) in git(clone, "worktree", "list")
