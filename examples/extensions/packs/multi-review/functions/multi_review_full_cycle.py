"""The Python tasks of the flow full_cycle_code_review and of its sub-flows, on m3-functions.

full_cycle_code_review takes a task from its description to a pull request that a person calls
ready (docs/full_cycle_code_review.md). Three loops nest: the person's, the deep review's and the
quick review's. Every round of the innermost one starts with the code agent's work, on a branch
of its own, ``m3/<branch>``, which starts from the person's branch. CI and the reviews follow
it, and a person triages what is left. These handlers are the parts that need no agent, by the
flow that runs them:

- full_cycle_code_review: ``prepare``, ``approved`` and ``report``.
- full_cycle_code_review_round, one round of the person's loop: ``ledger``, ``settled``,
  ``triage_brief``, ``record`` and ``round_outcome``.
- deep_review_round, one round of the deep loop: ``settled``, ``gate``, ``pull_request_of``,
  ``review_deadline``, ``verify_brief``, ``verified`` and ``deep_outcome``.
- quick_review_round, one round of the quick loop: ``work``, ``work_kind``, ``base``,
  ``prompt``, ``deadline``, ``pull_request``, ``review_gate``, ``ci_agent``,
  ``review_deadline``, ``verify_brief``, ``verified`` and ``outcome``.

A finding that every reviewer of a review found is **unanimous**, 3/3 with three reviewers. A
finding that fewer found is **unsettled**. A finding's severity is its reviewers' majority vote.
After each review a **verifier**, a code agent on the implementer's model in a session of its
own, checks each medium, high and blocker finding against the code: ``confirmed``, ``refuted``
or ``unsure``. It checks no low finding. The findings **to fix**, which the agent of the next
round fixes, are:

- a unanimous finding that the verifier did not refute: a low one, a confirmed one or an unsure
  one;
- an unsettled finding that the verifier confirmed.

The others are **left** to the person's triage, each with the verifier's verdict and reason.
The triage shows the findings left of the round's last review. A **refuted** finding of an
earlier review of the round would be lost there, so each round carries its review's refuted
findings forward, with those of the reviews before it, and the triage adds them, once each.

The agent's **work** in a round follows from the rounds before it, which the flows read with
``past.``: the fix of a review's findings to fix, a person's rework, or the task's
implementation when no round ran yet. Every piece of it is one code task, on the agent's branch.
The pull request of that branch is read from GitHub where a step needs it.

GitHub is read and written with the functions worker's own client and token, of
``m3_worker_basic.github``. ``prepare`` creates the person's branch, which takes
``contents: write``. ``record`` writes the ledger, a comment of the pull request, which takes
``pull_requests: write``.

The variables of this module:

- ``MULTI_REVIEW_TASK_MINUTES``: how long the agent implements, and reworks, 120 by default.
- ``MULTI_REVIEW_REVIEW_MINUTES``: how long one multi review takes, its reviewers and its
  consolidation, 60 by default.
- ``MULTI_REVIEW_FIX_MINUTES``: how long the agent fixes a review's findings, 60 by default.

``MULTI_REVIEW_CI_POLL_SECONDS`` of ``multi_review_ci`` spaces the reads of a pull request's
head too.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import multi_review_ci
import multi_review_functions

from m3_worker_basic.github import GitHub, GitHubError

MAIN = "main"
"""The branch that a person's branch starts from, when GitHub has none."""

WORK_PREFIX = "m3/"
"""Where the agent's branch is: the code worker pushes to a branch under ``m3/`` alone."""

AGENT, EFFORT = "claude", "high"
"""An agent of ci_fix and its effort, as ``multi_review_ci.AGENTS`` names them, which ``record``
reads the pull request's link with. The fixes of ci_fix run on the person's implementer."""

MAX_ROUNDS = 20
"""The rounds of the person's loop at most: the ``max_cycles`` of full_cycle_code_review."""

TASK_MINUTES = "MULTI_REVIEW_TASK_MINUTES"
REVIEW_MINUTES = "MULTI_REVIEW_REVIEW_MINUTES"
FIX_MINUTES = "MULTI_REVIEW_FIX_MINUTES"

DECISIONS = ("fix", "ignore", "defer")
"""What a person decides of a finding, as the screen triage names them."""

VERDICTS = ("rework", "ready")
"""How a person ends a triage, as the screen triage names them."""

CHECKS = ("confirmed", "refuted", "unsure")
"""A verifier's verdicts on a finding, as the runner multi-review-verify gives them."""

VERIFIED = ("blocker", "high", "medium")
"""The severities that the verifier checks: a low finding gets no verdict."""

LEDGER = "<!-- m3:multi-review:ledger -->"
"""The first line of the ledger: the pull request's comment with the decisions that hold."""
_LEDGER_DATA = re.compile(r"<!-- m3:multi-review:ledger:data (.*?) -->", re.DOTALL)

