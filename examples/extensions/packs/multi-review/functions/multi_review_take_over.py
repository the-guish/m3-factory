"""The Python tasks of the flow take_over_pr, on m3-functions.

take_over_pr takes over a person's pull request (docs/take_over_pr.md). It reads the pull
request as it stands, and changes nothing of it: whether it merges into its base with no
conflict, how CI ended on its head, and a multi review of it. A person triages the findings.
On Rework, full_cycle_code_review takes the rest, as a sub-flow: its agent works on
``m3/<branch>``, with a draft pull request into the person's branch. The handlers:

- ``prepare``: checks the inputs and the pull request. Its result is the run's plan.
- ``link``, ``branch_of``, ``repository_of``, ``reviewers_of``: one value of the plan each, as
  a sub-flow's input takes it.
- ``instructions``: what every reviewer reads: the task, and the decisions that hold.
- ``mergeable``: whether the pull request merges into its base with no conflict.
- ``wait_ci``: CI on the pull request's head, as ci_fix reads it.
- ``review_deadline``: when the multi review ends.
- ``triage_brief``, ``gate``: what the person decides on, and whether a person needs to.
- ``decided``, ``next_step``: the person's decisions, and whether the agent takes over.
- ``task_of``: the task of full_cycle_code_review: the conflicts, CI and the findings to fix.
- ``report``: the run's output.

GitHub is read with the functions worker's own client and token, of ``m3_worker_basic.github``.
``prepare`` reads the pull request; full_cycle_code_review writes what it writes.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime
from typing import Any

import multi_review_ci
import multi_review_full_cycle as full_cycle
import multi_review_functions

from m3_worker_basic.github import GitHub

DEFAULT_REVIEWERS = json.dumps(
    [
        {"model": "sonnet", "effort": "xhigh"},
        {"model": "sonnet", "effort": "xhigh"},
        {"model": "opus", "effort": "xhigh"},
    ]
)
"""The reviewers of a run whose input ``reviewers`` is empty."""

MERGEABLE_SECONDS = 300.0
"""How long ``mergeable`` waits for GitHub to say whether the pull request merges."""

MOST_LOG_CHARS = 3000
"""The end of a failed step's log that the agent's task holds, per failed check."""

TASK_QUESTION = """\
Take over the pull request {link}, "{title}". Its branch {branch} is checked out, and the pull
request goes into {base}.

What the pull request does:

{task}

Finish it:

{steps}

- Keep the work to what these steps need. Leave the rest of the pull request as it is.
- Run the tests that cover what you change, when you can, and see them pass.
- Do not skip, disable or delete a test to make a check pass.
- Commit on the checked-out branch. The worker pushes it to a pull request of its own."""


# The plan


async def prepare(pull_request: str, reviewers: str, task: str) -> dict[str, Any]:
    """The run's plan: the pull request, its branch and base, the task, the reviewers, and the
    agent's branch, ``m3/<branch>``.

    The pull request is open, and its branch is in its own repository: the agent's branch
    starts from it. ``task`` is what the pull request does; empty, its title and description.
    ``reviewers`` is multi_review's JSON list of rows; empty, ``DEFAULT_REVIEWERS``.
    """
    plan = multi_review_ci.plan(pull_request, full_cycle.AGENT, full_cycle.EFFORT)
    repository, number = plan["repository"], plan["number"]
    rows = reviewers.strip() or DEFAULT_REVIEWERS
    multi_review_functions.plan(rows, "")
    async with GitHub() as github:
        found = await github.get(f"/repos/{repository}/pulls/{number}")
    if found.get("state") != "open":
        raise RuntimeError(f"{plan['pull_request']} is {found.get('state')}, not open")
    head = found["head"]
    if (head.get("repo") or {}).get("full_name") != repository:
        raise RuntimeError(
            f"{plan['pull_request']} comes from a fork: the agent's branch starts in "
            f"{repository} alone"
        )
    title, body = str(found.get("title") or ""), str(found.get("body") or "")
    said = task.strip() or "\n\n".join(part for part in (title.strip(), body.strip()) if part)
    branch = str(head["ref"])
    # The checks of full_cycle_code_review's own prepare, before a person spends a triage: the
    # branch's name, and no pull request of m3/<branch> into another branch.
    work_branch = await full_cycle.prepare(repository, branch, said or title or branch)
    return {
        "pull_request": plan["pull_request"],
        "repository": repository,
        "number": number,
        "branch": branch,
        "base": str(found["base"]["ref"]),
        "title": title,
        "task": said or title or branch,
        "reviewers": rows,
        "work_branch": work_branch,
    }


def link(plan: dict[str, Any]) -> str:
    return str(plan["pull_request"])


def branch_of(plan: dict[str, Any]) -> str:
    return str(plan["branch"])


def repository_of(plan: dict[str, Any]) -> str:
    return str(plan["repository"])


def reviewers_of(plan: dict[str, Any]) -> str:
    return str(plan["reviewers"])


async def instructions(plan: dict[str, Any]) -> str:
    """What every reviewer reads: the task, and the findings that a person ignored or deferred
    in an earlier run, from the ledger of ``m3/<branch>``'s pull request, when one is open."""
    return await full_cycle.ledger(plan["repository"], plan["work_branch"], plan["task"])


