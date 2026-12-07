"""The runners of the pack multi-review: reviewers of a pull request, and their consolidation.

- ``multi-review``: one reviewer. Its brief, in the task's ``prompt``, names its key, model,
  effort, agent and the person's instructions. It answers a list of findings, each graded
  blocker, high, medium or low.
- ``multi-review-consolidate``: merges every reviewer's findings into groups, G1, G2, ..., and
  grades each group by its reviewers' majority vote. Its brief, in ``prompt``, holds the reviews
  and the consolidator.
- ``multi-review-verify``: checks merged findings against the code, and gives each one a
  verdict: ``confirmed``, ``refuted`` or ``unsure``, with its reason. Its brief, in ``prompt``,
  holds the findings, the agent and the reviewers' instructions. A brief with no finding asks no
  agent. full_cycle_code_review verifies the medium findings and the more severe ones, on its
  implementer, in a session of its own.

A brief's ``agent`` is the harness, the model with its provider, and the effort that the runner
asks, as the function ``plan`` or ``collect`` checked them. A brief without one asks Claude Code,
on the model that ``MODELS`` names: the consolidation then runs on ``CONSOLIDATOR``.

The flow multi_review hands each runner its brief as one string of JSON: review_task takes fixed
params, and a reference can't reach into a fan-out's item. Each runner asks the agent that
MULTI_REVIEW_AGENT names, fabric-openshell by default, one question in a schema. The agent reads
the pull request's head in a workspace of the code worker, changes no file and runs nothing of
the pull request's.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from m3_core import Outcome, Runner, Task
from m3_worker_neorc import the_runner

AGENT = "MULTI_REVIEW_AGENT"
"""The variable that names the agent the runners ask: a runner the code worker offers."""

HARNESS = "nvidia.fabric.claude"
PROVIDER = "anthropic"
MODELS = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
    "fable": "claude-fable-5-2",
}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
SEVERITIES = ("blocker", "high", "medium", "low")
"""Most severe first: a tie in a vote goes to the one earlier here."""

CONSOLIDATOR = {"model": "opus", "effort": "medium"}

CHECKS = ("confirmed", "refuted", "unsure")
"""A verifier's verdicts on a finding."""

Severity = Literal["blocker", "high", "medium", "low"]
_Text = Annotated[str, Field(min_length=1, max_length=4000)]
_Title = Annotated[str, Field(min_length=1, max_length=200)]


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Finding(_Answer):
    severity: Severity
    title: _Title
    file: _Text
    line: Annotated[int, Field(ge=1)] | None
    detail: _Text
    """What is wrong, and why it matters."""
    fix: _Text


class Review(_Answer):
    """One reviewer's answer."""

    summary: _Text
    findings: Annotated[list[Finding], Field(max_length=50)]


class Link(_Answer):
    finding: Annotated[int, Field(ge=1)]
    severity: Severity


class Group(_Answer):
    key: Annotated[str, Field(pattern=r"^G[1-9][0-9]*$")]
    title: _Title
    description: _Text
    severity: Severity
    links: dict[Annotated[str, Field(pattern=r"^reviewer-[1-9][0-9]*$")], Link]


class Consolidation(_Answer):
    """The merged findings."""

    findings: Annotated[list[Group], Field(max_length=200)]


class Check(_Answer):
    key: Annotated[str, Field(pattern=r"^G[1-9][0-9]*$")]
    verdict: Literal["confirmed", "refuted", "unsure"]
    reason: _Text
    """Why, with the places in the code that show it."""


class Verification(_Answer):
    """A verdict on each finding."""

    checks: Annotated[list[Check], Field(max_length=200)]


REVIEW_QUESTION = """\
Review this pull request. Read its diff against the base branch, and the code that the changed
lines touch. Do not change any file, and do not run anything of the pull request's: no tests, no
scripts.

Report each problem you find: bugs, security issues, data loss, broken behaviour, missing error
handling, and risky design. Leave out matters of taste. Give each finding its file and line, what
is wrong and why it matters, and the fix. Grade each finding:

- blocker: must be fixed before the pull request merges;
- high: should be fixed before it merges;
- medium: should be fixed soon;
- low: worth a look.

Report no finding when you find no problem. The summary says in a few sentences what the pull
request does and how it stands."""

