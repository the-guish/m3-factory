"""The runners of the pack multi-review that fix a pull request: a code agent commits on the
pull request's own branch.

- ``multi-review-ci-fix``: what fails in the pull request's CI. The flow ci_fix hands it the
  failed checks, with the end of their logs.
- ``multi-review-fix``: the findings of a review. The flow full_cycle_code_review hands it the
  findings that every reviewer found, or those that a person marked Fix, each with the person's
  note.

A flow hands its runner a brief, in the task's ``prompt``, as one string of JSON: the pull
request, its branch and head, the agent and its effort, and what to fix. The runner turns it
into a code task whose base and branch are both the pull request's branch. The code worker
checks the branch out, its agent commits the fix there, and the worker pushes the branch: the
pull request gets the fix, and its CI runs again. The worker finds the pull request open on the
branch, and opens no other.

The code worker pushes a branch under ``m3/`` alone, as every code task's: the flows take the
pull requests of m3-factory's own code tasks. The runners ask the agent that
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
    "codex": {
        "harness": "nvidia.fabric.codex",
        "provider": "openai",
        "model": "gpt-5",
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


REVIEW_QUESTION = """\
Every reviewer of a review found the problems below in the pull request {pull_request}: {title}.
Its branch, {branch}, is checked out at its head, {head}.

Fix each finding. Read what each reviewer says of it: the place, what is wrong, and the fix that
the reviewer proposes. Find the cause in the code, and fix the cause.

- Keep the fix to what the findings need. Leave the rest of the pull request as it is.
- Run the tests that cover what you change, when you can, and see them pass.
- Do not skip, disable or delete a test to make a finding go away.
- A finding that is wrong gets no change: say why in your summary.
- Commit the fix on {branch}. The worker pushes it to the pull request.

The findings, as JSON:

```json
{findings}
```"""

REWORK_QUESTION = """\
A person read the reviews of the pull request {pull_request}: {title}. Its branch, {branch}, is
checked out at its head, {head}. The pull request implements this task:

{task}

The person asks for a fix of each finding below. Each one holds the person's note: follow it
where it says how.

- Keep the fix to what the findings and their notes need. Leave the rest of the pull request as
  it is.
- Run the tests that cover what you change, when you can, and see them pass.
- Do not skip, disable or delete a test to make a finding go away.
- Commit the fix on {branch}. The worker pushes it to the pull request.

The findings, as JSON:

```json
{findings}
```"""

QUESTIONS = {"review": REVIEW_QUESTION, "rework": REWORK_QUESTION}
"""The question of ``multi-review-fix``, by its brief's ``kind``."""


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


def fix_question(brief: dict[str, Any]) -> str:
    """What the agent of ``multi-review-fix`` reads after the code task's own instructions."""
    asked = QUESTIONS.get(str(brief.get("kind")))
    if asked is None:
        raise ValueError(f"kind: expected one of {', '.join(QUESTIONS)}: {brief.get('kind')!r}")
    findings = brief.get("findings")
    if not isinstance(findings, list) or not findings:
        raise ValueError("findings: expected one finding at least")
    return asked.format(
        pull_request=brief["pull_request"],
        title=brief["title"],
        branch=brief["branch"],
        head=brief["head"],
        task=str(brief.get("task") or ""),
        findings=json.dumps(findings, indent=2, ensure_ascii=False),
    )


def code_task(brief: dict[str, Any], prompt: str | None = None) -> dict[str, Any]:
    """The code task of a fix: the pull request's branch is both its base and its branch.
    ``prompt`` is what its agent reads: the question of CI's failures without one."""
    agent = AGENTS.get(str(brief.get("agent")))
    if agent is None:
        raise ValueError(f"agent: expected one of {', '.join(AGENTS)}: {brief.get('agent')!r}")
    effort = str(brief.get("effort"))
    if effort not in agent["efforts"]:
        raise ValueError(f"effort: {brief['agent']} takes one of {', '.join(agent['efforts'])}")
    branch = task_branch(str(brief["branch"]))
    return {
        "kind": "code",
        "repositories": [{"name": str(brief["repository"]), "base_branch": branch}],
        "branch": branch,
        "prompt": question(brief) if prompt is None else prompt,
        "harness": {"adapter_id": agent["harness"], "settings": {"reasoning_effort": effort}},
        "model": {"provider": agent["provider"], "model": agent["model"]},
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


class ReviewFix(Runner):
    """``multi-review-fix``: the fix of a review's findings, or of a person's rework, committed
    by a code agent and pushed to the pull request.

    An agent that commits nothing ends without an error, unlike a fix of CI: the flow reads
    that the pull request did not move, and hands the findings to a person."""

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        try:
            brief = _brief(task)
            asked = code_task(brief, fix_question(brief))
        except (ValueError, KeyError, TypeError) as error:
            return Outcome(error=f"the fix's brief: {error}")
        agent = await the_runner(os.environ.get(AGENT) or "fabric-openshell")
        return await agent.run(Task(id=task.id, inputs=asked, deadline=task.deadline), deadline)