# The pull request as it stands


async def mergeable(plan: dict[str, Any]) -> dict[str, Any]:
    """Whether the pull request merges into its base with no conflict. GitHub works it out
    after a push, and says ``null`` meanwhile: the wait lasts ``MERGEABLE_SECONDS`` at most."""
    poll = min(float(os.environ.get(multi_review_ci.POLL) or 30), 10.0)
    ends = time.monotonic() + MERGEABLE_SECONDS
    async with GitHub() as github:
        while True:
            found = await github.get(f"/repos/{plan['repository']}/pulls/{plan['number']}")
            said = found.get("mergeable")
            if said is not None:
                return {
                    "conflicts": said is False,
                    "state": str(found.get("mergeable_state") or ""),
                    "head": str(found["head"]["sha"]),
                }
            if time.monotonic() > ends:
                raise RuntimeError(
                    f"GitHub did not say whether {plan['pull_request']} merges into "
                    f"{plan['base']} in {MERGEABLE_SECONDS:.0f} seconds"
                )
            await asyncio.sleep(poll)


async def wait_ci(plan: dict[str, Any]) -> dict[str, Any]:
    """CI on the pull request's head, as ci_fix reads it: the checks of sign-offs and of
    signatures are skipped. One of those that failed fails the run: they read the person's own
    commits, which no agent mends."""
    ci = await multi_review_ci.wait(plan, agent_branch=False)
    if ci["skipped_failed"]:
        raise RuntimeError(
            f"{', '.join(ci['skipped_failed'])} failed on {plan['pull_request']}: sign off and "
            "sign its commits, then start the run again"
        )
    return ci


def review_deadline(after: Any) -> datetime:
    """When the multi review ends: ``MULTI_REVIEW_REVIEW_MINUTES`` from now."""
    return full_cycle.review_deadline(after)


# The triage


def triage_brief(
    plan: dict[str, Any], merge: dict[str, Any], ci: dict[str, Any], review: dict[str, Any]
) -> dict[str, Any]:
    """What the person's triage shows: the conflicts, CI, and one card per finding of the
    review, those of every reviewer first. ``state`` is ``clean`` when nothing is left to do:
    no finding, CI passed and no conflict."""
    kept = full_cycle.agreed(review)
    unanimous = [{k: v for k, v in f.items() if k != "findings"} for f in kept["unanimous"]]
    cards = unanimous + kept["unsettled"]
    failed = ci["state"] == "failed"
    clean = not cards and not failed and not merge["conflicts"]
    return {
        "pull_request": plan["pull_request"],
        "state": "clean" if clean else "triage",
        "summary": _summary(plan, merge, ci, kept, cards),
        "findings": cards,
        "conflicts": bool(merge["conflicts"]),
        "ci": {
            "state": ci["state"],
            "head": ci["head"],
            "failures": [
                {**f, "log": f["log"] and multi_review_ci._tail(f["log"], MOST_LOG_CHARS)}
                for f in ci["failures"]
            ],
            "more_failures": ci["more_failures"],
        },
    }


def _summary(
    plan: dict[str, Any],
    merge: dict[str, Any],
    ci: dict[str, Any],
    kept: dict[str, Any],
    cards: list[dict[str, Any]],
) -> str:
    """The pull request as it stands, in a few sentences, for the person."""
    count = full_cycle._count
    if cards:
        found = (
            f"The review found {count(len(cards), 'finding')}, "
            f"{len(kept['unanimous'])} of every reviewer."
        )
    else:
        found = "The review found nothing."
    head = f"`{ci['head'][:12]}`"
    if ci["state"] == "failed":
        names = [f["name"] for f in ci["failures"]] + list(ci["more_failures"])
        tested = f"CI failed on {head}: {', '.join(names)}."
    else:
        tested = f"CI passed on {head}."
    merges = (
        f"It has conflicts with {plan['base']}."
        if merge["conflicts"]
        else f"It merges into {plan['base']} with no conflict."
    )
    rework = (
        "Rework hands the agent the findings marked Fix"
        + (", CI's failures" if ci["state"] == "failed" else "")
        + (" and the conflicts" if merge["conflicts"] else "")
        + ". Ready ends the run."
    )
    return f"{found} {tested} {merges} {rework}"


def gate(brief: dict[str, Any]) -> str:
    """The case of the switch triage: ``clean`` when nothing is left to do, and the run ends
    with no person; ``triage`` otherwise."""
    return "clean" if brief["state"] == "clean" else "triage"


def decided(brief: dict[str, Any], triage: dict[str, Any]) -> dict[str, Any]:
    """The person's triage: each card with its decision and note, and Ready or Rework."""
    findings = full_cycle._decided(brief, triage)
    return {"verdict": str(triage["verdict"]), "findings": findings}


