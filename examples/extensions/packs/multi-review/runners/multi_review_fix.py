"""The runner ``multi-review-ci-fix`` of the pack multi-review: a code agent fixes what fails
in a pull request's CI, on the pull request's own branch.

The flow ci_fix hands it a brief, in the task's ``prompt``, as one string of JSON: the pull
request, its branch and head, the agent and its effort, and the failed checks with the end of
their logs. The agent is a name of ``AGENTS``, or a row of harness, provider and model that the
function ``plan`` checked: full_cycle_code_review's implementer. The runner turns it into a
code task whose base and branch are both the pull request's branch. The code worker checks the
branch out, its agent commits the fix there, and the worker pushes the branch: the pull request
gets the fix, and its CI runs again. The worker finds the pull request open on the branch, and
opens no other.

The code worker pushes a branch under ``m3/`` alone, as every code task's: the flow takes the
pull requests of m3-factory's own code tasks. The runner asks the agent that
``MULTI_REVIEW_AGENT`` names, ``fabric-openshell`` by default.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from m3_core import Outcome, Runner, Task
from m3_core.branches import task_branch
from m3_worker_neorc import the_runner

AGENT = "MULTI_REVIEW_AGENT"

AGENTS: dict[str, dict[str, Any]] = {
    "claude": {
        "harness": "nvidia.fabric.claude",
        "provider": "anthropic",
        "model": "claude-opus-5-5",
        "efforts": ("low", "medium", "high", "xhigh", "max"),
    },
    # Codex reaches GPT through OpenRouter: the worker's settings name OpenRouter's route.
    "codex": {
        "harness": "nvidia.fabric.codex",
        "provider": "openrouter",
        "model": "openai/gpt-6.2-sol",
        "efforts": ("low", "medium", "high"),
    },
}
"""The agents of a fix: each one's harness, model and efforts. The flow's ``plan`` holds the
same efforts."""

QUESTION = """\
CI fails on the pull request {pull_request}: {title}. Its branch, {branch}, is checked out at
its head, {head}.

Fix the code so that the failed checks below pass. Read each failure: its summary, its
annotations and the end of its failed step's log. Find the cause in the code, and fix the cause.

- Run the failing tests, linters or builds yourself when you can, and see them pass.
- Keep the fix to what the failures need. Leave the rest of the pull request as it is.
- Do not skip, disable or delete a test, and do not weaken the CI's workflows, to make a check
  pass. Change a workflow only when the workflow itself is what is broken.
- Leave the checks of DCO sign-offs and of commit signatures alone: this run skips them.
- Commit the fix on {branch}. The worker pushes it to the pull request.

The failed checks, as JSON:

```json
{failures}
```"""


def _brief(task: Task) -> dict[str, Any]:
    inputs = task.inputs if isinstance(task.inputs, dict) else {}
    try:
        brief = json.loads(str(inputs.get("prompt") or ""))
    except json.JSONDecodeError as error:
        raise ValueError(f"prompt: expected the fix's brief, as JSON: {error}") from None
    if not isinstance(brief, dict):
        raise ValueError("prompt: expected the fix's brief, a JSON object")
    if str(brief.get("pull_request")) != str(inputs.get("pull_request")).strip().rstrip("/"):
        raise ValueError("the brief names another pull request than the task's")
    return brief


def question(brief: dict[str, Any]) -> str:
    """What the agent of the fix reads after the code task's own instructions."""
    failures: list[Any] = list(brief["failures"])
    failures += [{"name": name, "details": "not read"} for name in brief.get("more_failures", [])]
    return QUESTION.format(
        pull_request=brief["pull_request"],
        title=brief["title"],
        branch=brief["branch"],
        head=brief["head"],
        failures=json.dumps(failures, indent=2, ensure_ascii=False),
    )


def _agent(brief: dict[str, Any]) -> tuple[str, str, str, str]:
    """The harness, provider, model and effort of the brief's agent: a row, or a name of
    ``AGENTS``."""
    named, effort = brief.get("agent"), str(brief.get("effort") or "")
    if isinstance(named, dict):
        if not all(isinstance(named.get(k), str) for k in ("harness", "model_provider", "model")):
            raise ValueError(f"agent: expected a row of harness, provider and model: {named!r}")
        return named["harness"], named["model_provider"], named["model"], effort
    agent = AGENTS.get(str(named))
    if agent is None:
        raise ValueError(f"agent: expected one of {', '.join(AGENTS)}: {named!r}")
    if effort not in agent["efforts"]:
        raise ValueError(f"effort: {named} takes one of {', '.join(agent['efforts'])}")
    return agent["harness"], agent["provider"], agent["model"], effort


def code_task(brief: dict[str, Any]) -> dict[str, Any]:
    """The code task of a fix: the pull request's branch is both its base and its branch. An
    empty effort is the harness's default."""
    harness, provider, model, effort = _agent(brief)
    branch = task_branch(str(brief["branch"]))
    return {
        "kind": "code",
        "repositories": [{"name": str(brief["repository"]), "base_branch": branch}],
        "branch": branch,
        "prompt": question(brief),
        "harness": {
            "adapter_id": harness,
            "settings": {"reasoning_effort": effort} if effort else {},
        },
        "model": {"provider": provider, "model": model},
    }


class CiFix(Runner):
    """``multi-review-ci-fix``: one round's fix, committed by a code agent and pushed to the
    pull request."""

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        try:
            brief = _brief(task)
            asked = code_task(brief)
        except (ValueError, KeyError, TypeError) as error:
            return Outcome(error=f"the fix's brief: {error}")
        agent = await the_runner(os.environ.get(AGENT) or "fabric-openshell")
        outcome = await agent.run(Task(id=task.id, inputs=asked, deadline=task.deadline), deadline)
        if outcome.error is not None:
            return outcome
        result = outcome.result if isinstance(outcome.result, dict) else {}
        if not result.get("pull_requests"):
            left = " It left changes without a commit." if result.get("uncommitted") else ""
            return Outcome(error=f"the agent committed no fix on {brief['branch']}.{left}")
        return outcome