MOST_TASK_CHARS = 20_000
"""The most of the task's description that the reviewers read."""
MOST_DESCRIPTION_CHARS = 2000
"""The most of a finding's description that a round's outcome keeps. A loop hands every round's
outcome to its exit condition, and a task's inputs fit in 1 MiB."""
MOST_DETAIL_CHARS = 2000
"""The most of a reviewer's detail, and of its fix, that a round's outcome keeps for the agent
of the fix."""

REVIEW_QUESTION = """\
A review found the problems below in the work on the branch {branch}, which is checked out.
Every reviewer found each one, or a verifier checked it in the code and confirmed it.

Fix each finding. Read what each reviewer says of it: the place, what is wrong, and the fix that
the reviewer proposes. Read the verifier's reason too, where the finding has one. Find the cause
in the code, and fix the cause.

- Keep the fix to what the findings need. Leave the rest of the work as it is.
- Run the tests that cover what you change, when you can, and see them pass.
- Do not skip, disable or delete a test to make a finding go away.
- A finding that is wrong gets no change: say why in your summary.
- Commit the fix on {branch}. The worker pushes it to the pull request.

The findings, as JSON:

```json
{findings}
```"""

REWORK_QUESTION = """\
A person read the reviews of the work on the branch {branch}, which is checked out. The branch
implements this task:

{task}

The person asks for a fix of each finding below. Each one holds the person's note: follow it
where it says how.

- Keep the fix to what the findings and their notes need. Leave the rest of the work as it is.
- Run the tests that cover what you change, when you can, and see them pass.
- Do not skip, disable or delete a test to make a finding go away.
- Commit the fix on {branch}. The worker pushes it to the pull request.

The findings, as JSON:

```json
{findings}
```"""
MOST_LEDGER_BYTES = 60_000
"""The most of the ledger's comment, in UTF-8. GitHub takes 65,536 characters in a comment, and
refuses a longer one: the write would fail after the person's triage. A text holds no more
characters than bytes, so the bound holds however GitHub counts."""
MOST_TITLE_CHARS, MOST_WHERE_CHARS, MOST_NOTE_CHARS = 200, 300, 500
"""The most of each text of a decision that the ledger keeps. So a decision has a most size,
and the last one always fits."""

_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
# The parts of a branch that m3/<branch> may hold, as m3_core.branches has the rule of a task's
# branch: words that git takes as the parts of a ref.
_PART = r"[A-Za-z0-9_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*"
_BRANCH = re.compile(rf"^{_PART}(?:/{_PART})*$")


def _minutes(name: str, default: float) -> timedelta:
    try:
        return timedelta(minutes=float(os.environ.get(name) or default))
    except ValueError:
        raise ValueError(f"{name}: expected a number") from None


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1] + "…"


# full_cycle_code_review


async def prepare(
    repository: str,
    branch: str,
    task: str,
    implementer_harness: str,
    implementer_provider: str,
    implementer_model: str,
    implementer_effort: str,
    quick_reviewers: str,
    quick_consolidator: str,
    deep_reviewers: str,
    deep_consolidator: str,
) -> str:
    """The run's inputs, checked, and the agent's branch, ``m3/<branch>``: the branch of every
    code task.

    ``branch`` is the person's branch: GitHub gets it from ``main`` when it has none. An open
    pull request of the agent's branch into another branch fails the run. The implementer and
    the agents of both reviews are checked against ``multi_review_functions.AGENTS`` here, so a
    wrong one fails the run before any agent works.
    """
    repository, branch = repository.strip(), branch.strip()
    if not _REPOSITORY.match(repository):
        raise ValueError(f"repository: expected owner/name, not {repository!r}")
    if not _BRANCH.match(branch) or any(part.endswith(".lock") for part in branch.split("/")):
        raise ValueError(
            f"branch: expected a branch of words that git takes, such as feature/health-check, "
            f"not {branch!r}"
        )
    if not task.strip():
        raise ValueError("task: expected the task's description")
    agents(
        {
            "harness": implementer_harness,
            "model_provider": implementer_provider,
            "model": implementer_model,
            "effort": implementer_effort,
        },
        quick=(quick_reviewers, quick_consolidator),
        deep=(deep_reviewers, deep_consolidator),
    )
    own = WORK_PREFIX + branch
    owner = repository.split("/", 1)[0]
    async with GitHub() as github:
        if await _head_of_branch(github, repository, branch) is None:
            main = await _head_of_branch(github, repository, MAIN)
            if main is None:
                raise RuntimeError(f"{repository} has no branch {MAIN} to start {branch} from")
            await github.post(
                f"/repos/{repository}/git/refs", {"ref": f"refs/heads/{branch}", "sha": main}
            )
        found = await github.get(
            f"/repos/{repository}/pulls", head=f"{owner}:{own}", state="open", per_page=10
        )
    for pull in found if isinstance(found, list) else []:
        into = str(pull["base"]["ref"])
        if into != branch:
            raise RuntimeError(
                f"{own} has an open pull request into {into}, {pull['html_url']}: close it, "
                f"or enter {into}"
            )
    return own