def next_step(brief: dict[str, Any], decided: dict[str, Any] | None) -> str:
    """The case of the switch take_over: ``fix`` after a Rework with something to do, the
    findings marked Fix, CI's failures or the conflicts; ``done`` otherwise."""
    if decided is None or decided["verdict"] != "rework":
        return "done"
    marked = any(f["decision"] == "fix" for f in decided["findings"])
    todo = marked or brief["ci"]["state"] == "failed" or brief["conflicts"]
    return "fix" if todo else "done"


def task_of(plan: dict[str, Any], brief: dict[str, Any], decided: dict[str, Any]) -> str:
    """The task of full_cycle_code_review: the pull request, then each thing to do. Its agent
    reads it, and its reviewers read it as their instructions. The findings that the person
    ignored or deferred are in it too: neither the agent nor the reviewers act on them."""
    steps: list[str] = []
    if brief["conflicts"]:
        steps.append(
            f"Merge origin/{plan['base']} into the branch, and resolve the conflicts. Keep "
            "what both sides mean to do."
        )
    ci = brief["ci"]
    if ci["state"] == "failed":
        failures = json.dumps(
            {"failures": ci["failures"], "more_failures": ci["more_failures"]},
            indent=2,
            ensure_ascii=False,
        )
        steps.append(
            f"Make CI pass. These checks failed on the pull request's head, "
            f"{ci['head'][:12]}:\n\n```json\n{failures}\n```"
        )
    marked = [f for f in decided["findings"] if f["decision"] == "fix"]
    if marked:
        cards = [
            {k: f[k] for k in ("title", "severity", "where", "description", "note")} for f in marked
        ]
        steps.append(
            "Fix each finding below, which a person asked for. Follow the person's note where "
            "it says how. A finding that is wrong gets no change: say why in your summary.\n\n"
            f"```json\n{json.dumps(cards, indent=2, ensure_ascii=False)}\n```"
        )
    left = [f for f in decided["findings"] if f["decision"] in ("ignore", "defer")]
    told = TASK_QUESTION.format(
        link=plan["pull_request"],
        title=plan["title"],
        branch=plan["branch"],
        base=plan["base"],
        task=plan["task"],
        steps="\n\n".join(f"{n}. {step}" for n, step in enumerate(steps, start=1)),
    )
    if left:
        told += (
            "\n\nA person decided to leave the findings below as they are. Do not act on them, "
            "and do not report them again:\n\n"
            + "\n".join(
                f"- {f['title']}"
                + (f" (`{f['where']}`)" if f["where"] else "")
                + (": deferred." if f["decision"] == "defer" else ": ignored.")
                + (f" The person's note: {f['note']}" if f["note"] else "")
                for f in left
            )
        )
    return told


# The report


def report(
    plan: dict[str, Any],
    brief: dict[str, Any],
    decided: dict[str, Any] | None,
    fixed: dict[str, Any] | None,
) -> dict[str, Any]:
    """The output of take_over_pr: ``clean`` when nothing was left to do, ``ready`` when a
    person ended it with no fix, ``fixed`` once full_cycle_code_review ended as Ready. ``fixed``
    is full_cycle_code_review's output, whose pull request the person squashes into the
    branch."""
    state = "fixed" if fixed else "ready" if decided else "clean"
    lines = [
        f"## Take over of {plan['pull_request']}",
        "",
        brief["summary"].split(" Rework hands")[0],
    ]
    findings = decided["findings"] if decided else []
    if findings:
        lines += [
            "",
            "### The decisions of the triage",
            "",
            "| finding | found by | severity | decision | note |",
            "|---|---|---|---|---|",
            *(
                f"| {full_cycle._cell(f['title'])} | {f['found']} | {f['severity']} "
                f"| {f['decision']} | {full_cycle._cell(f['note'])} |"
                for f in findings
            ),
        ]
    if fixed:
        lines += [
            "",
            f"The agent's work is on {fixed['pull_request']}, from {plan['work_branch']} into "
            f"{plan['branch']}. Squash it into {plan['branch']}: the agent's commits carry no "
            "sign-off and no signature.",
            "",
            # full_cycle_code_review's report, one heading level down.
            re.sub(r"(?m)^(#{2,3}) ", r"#\1 ", str(fixed["report"])).rstrip("\n"),
        ]
    elif state == "ready":
        left = []
        if brief["ci"]["state"] == "failed":
            left.append("CI fails.")
        if brief["conflicts"]:
            left.append(f"The conflicts with {plan['base']} are left.")
        marked = [f["title"] for f in findings if f["decision"] == "fix"]
        if marked:
            left.append("Marked Fix, and not done: " + "; ".join(marked) + ".")
        lines += ["", "A person ended the run with no fix." + "".join(f" {x}" for x in left)]
    return {
        "pull_request": plan["pull_request"],
        "state": state,
        "conflicts": brief["conflicts"],
        "ci": brief["ci"]["state"],
        "findings": [
            {k: f[k] for k in ("key", "found", "severity", "title", "where", "decision", "note")}
            for f in findings
        ],
        "full_cycle": fixed,
        "report": "\n".join(lines) + "\n",
    }