CONSOLIDATE_QUESTION = """\
Several reviewers reviewed this pull request on their own. Their findings are below, as JSON:
each reviewer's key, and its findings, numbered from 1. Read the pull request as far as you need
to judge whether two findings describe the same problem.

Merge the findings into groups. A group is one problem:

1. Put the findings that describe the same problem in one group. Every finding of every reviewer
   goes in exactly one group: none is left out, and none is in two groups. A group links one
   finding of a reviewer at most: when a reviewer reports one problem twice, its two findings go
   in two groups. A reviewer may have missed a problem, so a group may link no finding of some
   reviewers.
2. Key the groups G1, G2, and on, most severe first.
3. Give each group a title, and a description of the problem that draws on every linked finding.
4. Under links, name each linked finding by its reviewer's key and its number, with the severity
   that the reviewer gave it.
5. Grade each group by majority vote: the severity that most of its linked findings gave. On a
   tie, the more severe one wins: blocker, then high, then medium, then low.

The reviews:"""

VERIFY_QUESTION = """\
Reviewers of this pull request reported the findings below. Some of them are wrong: a reviewer
misread the code, missed where the code already handles the case, or reported a path that can't
be reached. Check each finding against the code, on its own, and give it a verdict. Read the
pull request's diff and the code that the finding names, and follow the code as far as the
verdict needs. Do not change any file, and do not run anything of the pull request's: no tests,
no scripts.

- confirmed: you traced the problem in the code, and it is real as the finding describes it.
- refuted: you showed that the finding is wrong. Name what the finding misses.
- unsure: the code alone can't settle it: it turns on runtime behaviour, on the author's intent,
  or on code outside the repository.

Give each finding's key with its verdict and its reason, in a few sentences that name the files
and lines that show it. Judge whether the problem is real, and leave its severity as it is. A
finding that one reviewer alone reported is no less real for it."""


def majority(severities: list[str]) -> str:
    """The severity most of these gave; a tie goes to the more severe."""
    counts = Counter(severities)
    return min(counts, key=lambda s: (-counts[s], SEVERITIES.index(s)))


def problems_of(
    consolidation: Consolidation, reviews: dict[str, list[dict[str, Any]]]
) -> list[str]:
    """What the consolidation gets wrong about these reviews, by reviewer's key: none if right."""
    problems: list[str] = []
    keys = [group.key for group in consolidation.findings]
    for key, count in Counter(keys).items():
        if count > 1:
            problems.append(f"the key {key} names {count} groups")
    placed: Counter[tuple[str, int]] = Counter()
    for group in consolidation.findings:
        for reviewer, link in group.links.items():
            findings = reviews.get(reviewer)
            if findings is None:
                problems.append(f"{group.key} links {reviewer}, which is no reviewer")
                continue
            if not 1 <= link.finding <= len(findings):
                problems.append(
                    f"{group.key} links {reviewer}'s finding {link.finding}, which it has not"
                )
                continue
            placed[(reviewer, link.finding)] += 1
            given = findings[link.finding - 1]["severity"]
            if link.severity != given:
                problems.append(
                    f"{group.key} gives {reviewer}'s finding {link.finding} the severity "
                    f"{link.severity}, and the reviewer gave {given}"
                )
        if not group.links:
            problems.append(f"{group.key} links no finding")
        elif group.severity != (
            voted := majority([link.severity for link in group.links.values()])
        ):
            problems.append(f"{group.key} is {group.severity}, and its links' majority is {voted}")
    for reviewer, findings in reviews.items():
        for number in range(1, len(findings) + 1):
            count = placed[(reviewer, number)]
            if count == 0:
                problems.append(f"{reviewer}'s finding {number} is in no group")
            elif count > 1:
                problems.append(f"{reviewer}'s finding {number} is in {count} groups")
    return problems