def agents(implementer: dict[str, str], quick: tuple[str, str], deep: tuple[str, str]) -> None:
    """Checks the run's agents: the implementer's row, and each review's reviewers and
    consolidator, as JSON. An empty consolidator is ``multi_review_functions.CONSOLIDATOR``.
    Raises ``ValueError``, which names the wrong one."""
    multi_review_functions.agent(implementer, "implementer")
    for tier, (reviewers, consolidator) in (("quick", quick), ("deep", deep)):
        try:
            multi_review_functions.reviewers_of(reviewers)
            multi_review_functions.consolidator_of(consolidator)
        except ValueError as error:
            raise ValueError(f"the {tier} review's {error}") from None


async def _head_of_branch(github: GitHub, repository: str, branch: str) -> str | None:
    """The commit of a branch, or ``None`` when GitHub has no such branch."""
    try:
        found = await github.get(f"/repos/{repository}/git/ref/heads/{branch}")
    except GitHubError as error:
        if error.status == 404:
            return None
        raise
    return str(found["object"]["sha"])


async def _open_pull(github: GitHub, repository: str, work_branch: str) -> dict[str, Any] | None:
    """The open pull request of the agent's branch into the person's, or ``None``. A run before
    may have left it: the code worker opens it at the first push of the agent's branch."""
    owner = repository.split("/", 1)[0]
    found = await github.get(
        f"/repos/{repository}/pulls",
        head=f"{owner}:{work_branch}",
        base=work_branch.removeprefix(WORK_PREFIX),
        state="open",
    )
    opened: dict[str, Any] | None = found[0] if found else None
    return opened


def approved(rounds: list[dict[str, Any]], count: int) -> bool:
    """The exit condition of the person's loop: the person pressed Ready in the last round so
    far. A person who still asks for a rework in the last round fails the run."""
    if rounds[-1]["verdict"] == "ready":
        return True
    if int(count) >= MAX_ROUNDS:
        raise RuntimeError(f"a person asked for a rework {int(count)} times: the run ends")
    return False


def report(rounds: list[dict[str, Any]]) -> dict[str, Any]:
    """The output of full_cycle_code_review: every round of the person, and the same in
    Markdown. ``deferred`` and ``not_done`` are the work that is left for later."""
    last = rounds[-1]
    deferred = [f for r in rounds for f in r["findings"] if f["decision"] == "defer"]
    # Ready ends the run as it stands: a finding still marked Fix was not fixed.
    not_done = [f for f in last["findings"] if f["decision"] == "fix"]
    times = f"{len(rounds)} {'round' if len(rounds) == 1 else 'rounds'}"
    lines = [
        f"## Full cycle code review of {last['pull_request']}",
        "",
        f"A person called it ready after {times}.",
        "",
        "| round | deep reviews | quick reviews | fixes of the reviews | the reviews ended "
        "| verdict |",
        "|---|---|---|---|---|---|",
    ]
    for number, r in enumerate(rounds, start=1):
        c = r["counts"]
        lines.append(
            f"| {number} | {c['deep_reviews']} | {c['quick_reviews']} | {c['fixes']} "
            f"| {r['state']} | {r['verdict']} |"
        )
    for number, r in enumerate(rounds, start=1):
        if not r["findings"]:
            continue
        lines += [
            "",
            f"### The decisions of round {number}",
            "",
            "| finding | found by | verifier | decision | note |",
            "|---|---|---|---|---|",
            *(
                f"| {_cell(f['title'])} | {f['found']} | {f['check'] or 'not verified'} "
                f"| {f['decision']} | {_cell(f['note'])} |"
                for f in r["findings"]
            ),
        ]
    for title, left in (("Deferred", deferred), ("Marked Fix, and not done", not_done)):
        if left:
            lines += ["", f"### {title}", ""]
            lines += [
                f"- {f['title']}"
                + (f" (`{f['where']}`)" if f["where"] else "")
                + (f": {f['note']}" if f["note"] else "")
                for f in left
            ]
    return {
        "pull_request": last["pull_request"],
        "state": "ready",
        "rounds": rounds,
        "deferred": deferred,
        "not_done": not_done,
        "report": "\n".join(lines) + "\n",
    }


def _cell(text: str) -> str:
    """A text as one cell of a Markdown table."""
    return " ".join(str(text).split()).replace("|", "\\|")


# full_cycle_code_review_round


async def ledger(repository: str, work_branch: str, task: str) -> str:
    """What every reviewer of this round reads, as multi_review's ``instructions``: the task
    that the pull request implements, and the findings that a person ignored or deferred in the
    rounds before, which the ledger keeps on the pull request. The first round of a new branch
    has no pull request yet, and so no ledger."""
    async with GitHub() as github:
        opened = await _open_pull(github, repository, work_branch)
        found = opened and await _ledger_comment(github, repository, int(opened["number"]))
    return instructions(task, entries_of(str(found["body"])) if found else [])


