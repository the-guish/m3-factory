"""The runner of the pack multi-review's flow code_with_ci: the check of a draft's CI.

- ``code-ci-check``: an agent waits for the CI of a pull request's head to end, and answers how
  it ended: ``passed``, ``failed`` with each failing check's output, ``no_checks`` when the head
  has none, or ``timeout`` when they do not end in time.

The agent is the code worker's: CODE_CI_AGENT names it, fabric-openshell by default, or
stand-in-agent. Its harness, model and effort are the task's own, which the flow passes on from
the code task's.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import the_runner

AGENT = "CODE_CI_AGENT"
"""The variable that names the agent the runner asks: a runner the code worker offers."""

_Text = Annotated[str, Field(min_length=1, max_length=4000)]


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Failure(_Answer):
    check: _Text
    detail: _Text
    """The end of the check's log, and what it says went wrong."""


class CiCheck(_Answer):
    """How the CI of a pull request's head ended."""

    state: Literal["passed", "failed", "no_checks", "timeout"]
    summary: _Text
    failures: Annotated[list[Failure], Field(max_length=20)]
    """Each failing check; empty unless the state is ``failed``."""


QUESTION = """\
Say how the CI of this pull request's head commit ends. Use the GitHub API with the access that
your sandbox has: the check runs and the commit statuses of the head's SHA. Do not change any
file, and do not run anything of the pull request's.

CI may not have started, or may be running. Poll every 30 seconds until every check run and
status has ended, for 25 minutes at most. Then answer:

- passed: every check ended and none failed (skipped and neutral checks do not fail);
- failed: a check ended failed, cancelled or timed out. Give each such check in failures, with the
  end of its log, and what the log says went wrong, so that a developer can fix it. Do not wait
  for the checks that still run once one has failed and the others have ended;
- no_checks: the head has no check runs and no statuses after 3 minutes;
- timeout: checks still run after 25 minutes.

The summary says in a sentence or two how CI stands."""


class CodeCiCheck(Runner):
    """``code-ci-check``: waits for the CI of a pull request, and reports how it ended."""

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        inputs: dict[str, Any] = task.inputs if isinstance(task.inputs, dict) else {}
        pull_request = inputs.get("pull_request")
        if not isinstance(pull_request, str):
            return Outcome(error="pull_request: expected the link of a pull request")
        asked: dict[str, Any] = {
            "kind": "review",
            "pull_request": pull_request,
            "prompt": QUESTION,
            "answer_schema": CiCheck.model_json_schema(),
            "harness": inputs.get("harness"),
            "model": inputs.get("model"),
        }
        agent = await the_runner(os.environ.get(AGENT) or "fabric-openshell")
        outcome = await agent.run(Task(id=task.id, inputs=asked, deadline=task.deadline), deadline)
        if outcome.error is not None:
            return outcome
        response = outcome.result.get("response") if isinstance(outcome.result, dict) else None
        try:
            check = CiCheck.model_validate(response)
        except ValidationError as error:
            return Outcome(error=f"the agent's answer does not fit: {error}")
        return Outcome(result=check.model_dump(mode="json"))