def verification_problems(verification: Verification, keys: list[str]) -> list[str]:
    """What a verification gets wrong about these findings' keys: none if right."""
    problems: list[str] = []
    given = Counter(check.key for check in verification.checks)
    for key in keys:
        if given[key] == 0:
            problems.append(f"{key} has no verdict")
        elif given[key] > 1:
            problems.append(f"{key} has {given[key]} verdicts")
    problems += [f"{key} is no finding of the list" for key in given if key not in keys]
    return problems


def _brief(task: Task) -> dict[str, Any]:
    inputs = task.inputs if isinstance(task.inputs, dict) else {}
    try:
        brief = json.loads(str(inputs.get("prompt") or ""))
    except json.JSONDecodeError as error:
        raise ValueError(f"prompt: expected the brief, as JSON: {error}") from None
    if not isinstance(brief, dict):
        raise ValueError("prompt: expected the brief, a JSON object")
    return brief


def _agent(brief: dict[str, Any]) -> dict[str, str]:
    """The agent that a brief names: its own ``agent``, or Claude Code on the model that its
    ``model`` names among ``MODELS``."""
    chosen = brief.get("agent")
    if isinstance(chosen, dict):
        if not all(isinstance(chosen.get(k), str) for k in ("harness", "model_provider", "model")):
            raise ValueError(f"expected an agent of harness, provider and model: {chosen!r}")
        return {
            "harness": chosen["harness"],
            "model_provider": chosen["model_provider"],
            "model": chosen["model"],
            "effort": str(chosen.get("effort") or ""),
        }
    model, effort = brief.get("model"), brief.get("effort")
    if model not in MODELS or effort not in EFFORTS:
        raise ValueError(f"no model {model!r} at effort {effort!r}")
    return {
        "harness": HARNESS,
        "model_provider": PROVIDER,
        "model": MODELS[model],
        "effort": effort,
    }


def _pull_request(task: Task) -> str:
    inputs = task.inputs if isinstance(task.inputs, dict) else {}
    pull_request = inputs.get("pull_request")
    if not isinstance(pull_request, str):
        raise ValueError("pull_request: expected the link of a pull request")
    return pull_request


class _Asks(Runner):
    """Asks a code agent one question about a pull request, for an answer in a schema."""

    answer: ClassVar[type[_Answer]]

    async def ask(
        self, task: Task, deadline: datetime, question: str, agent: dict[str, str]
    ) -> _Answer | Outcome:
        effort = agent["effort"]
        asked: dict[str, Any] = {
            "kind": "review",
            "pull_request": _pull_request(task),
            "prompt": question,
            "answer_schema": self.answer.model_json_schema(),
            # An empty effort is the harness's default.
            "harness": {
                "adapter_id": agent["harness"],
                "settings": {"reasoning_effort": effort} if effort else {},
            },
            "model": {"provider": agent["model_provider"], "model": agent["model"]},
        }
        runner = await the_runner(os.environ.get(AGENT) or "fabric-openshell")
        outcome = await runner.run(Task(id=task.id, inputs=asked, deadline=task.deadline), deadline)
        if outcome.error is not None:
            return outcome
        response = outcome.result.get("response") if isinstance(outcome.result, dict) else None
        try:
            return self.answer.model_validate(response)
        except ValidationError as error:
            return Outcome(error=f"the agent's answer does not fit: {error}")


class MultiReview(_Asks):
    """``multi-review``: one reviewer of the pull request, on its brief's agent."""

    answer = Review

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        try:
            brief = _brief(task)
            key, model, effort = brief["key"], brief["model"], brief["effort"]
            try:
                agent = _agent(brief)
            except ValueError as error:
                raise ValueError(f"{key}: {error}") from None
        except (ValueError, KeyError) as error:
            return Outcome(error=f"the reviewer's brief: {error}")
        question = REVIEW_QUESTION
        if instructions := str(brief.get("instructions") or "").strip():
            question += f"\n\nThe person who asked for this review adds:\n\n{instructions}"
        answer = await self.ask(task, deadline, question, agent)
        if isinstance(answer, Outcome):
            return answer
        assert isinstance(answer, Review)
        findings: list[JsonValue] = [
            {"finding": number, **finding.model_dump(mode="json")}
            for number, finding in enumerate(answer.findings, start=1)
        ]
        return Outcome(
            result={
                "reviewer": key,
                "harness": agent["harness"],
                "model": model,
                "effort": effort,
                "summary": answer.summary,
                "findings": findings,
            }
        )