def instructions(task: str, entries: list[dict[str, Any]]) -> str:
    """The reviewers' instructions: the task, then the decisions that hold."""
    lines = [
        "The pull request implements this task:",
        "",
        _cut(task.strip(), MOST_TASK_CHARS),
    ]
    if entries:
        lines += [
            "",
            "A person already decided on the findings below. Do not report them again, nor a "
            "finding that describes the same problem:",
            "",
        ]
        for entry in entries:
            decided = "deferred" if entry["decision"] == "defer" else "ignored"
            where = f" (`{entry['where']}`)" if entry.get("where") else ""
            note = f" The person's note: {entry['note']}" if entry.get("note") else ""
            lines.append(f"- {entry['title']}{where}: {decided}.{note}")
    return "\n".join(lines)


async def _ledger_comment(github: GitHub, repository: str, number: int) -> dict[str, Any] | None:
    """The ledger: the pull request's first comment that starts with ``LEDGER``."""
    for page in range(1, 11):
        listed = await github.get(
            f"/repos/{repository}/issues/{number}/comments", per_page=100, page=page
        )
        for comment in listed:
            if str(comment.get("body") or "").startswith(LEDGER):
                found: dict[str, Any] = comment
                return found
        if len(listed) < 100:
            break
    return None


def entries_of(body: str) -> list[dict[str, Any]]:
    """The decisions that a ledger holds. A ledger that ``record`` did not write fails the
    round: a lost decision would let a fix go against a person."""
    match = _LEDGER_DATA.search(body)
    try:
        entries = json.loads(match.group(1)) if match else None
    except json.JSONDecodeError:
        entries = None
    if not isinstance(entries, list) or not all(
        isinstance(e, dict) and e.get("decision") in ("ignore", "defer") and e.get("title")
        for e in entries
    ):
        raise RuntimeError(
            "the pull request's ledger of review decisions is not as the flow wrote it: "
            "delete that comment, or mend it"
        )
    return entries


