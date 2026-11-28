"""The journey of an agent's task, in a real browser.

A person submits the environment healthcheck on the Submit task screen: a code task for Claude
Code, on a repository of the stand-in GitHub. The worker runs it in an OpenShell sandbox, and the
person sees its result on the task's page. tests/agent/run.sh starts the Compose project with the
stand-ins, and runs this file with the console's address:

    uv run pytest tests/agent/agent_journey.py --base-url http://127.0.0.1:38081

The file's name keeps it out of `uv run pytest`, which has no console and no browser.
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, expect

# A code task as the worker reads it (docs/architecture/components.md, "The tasks"). The
# repository is one of the stand-in GitHub, and the harness is the sandbox's stand-in.
HEALTHCHECK = {
    "kind": "code",
    "repositories": [{"name": "acme/widgets", "base_branch": "main"}],
    "prompt": "environment healthcheck",
    "harness": {"adapter_id": "nvidia.fabric.claude"},
    "model": {"provider": "anthropic", "model": "claude-stand-in"},
}

TASK_PAGE = re.compile(r"#/tasks/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")

# The first task of a worker makes its sandbox, and clones the repository there.
RESULT_TIMEOUT = 180_000


def test_a_person_submits_the_environment_healthcheck_and_sees_its_result(page: Page) -> None:
    page.goto("/")
    page.get_by_role("link", name="Submit task").click()
    page.locator("#task-json").fill(json.dumps(HEALTHCHECK, indent=2))
    page.get_by_role("button", name="Submit task").click()
    expect(page).to_have_url(TASK_PAGE)

    # The page reads the task again by itself, until the worker's result is there.
    result = page.get_by_test_id("task-result")
    expect(result).not_to_have_attribute("data-outcome", "pending", timeout=RESULT_TIMEOUT)
    # An error shows as the task's own, with what the worker said.
    assert result.get_attribute("data-outcome") == "result", result.inner_text()
    expect(page.get_by_test_id("task-state")).to_have_attribute("data-state", "finished")

    found = json.loads(result.inner_text())
    answer = found["response"]
    # The harness reached Anthropic through cred-proxy, with the key that cred-proxy set.
    assert answer["Anthropic API"] == "ok", answer
    assert answer["summary"], answer
    # The agent committed nothing, so the worker opened no draft.
    assert (found["pull_requests"], found["uncommitted"], found["failed"]) == ([], [], []), found
