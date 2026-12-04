"""The runners of the pack sec-triage: questions to a code agent about a pull request.

Each runner asks one question, and takes the answer in one schema alone. The agent reads the
pull request's head in a workspace of the code worker, changes no file and runs nothing of the
pull request's: no tests, no scripts. The worker gives the agent the schema, refuses an answer
that does not fit it, and asks once more in the same session (docs/architecture/components.md,
"The tasks"). The runner reads the answer with the same pydantic model.

- ``sec-triage``: does the pull request touch security? Claude Haiku 5.5.
- ``sec-review``: a review for security alone. Claude Opus 5.5, at medium effort.
- ``sec-review-deep``: the same review, on Claude Fable 5.2, at extra-high effort.

The code worker's image offers them in M3_RUNNERS, and the flow sec_triage names them. Each hands
its question to the agent that SEC_TRIAGE_AGENT names: fabric-openshell, the agent in the
worker's sandbox, by default, or stand-in-agent, which answers without one.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import the_runner

AGENT = "SEC_TRIAGE_AGENT"
"""The variable that names the agent the runners ask: a runner the code worker offers."""

HARNESS = "nvidia.fabric.claude"
PROVIDER = "anthropic"

Area = Literal[
    "authentication",
    "authorization",
    "roles_and_permissions",
    "sessions_and_tokens",
    "secrets_and_credentials",
    "cryptography",
]
_Text = Annotated[str, Field(min_length=1, max_length=4000)]


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Triage(_Answer):
    """Whether a pull request touches security, and where."""

    touches_security: bool
    areas: Annotated[list[Area], Field(max_length=6)]
    reason: Annotated[str, Field(min_length=1, max_length=1000)]


class Finding(_Answer):
    severity: Literal["critical", "high", "medium", "low"]
    file: _Text
    line: Annotated[int, Field(ge=1)] | None
    title: Annotated[str, Field(min_length=1, max_length=200)]
    detail: _Text
    """What is wrong, and what an attacker gains by it."""
    fix: _Text


class Review(_Answer):
    """A review for security alone."""

    verdict: Literal["no_issues", "concerns", "block"]
    summary: _Text
    findings: Annotated[list[Finding], Field(max_length=50)]


TRIAGE_QUESTION = """\
Decide whether this pull request touches security. Read its diff against the base branch, and
the code that the changed lines call or are called by. Do not review it in full.

It touches security when a change could alter who can sign in or do what, or how identity,
sessions, tokens, secrets or keys are handled, even indirectly:

- authentication: sign-in, passwords, MFA, OAuth, OIDC, SSO, API keys as identity;
- authorization: access checks, ownership checks, tenancy, policies, middleware that guards
  routes;
- roles_and_permissions: role definitions, permission lists, grants, admin paths;
- sessions_and_tokens: cookies, JWTs, expiry, refresh, revocation, CSRF;
- secrets_and_credentials: how secrets are read, stored, logged, passed or committed;
- cryptography: hashing, signing, encryption, random numbers for security.

List the areas it touches, none when it touches none. Give the reason in two sentences at
most, and name the files."""

REVIEW_QUESTION = """\
Review this pull request for security alone. Read its diff against the base branch, and the
code that the changed lines touch.

Look for: missing or broken authentication; missing or wrong authorization checks, and
privilege escalation through roles or permissions; session and token handling (expiry,
revocation, storage, comparison in constant time); secrets in code, logs or errors; injection;
unsafe deserialization; weak or misused cryptography.

Report each finding with its file and line, its severity, what is wrong and what an attacker
gains, and the fix. Leave out style and everything that is not security. The verdict is
"block" when a finding must be fixed before the pull request merges, "concerns" when findings
should be looked at, and "no_issues" when there are none."""


class StructuredReview(Runner):
    """Asks a code agent one question about a pull request, for an answer in a schema."""

    question: ClassVar[str]
    answer: ClassVar[type[_Answer]]
    model: ClassVar[str]
    effort: ClassVar[str] = ""

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        inputs = task.inputs if isinstance(task.inputs, dict) else {}
        pull_request = inputs.get("pull_request")
        if not isinstance(pull_request, str):
            return Outcome(error="pull_request: expected the link of a pull request")
        asked: dict[str, Any] = {
            "kind": "review",
            "pull_request": pull_request,
            "prompt": self.question,
            "answer_schema": self.answer.model_json_schema(),
            "harness": {
                "adapter_id": HARNESS,
                "settings": {"reasoning_effort": self.effort} if self.effort else {},
            },
            "model": {"provider": PROVIDER, "model": self.model},
        }
        # The agent is the code worker's: its sandbox serves the three runners.
        agent = await the_runner(os.environ.get(AGENT) or "fabric-openshell")
        # The agent's task is this task, with its run and its attempt: its usage names them.
        asks = Task(
            id=task.id,
            run_id=task.run_id,
            attempt=task.attempt,
            inputs=asked,
            deadline=task.deadline,
        )
        outcome = await agent.run(asks, deadline)
        if outcome.error is not None:
            return outcome
        response = outcome.result.get("response") if isinstance(outcome.result, dict) else None
        try:
            answer = self.answer.model_validate(response)
        except ValidationError as error:
            return Outcome(error=f"the agent's answer does not fit: {error}", usage=outcome.usage)
        return Outcome(
            result={
                **answer.model_dump(mode="json"),
                "model": self.model,
                "effort": self.effort or None,
            },
            usage=outcome.usage,
        )


class SecTriage(StructuredReview):
    """``sec-triage``: does the pull request touch security? A quick look, on Haiku."""

    question = TRIAGE_QUESTION
    answer = Triage
    model = "claude-haiku-5-5"


class SecReview(StructuredReview):
    """``sec-review``: a review for security alone, on Opus at medium effort."""

    question = REVIEW_QUESTION
    answer = Review
    model = "claude-opus-5-5"
    effort = "medium"


class DeepSecReview(SecReview):
    """``sec-review-deep``: the same review, on Fable at extra-high effort."""

    model = "claude-fable-5-2"
    effort = "xhigh"