class MultiReviewConsolidate(_Asks):
    """``multi-review-consolidate``: the reviewers' findings, merged and graded by majority."""

    answer = Consolidation

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        try:
            brief = _brief(task)
            reviews = {
                str(review["reviewer"]): list(review["findings"]) for review in brief["reviews"]
            }
            consolidator = brief.get("consolidator") or CONSOLIDATOR
            model, effort = consolidator["model"], consolidator["effort"]
            agent = _agent(consolidator)
        except (ValueError, KeyError, TypeError) as error:
            return Outcome(error=f"the consolidation's brief: {error}")
        shown = [
            {
                "reviewer": reviewer,
                "findings": [
                    {k: f[k] for k in ("finding", "severity", "title", "file", "line", "detail")}
                    for f in findings
                ],
            }
            for reviewer, findings in reviews.items()
        ]
        question = f"{CONSOLIDATE_QUESTION}\n\n```json\n{json.dumps(shown, indent=2)}\n```"
        answer = await self.ask(task, deadline, question, agent)
        if isinstance(answer, Outcome):
            return answer
        assert isinstance(answer, Consolidation)
        # A wrong answer gets one more question, with what is wrong in it.
        if problems := problems_of(answer, reviews):
            again = (
                f"{question}\n\nA previous answer got this wrong, fix every point:\n\n"
                + "\n".join(f"- {problem}" for problem in problems)
            )
            answer = await self.ask(task, deadline, again, agent)
            if isinstance(answer, Outcome):
                return answer
            assert isinstance(answer, Consolidation)
            if problems := problems_of(answer, reviews):
                return Outcome(error="the consolidation is wrong: " + "; ".join(problems))
        return Outcome(
            result={
                "harness": agent["harness"],
                "model": model,
                "effort": effort,
                "findings": [group.model_dump(mode="json") for group in answer.findings],
            }
        )


class MultiReviewVerify(_Asks):
    """``multi-review-verify``: a verdict on each finding of its brief, from the code."""

    answer = Verification

    async def run(self, task: Task, deadline: datetime) -> Outcome:
        try:
            brief = _brief(task)
            findings = list(brief["findings"])
            keys = [str(finding["key"]) for finding in findings]
            agent = _agent(brief)
        except (ValueError, KeyError, TypeError) as error:
            return Outcome(error=f"the verification's brief: {error}")
        done: dict[str, JsonValue] = {
            "harness": agent["harness"],
            "model": agent["model"],
            "effort": agent["effort"],
        }
        if not findings:
            return Outcome(result={**done, "checks": []})
        question = VERIFY_QUESTION
        if instructions := str(brief.get("instructions") or "").strip():
            question += f"\n\nThe reviewers read these instructions:\n\n{instructions}"
        shown = json.dumps(findings, indent=2, ensure_ascii=False)
        question += f"\n\nThe findings, as JSON:\n\n```json\n{shown}\n```"
        answer = await self.ask(task, deadline, question, agent)
        if isinstance(answer, Outcome):
            return answer
        assert isinstance(answer, Verification)
        # A wrong answer gets one more question, with what is wrong in it.
        if problems := verification_problems(answer, keys):
            again = (
                f"{question}\n\nA previous answer got this wrong, fix every point:\n\n"
                + "\n".join(f"- {problem}" for problem in problems)
            )
            answer = await self.ask(task, deadline, again, agent)
            if isinstance(answer, Outcome):
                return answer
            assert isinstance(answer, Verification)
            if problems := verification_problems(answer, keys):
                return Outcome(error="the verification is wrong: " + "; ".join(problems))
        by_key = {check.key: check for check in answer.checks}
        checks: list[JsonValue] = [by_key[key].model_dump(mode="json") for key in keys]
        return Outcome(result={**done, "checks": checks})