def ledger_body(entries: list[dict[str, Any]]) -> str:
    """The ledger's comment: the decisions as a table, for people, and as JSON in an HTML
    comment, which ``entries_of`` reads."""
    # A decision's text may hold "-->": < and > travel escaped, as JSON takes them.
    data = json.dumps(entries, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")
    rows = [
        f"| {'deferred' if e['decision'] == 'defer' else 'ignored'} | {_cell(e['title'])} "
        f"| {_cell(e.get('where') or '')} | {_cell(e.get('note') or '')} |"
        for e in entries
    ]
    return "\n".join(
        [
            LEDGER,
            "## Review decisions",
            "",
            "A person decided on these findings in a triage of `full_cycle_code_review`. The "
            "reviewers of the next rounds are told not to report them again.",
            "",
            "| decision | finding | where | note |",
            "|---|---|---|---|",
            *rows,
            "",
            f"<!-- m3:multi-review:ledger:data {data} -->",
        ]
    )


def _entry(decision: str, title: str, where: str, note: str) -> dict[str, Any]:
    """A decision as the ledger keeps it, each of its texts cut."""
    return {
        "decision": decision,
        "title": _cut(title, MOST_TITLE_CHARS),
        "where": _cut(where, MOST_WHERE_CHARS),
        "note": _cut(note, MOST_NOTE_CHARS),
    }


def fitting(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The last of these decisions whose ledger fits in one comment of GitHub's: the oldest
    leave first. The ledger writes each decision twice, in its table and in its data, so a count
    of decisions bounds nothing."""
    kept = list(entries)
    while kept and len(ledger_body(kept).encode()) > MOST_LEDGER_BYTES:
        del kept[0]
    return kept


def settled(rounds: list[dict[str, Any]], count: int, most: int) -> bool:
    """The exit condition of the quick loop and of the deep loop: the last round so far is
    clean, or stuck, or the loop's last. ``most`` is the loop's ``max_cycles``: neorc fails a run
    whose loop is not done after it, so the last round ends the loop, and the round goes to the
    person."""
    return rounds[-1]["state"] in ("clean", "stuck") or int(count) >= int(most)


def triage_brief(rounds: list[dict[str, Any]]) -> dict[str, Any]:
    """What the person's triage shows: how the reviews ended, and one card per finding that is
    left. The cards come from the round's last review: its findings left, and its findings to
    fix too when a loop is stuck. Then come the findings that the verifier of an earlier review
    of the round refuted, and that no card holds yet, by title: each keyed ``E1``, ``E2``, ...,
    with the ``tier`` of its review. Each card holds the verifier's ``check``, or ``None`` for a
    finding it did not check. ``rounds`` are the rounds of the deep loop."""
    last = rounds[-1]
    review = last["review"]
    stuck = last["state"] != "clean"
    to_fix = [_card(f) for f in review["to_fix"]]
    cards = (to_fix if stuck else []) + review["left"]
    titles = {card["title"] for card in cards}
    earlier = [f for f in last["refuted"] if f["title"] not in titles]
    cards += [{**f, "key": f"E{n}"} for n, f in enumerate(earlier, start=1)]
    quick = [line for r in rounds for line in r["quick"]]
    counts = {
        "deep_reviews": sum(1 for r in rounds if r["deep"]),
        "quick_reviews": sum(1 for line in quick if line["state"] != "stuck"),
        "fixes": sum(1 for line in quick if line["work"] == "review" and line["pushed"]),
    }
    return {
        "pull_request": last["pull_request"],
        "state": "stuck" if stuck else "clean",
        "summary": _summary(last, cards, counts),
        "findings": cards,
        "counts": counts,
    }


def _summary(last: dict[str, Any], cards: list[dict[str, Any]], counts: dict[str, int]) -> str:
    """How the reviews of a round ended, in a few sentences, for the person."""
    review, tier = last["review"], last["tier"]
    ran = (
        f"{_count(counts['quick_reviews'], 'quick review')} and "
        f"{_count(counts['deep_reviews'], 'deep review')} ran, with "
        f"{_count(counts['fixes'], 'fix', 'fixes')}."
    )
    if last["state"] == "clean":
        left = (
            f"{_count(len(cards), 'finding')} left to decide." if cards else "No finding is left."
        )
        return f"The reviews are clean: no finding to fix is left. {left} {ran}"
    agreed = _count(len(review["to_fix"]), "finding")
    # The quick loop's last round ran no review: its agent committed no fix.
    if last["quick"][-1]["state"] == "stuck":
        return (
            f"The {tier} review is stuck: the agent committed no fix of its {agreed} to fix. "
            f"Decide on each. {ran}"
        )
    return (
        f"The {tier} review is stuck: its last round still found {agreed} to fix. "
        f"Decide on each. {ran}"
    )


def _count(number: int, one: str, many: str | None = None) -> str:
    return f"{number} {one if number == 1 else many or one + 's'}"


def _decided(brief: dict[str, Any], triage: dict[str, Any]) -> list[dict[str, Any]]:
    """Each card of the triage with the person's decision and note."""
    # The task has no form: neorc takes any result, so the result is checked here.
    if not isinstance(triage, dict):
        raise ValueError(f"the triage's result is not an object: {triage!r}")
    for field in ("decision", "notes"):
        if not isinstance(triage.get(field), list):
            raise ValueError(f"the triage's result has no list {field!r}")
    if triage.get("verdict") not in VERDICTS:
        raise ValueError(f"the triage's verdict {triage.get('verdict')!r} is not one of {VERDICTS}")
    cards, decisions, notes = brief["findings"], triage["decision"], triage["notes"]
    if not len(cards) == len(decisions) == len(notes):
        raise ValueError(
            f"the triage holds {len(decisions)} decisions and {len(notes)} notes for "
            f"{len(cards)} findings"
        )
    for decision in decisions:
        if decision not in DECISIONS:
            raise ValueError(f"the triage's decision {decision!r} is not one of {DECISIONS}")
    return [
        {**card, "decision": decision, "note": str(note or "").strip()}
        for card, decision, note in zip(cards, decisions, notes, strict=True)
    ]


async def record(brief: dict[str, Any], triage: dict[str, Any]) -> dict[str, Any]:
    """Writes the person's decisions that hold to the ledger: the findings ignored and deferred,
    each with its note. The ledger keeps the last decision of a finding, by its title, and the
    decisions that fit in one comment: ``dropped`` counts the oldest ones that left."""
    decided = [
        _entry(f["decision"], f["title"], f["where"], f["note"])
        for f in _decided(brief, triage)
        if f["decision"] in ("ignore", "defer")
    ]
    counts = {
        "ignored": sum(1 for e in decided if e["decision"] == "ignore"),
        "deferred": sum(1 for e in decided if e["decision"] == "defer"),
    }
    if not decided:
        return {**counts, "dropped": 0, "comment": None}
    plan = multi_review_ci.plan(brief["pull_request"], AGENT, EFFORT)
    repository = plan["repository"]
    async with GitHub() as github:
        found = await _ledger_comment(github, repository, plan["number"])
        # A hand may have written a decision of any size: each one is cut as a new one is.
        kept = [
            _entry(
                e["decision"], str(e["title"]), str(e.get("where") or ""), str(e.get("note") or "")
            )
            for e in (entries_of(str(found["body"])) if found else [])
        ]
        titles = {e["title"] for e in decided}
        held = [*(e for e in kept if e["title"] not in titles), *decided]
        entries = fitting(held)
        body = {"body": ledger_body(entries)}
        if found:
            written = await github.patch(f"/repos/{repository}/issues/comments/{found['id']}", body)
        else:
            written = await github.post(
                f"/repos/{repository}/issues/{plan['number']}/comments", body
            )
    return {**counts, "dropped": len(held) - len(entries), "comment": written.get("html_url")}


def round_outcome(
    rounds: list[dict[str, Any]],
    brief: dict[str, Any],
    triage: dict[str, Any],
    recorded: dict[str, Any],
) -> dict[str, Any]:
    """The round of the person: how the reviews ended, each finding with the person's decision,
    and Ready or Rework. ``marked`` are the findings marked Fix, each with its note: on Rework,
    the agent of the next round starts with them. The output of full_cycle_code_review_round."""
    decided = _decided(brief, triage)
    return {
        "pull_request": brief["pull_request"],
        "verdict": triage["verdict"],
        "state": brief["state"],
        "counts": brief["counts"],
        "deep_rounds": [
            {"state": r["state"], "quick": r["quick"], "deep": r["deep"]} for r in rounds
        ],
        # Without the descriptions and the verifier's reasons: the person's loop hands every round
        # to its exit condition. ``check`` is the verifier's verdict, or None.
        "findings": [
            {
                **{k: f[k] for k in ("key", "found", "severity", "title", "where")},
                "check": f["check"]["verdict"] if f.get("check") else None,
                "decision": f["decision"],
                "note": f["note"],
            }
            for f in decided
        ],
        "marked": [f for f in decided if f["decision"] == "fix"],
        "ledger": recorded,
    }


# deep_review_round


def gate(rounds: list[dict[str, Any]]) -> str:
    """The case of the round's switch deep: ``clean`` when the quick loop's last review left
    no finding to fix, ``stuck`` otherwise. The deep review runs after a clean one alone."""
    return "clean" if rounds[-1]["state"] == "clean" else "stuck"


def pull_request_of(rounds: list[dict[str, Any]]) -> str:
    """The pull request's link, as the quick loop's last round holds it: the deep review reads
    it."""
    return str(rounds[-1]["pull_request"])


def deep_outcome(quick: list[dict[str, Any]], deep: dict[str, Any] | None) -> dict[str, Any]:
    """One round of the deep loop: ``clean``, ``found`` or ``stuck``, with its last review and
    that review's ``tier``. The output of deep_review_round.

    ``deep`` is the deep review, with its verifier's checks, and ``found`` is one with a finding
    to fix: the agent of the next round starts with their fix. ``deep`` is ``None`` after a
    quick loop that is not clean: the round is stuck, and holds what the quick loop's last round
    holds.
    """
    last = quick[-1]
    told = {
        "pull_request": last["pull_request"],
        "refuted": last["refuted"],
        "quick": [
            {"work": q["work"], "pushed": q["pushed"], "state": q["state"], **_counts(q["review"])}
            for q in quick
        ],
    }
    if deep is None:
        return {
            **told,
            "state": "stuck",
            "tier": last["tier"],
            "review": last["review"],
            "deep": None,
        }
    review = agreed(deep)
    state = "found" if review["to_fix"] else "clean"
    return {
        **told,
        "refuted": refuted(last["refuted"], review, "deep"),
        "state": state,
        "tier": "deep",
        "review": review,
        "deep": {"state": state, **_counts(review)},
    }


def _counts(review: dict[str, Any]) -> dict[str, int]:
    return {"to_fix": len(review["to_fix"]), "left": len(review["left"])}


def _card(finding: dict[str, Any]) -> dict[str, Any]:
    """A finding as a card shows it: without its reviewers' own findings."""
    return {k: v for k, v in finding.items() if k != "findings"}


def refuted(
    carried: list[dict[str, Any]], review: dict[str, Any], tier: str
) -> list[dict[str, Any]]:
    """The refuted findings that a round hands on: ``carried``, of the reviews before it in the
    person's round, then the refuted findings of its own ``review``, as ``agreed`` split it, each
    with its review's ``tier``. A carried finding leaves when the review finds it again, by
    title, and refutes it again or sends it to the fix. Otherwise it stays, until the triage."""
    own = [
        {**_card(f), "tier": tier}
        for f in review["left"]
        if f["check"] and f["check"]["verdict"] == "refuted"
    ]
    replaced = {f["title"] for f in review["to_fix"]} | {f["title"] for f in own}
    return [f for f in carried if f["title"] not in replaced] + own


# quick_review_round


def work(
    rounds: list[dict[str, Any]],
    deep_rounds: list[dict[str, Any]],
    quick_rounds: list[dict[str, Any]],
) -> str:
    """What the agent does in a round of the quick loop, as one string of JSON with a ``kind``.
    It follows from the rounds before this one, the nearest loop first:

    - ``review``: a quick review, or else a deep review, found findings to fix. The agent
      fixes them. ``review`` is that review, and ``tier`` says which one.
    - ``rework``: a person pressed Rework. The agent fixes the ``findings`` marked Fix.
    - ``none``: a person pressed Rework with no finding marked Fix. The reviews read the branch
      as it stands.
    - ``implement``: no round ran yet. The agent implements the task.

    ``refuted`` are the refuted findings that the round before hands on, which ``outcome``
    hands on in turn. A person's round starts with none: the triage before showed them.
    """
    told: dict[str, Any] = {"kind": "implement"}
    if quick_rounds:
        told = {"kind": "review", "tier": "quick", "review": quick_rounds[-1]["review"]}
    elif deep_rounds:
        told = {"kind": "review", "tier": "deep", "review": deep_rounds[-1]["review"]}
    elif rounds:
        marked = rounds[-1]["marked"]
        told = {"kind": "rework", "findings": marked} if marked else {"kind": "none"}
    before = quick_rounds or deep_rounds
    told["refuted"] = before[-1]["refuted"] if before else []
    return json.dumps(told, ensure_ascii=False)


def work_kind(work: str) -> str:
    """The case of the round's switch implementer: ``none`` when the agent has nothing to do,
    ``work`` otherwise."""
    return "none" if json.loads(work)["kind"] == "none" else "work"


async def base(repository: str, work_branch: str) -> str:
    """Where the agent starts, the base of its code task: the person's branch, or the agent's
    own branch once its pull request is open. So a fix commits on the pull request's branch,
    and a run after a failed one carries on."""
    async with GitHub() as github:
        opened = await _open_pull(github, repository, work_branch)
    return work_branch if opened else work_branch.removeprefix(WORK_PREFIX)


def prompt(work: str, task: str, work_branch: str) -> str:
    """What the agent reads: the task itself for the implementation, and a question with the
    findings for a fix. A review's fix holds its findings to fix alone, each with every
    reviewer's place, detail and fix, and the verifier's check. A person's rework holds the
    findings marked Fix, each with its note, and the task."""
    told = json.loads(work)
    if told["kind"] == "implement":
        return task
    review = told["kind"] == "review"
    return (REVIEW_QUESTION if review else REWORK_QUESTION).format(
        branch=work_branch,
        task=_cut(task.strip(), MOST_TASK_CHARS),
        findings=json.dumps(
            told["review"]["to_fix"] if review else told["findings"],
            indent=2,
            ensure_ascii=False,
        ),
    )


def deadline(work: str) -> datetime:
    """When the agent's work ends, from now: ``MULTI_REVIEW_FIX_MINUTES`` for a review's
    findings, ``MULTI_REVIEW_TASK_MINUTES`` for the implementation and for a person's rework."""
    review = json.loads(work)["kind"] == "review"
    return datetime.now(UTC) + (
        _minutes(FIX_MINUTES, 60) if review else _minutes(TASK_MINUTES, 120)
    )


async def pull_request(repository: str, work_branch: str, done: dict[str, Any] | None) -> str:
    """The link of the agent's pull request, once it holds the head of the agent's branch: the
    code worker pushed, and GitHub moves the pull request after the branch. ``done`` is the
    code task's result, or ``None`` when the agent had nothing to do. No pull request fails the
    run: the agent committed nothing."""
    result = done if isinstance(done, dict) else {}
    poll = min(float(os.environ.get(multi_review_ci.POLL) or 30), 10.0)
    ends = time.monotonic() + multi_review_ci.PUSH_SECONDS
    async with GitHub() as github:
        while True:
            opened = await _open_pull(github, repository, work_branch)
            if opened is None and not result.get("pull_requests"):
                left = " It left changes without a commit." if result.get("uncommitted") else ""
                raise RuntimeError(
                    f"the agent committed nothing on {work_branch}: no pull request.{left}"
                )
            head = await _head_of_branch(github, repository, work_branch)
            if opened and opened["head"]["sha"] == head:
                return str(opened["html_url"])
            if time.monotonic() > ends:
                raise RuntimeError(f"the pull request of {work_branch} does not hold {head}")
            await asyncio.sleep(poll)


def ci_agent(harness: str, provider: str, model: str) -> str:
    """The implementer, as ci_fix's ``agent`` takes a row: one string of JSON. ``prepare``
    checked it."""
    return json.dumps({"harness": harness, "model_provider": provider, "model": model})


def review_gate(work: str, done: dict[str, Any] | None) -> str:
    """The case of the round's switch reviewers: ``stuck`` when the agent committed no fix for
    a review's findings, ``review`` otherwise. The same code would get the same findings, so a
    stuck round runs no review. A rework with no commit still gets its reviews: the reviewers
    of this round read the person's new decisions."""
    return "stuck" if json.loads(work)["kind"] == "review" and not _committed(done) else "review"


def _committed(done: dict[str, Any] | None) -> bool:
    """Whether the code worker pushed a commit of the agent's: a code task's result names its
    pull request then."""
    return isinstance(done, dict) and bool(done.get("pull_requests"))


def review_deadline(after: Any) -> datetime:
    """When the multi review ends: ``MULTI_REVIEW_REVIEW_MINUTES`` from now. ``after`` is what
    the review waits for."""
    return datetime.now(UTC) + _minutes(REVIEW_MINUTES, 60)


def _own(review: dict[str, Any], group: dict[str, Any]) -> list[dict[str, Any]]:
    """Each reviewer's own finding of a merged one, its long texts cut."""
    own = []
    for reviewer, link in sorted(group["links"].items()):
        found = review["reviews"][reviewer]["findings"][link["finding"] - 1]
        own.append(
            {
                "reviewer": reviewer,
                **{k: found[k] for k in ("severity", "title", "file", "line")},
                "detail": _cut(str(found["detail"]), MOST_DETAIL_CHARS),
                "fix": _cut(str(found["fix"]), MOST_DETAIL_CHARS),
            }
        )
    return own


def verify_brief(
    review: dict[str, Any], instructions: str, harness: str, provider: str, model: str, effort: str
) -> str:
    """The brief of the runner multi-review-verify, as one string of JSON: the review's
    findings of ``VERIFIED`` severities, whatever their votes, each with its reviewers' own
    findings, and the implementer as the verifier's agent, which ``prepare`` checked. A review
    with no such finding gives a brief with none, and the runner asks no agent."""
    findings = [
        {
            "key": group["key"],
            "severity": group["severity"],
            "title": group["title"],
            "description": _cut(group["description"], MOST_DESCRIPTION_CHARS),
            "findings": _own(review, group),
        }
        for group in review["findings"]
        if group["severity"] in VERIFIED
    ]
    agent = {"harness": harness, "model_provider": provider, "model": model, "effort": effort}
    brief = {"agent": agent, "instructions": instructions, "findings": findings}
    return json.dumps(brief, ensure_ascii=False)


def verified(review: dict[str, Any], verification: dict[str, Any]) -> dict[str, Any]:
    """The multi review with the verifier's ``checks``, a verdict and a reason per finding it
    checked, and who checked them, ``verified_by``. A check of a finding that the review has
    not, or a verdict that is not one of ``CHECKS``, fails the round."""
    keys = {group["key"] for group in review["findings"]}
    checks = verification["checks"]
    for check in checks:
        if check["key"] not in keys or check["verdict"] not in CHECKS:
            raise ValueError(f"the verifier's check is not of the review: {check!r}")
    return {
        **review,
        "checks": checks,
        "verified_by": {k: verification[k] for k in ("harness", "model", "effort")},
    }


def agreed(review: dict[str, Any]) -> dict[str, Any]:
    """A multi review as a round keeps it, its merged findings split, each with the verifier's
    ``check``: its verdict and reason, or ``None`` for a finding it did not check.

    ``to_fix`` are the findings that the agent of the next round fixes, each with its reviewers'
    own findings, which the fix's agent reads: a unanimous finding that the verifier did not
    refute, and any finding that the verifier confirmed. ``left`` are the others, which go to
    the person's triage. The long texts are cut: a loop hands every round's outcome to its exit
    condition, and a task's inputs fit in 1 MiB."""
    total = len(review["reviewers"])
    checks = {check["key"]: check for check in review.get("checks") or []}
    split: dict[str, list[dict[str, Any]]] = {"to_fix": [], "left": []}
    for group in review["findings"]:
        own = _own(review, group)
        places = [f["file"] + (f":{f['line']}" if f["line"] else "") for f in own]
        check = checks.get(group["key"])
        verdict = check["verdict"] if check else None
        card = {
            "key": group["key"],
            "found": f"{len(own)}/{total}",
            "severity": group["severity"],
            "title": group["title"],
            "description": _cut(group["description"], MOST_DESCRIPTION_CHARS),
            "where": ", ".join(dict.fromkeys(places)),
            "check": (
                {"verdict": verdict, "reason": _cut(str(check["reason"]), MOST_DESCRIPTION_CHARS)}
                if check
                else None
            ),
        }
        unanimous = len(own) == total
        if verdict == "confirmed" or (unanimous and verdict != "refuted"):
            split["to_fix"].append({**card, "findings": own})
        else:
            split["left"].append(card)
    return {"reviewers": review["reviewers"], **split}


def outcome(
    work: str, done: dict[str, Any] | None, pull_request: str, review: dict[str, Any] | None
) -> dict[str, Any]:
    """One round of the quick loop: the agent's work, then ``clean``, ``found`` or ``stuck``,
    with its review and that review's ``tier``. The output of quick_review_round.

    ``done`` is the code task's result, and ``review`` the quick review, with its verifier's
    checks. ``found`` is a review with a finding to fix: the agent of the next round starts
    with their fix. ``review`` is ``None`` in a stuck round, whose agent committed no fix for a
    review's findings: the round holds that review, which a person triages. ``refuted`` are the
    refuted findings of the round's review and of the reviews before it (``refuted``).
    """
    told = json.loads(work)
    did = {"pull_request": pull_request, "work": told["kind"], "pushed": _committed(done)}
    if review is None:
        return {
            **did,
            "state": "stuck",
            "tier": told["tier"],
            "review": told["review"],
            "refuted": told["refuted"],
        }
    kept = agreed(review)
    state = "found" if kept["to_fix"] else "clean"
    return {
        **did,
        "state": state,
        "tier": "quick",
        "review": kept,
        "refuted": refuted(told["refuted"], kept, "quick"),
    }
