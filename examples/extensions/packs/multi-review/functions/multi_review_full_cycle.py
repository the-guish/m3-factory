"""The Python tasks of the flow full_cycle_code_review and of its sub-flows, on m3-functions.

full_cycle_code_review takes a task from its description to a pull request that a person calls
ready (docs/full_cycle_code_review.md). Three loops nest: the person's, the deep review's and the
quick review's. Every round of the innermost one starts with the code agent's work, on a branch
of its own, ``m3/<branch>``, which starts from the person's branch. CI and the reviews follow
it, and a person triages what is left. These handlers are the parts that need no agent, by the
flow that runs them:

- full_cycle_code_review: ``prepare``, ``work_branch``, ``start_from``, ``first_work``,
  ``approved`` and ``report``.
- full_cycle_code_review_round, one round of the person's loop: ``work``, ``ledger``,
  ``settled``, ``triage_brief``, ``record`` and ``round_outcome``.
- deep_review_round, one round of the deep loop: ``work``, ``settled``, ``gate``,
  ``pull_request_of``, ``review_deadline``, ``agreed`` and ``deep_outcome``.
- quick_review_round, one round of the quick loop: ``work``, ``work_kind``,
  ``implement_deadline``, ``fix_brief``, ``fix_pull_request``, ``fix_deadline``, ``pushed``,
  ``review_gate``, ``pull_request``, ``ci_passed``, ``review_deadline``, ``agreed`` and
  ``outcome``.

A finding that every reviewer of a review found is **unanimous**, 3/3 with three reviewers. A
finding that fewer found is **unsettled**. A fix takes the unanimous ones alone.

A round's **work** is what the agent does first in it, as one string of JSON with a ``kind``:

- ``implement``: the task's implementation. ``pull_request`` is the open one that a run before
  left, or null.
- ``review``: the fix of a review's unanimous ``findings``, on the ``pull_request``.
- ``rework``: the fix of the ``findings`` that a person marked Fix, on the ``pull_request``.
- ``none``: nothing. A person pressed Rework with no finding marked Fix, and the reviews read
  the ``pull_request`` as it stands.

A round's outcome holds ``next``: the work of the round after it. ``work`` reads it from the
rounds before, which a flow hands each round with ``past.``. So the agent's work is first in
its round, and a review always follows it.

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

from m3_worker_basic.github import GitHub, GitHubError

MAIN = "main"
"""The branch that a person's branch starts from, when GitHub has none."""

WORK_PREFIX = "m3/"
"""Where the agent's branch is: the code worker pushes to a branch under ``m3/`` alone."""

AGENT, EFFORT = "claude", "high"
"""The agent of the fixes and its effort, as ``multi_review_ci.AGENTS`` names them. The flows
hold the same for the implementation and for ci_fix."""

MAX_ROUNDS = 20
"""The rounds of the person's loop at most: the ``max_cycles`` of full_cycle_code_review."""

TASK_MINUTES = "MULTI_REVIEW_TASK_MINUTES"
REVIEW_MINUTES = "MULTI_REVIEW_REVIEW_MINUTES"
FIX_MINUTES = "MULTI_REVIEW_FIX_MINUTES"

KINDS = ("implement", "review", "rework", "none")
"""What the agent does first in a round: the ``kind`` of the round's work."""

DECISIONS = ("fix", "ignore", "defer")
"""What a person decides of a finding, as the triage's form names them."""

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


async def prepare(repository: str, branch: str, task: str) -> dict[str, Any]:
    """The run's inputs, checked, and the two branches of the work.

    ``branch`` is the person's branch: GitHub gets it from ``main`` when it has none. The
    agent's branch is ``m3/<branch>``. ``pull_request`` is the open pull request of the agent's
    branch into the person's, which a run before left, or ``None``.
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
    own = WORK_PREFIX + branch
    owner = repository.split("/", 1)[0]
    async with GitHub() as github:
        created = False
        if await _head_of_branch(github, repository, branch) is None:
            main = await _head_of_branch(github, repository, MAIN)
            if main is None:
                raise RuntimeError(f"{repository} has no branch {MAIN} to start {branch} from")
            await github.post(
                f"/repos/{repository}/git/refs", {"ref": f"refs/heads/{branch}", "sha": main}
            )
            created = True
        found = await github.get(
            f"/repos/{repository}/pulls", head=f"{owner}:{own}", state="open", per_page=10
        )
    pull_request: str | None = None
    for pull in found if isinstance(found, list) else []:
        into = str(pull["base"]["ref"])
        if into != branch:
            raise RuntimeError(
                f"{own} has an open pull request into {into}, {pull['html_url']}: close it, "
                f"or enter {into}"
            )
        pull_request = str(pull["html_url"])
    return {
        "repository": repository,
        "branch": branch,
        "work_branch": own,
        "created": created,
        "pull_request": pull_request,
    }


async def _head_of_branch(github: GitHub, repository: str, branch: str) -> str | None:
    """The commit of a branch, or ``None`` when GitHub has no such branch."""
    try:
        found = await github.get(f"/repos/{repository}/git/ref/heads/{branch}")
    except GitHubError as error:
        if error.status == 404:
            return None
        raise
    return str(found["object"]["sha"])


def work_branch(prepared: dict[str, Any]) -> str:
    """The agent's branch, ``m3/<branch>``: the branch of the code task."""
    return str(prepared["work_branch"])


def start_from(prepared: dict[str, Any]) -> str:
    """Where the agent starts: the person's branch, or the agent's own branch while its pull
    request is open, so that a run after a failed one carries on. The base of the code task."""
    return str(prepared["work_branch"] if prepared["pull_request"] else prepared["branch"])


def first_work(prepared: dict[str, Any]) -> str:
    """The work of the run's first round, as one string of JSON: the agent implements the task.
    It holds the pull request that ``prepare`` found, or none."""
    return json.dumps({"kind": "implement", "pull_request": prepared["pull_request"]})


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
            "| finding | found by | decision | note |",
            "|---|---|---|---|",
            *(
                f"| {_cell(f['title'])} | {f['found']} | {f['decision']} | {_cell(f['note'])} |"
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


# Every round, of the three loops


def work(first: str, rounds: list[dict[str, Any]]) -> str:
    """What the agent does first in a round of a loop, as one string of JSON: ``first`` in the
    loop's first round, and then the ``next`` of the round before. ``rounds`` are the rounds of
    the loop before this one, which the flow reads with ``past.``."""
    return json.dumps(rounds[-1]["next"], ensure_ascii=False) if rounds else first


def _told(work: str) -> dict[str, Any]:
    """A round's work, read from its JSON."""
    try:
        told = json.loads(work)
    except json.JSONDecodeError:
        told = None
    if not isinstance(told, dict) or told.get("kind") not in KINDS:
        raise ValueError(f"work: expected a round's work, as JSON, of a kind in {KINDS}")
    return told


# full_cycle_code_review_round


async def ledger(work: str, task: str) -> str:
    """What every reviewer of this round reads, as multi_review's ``instructions``: the task
    that the pull request implements, and the findings that a person ignored or deferred in the
    rounds before, which the ledger keeps on the pull request. The first round of a new branch
    has no pull request yet, and so no ledger."""
    pull_request = _told(work)["pull_request"]
    if not pull_request:
        return instructions(task, [])
    plan = multi_review_ci.plan(str(pull_request), AGENT, EFFORT)
    async with GitHub() as github:
        found = await _ledger_comment(github, plan)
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


async def _ledger_comment(github: GitHub, plan: dict[str, Any]) -> dict[str, Any] | None:
    """The ledger: the pull request's first comment that starts with ``LEDGER``."""
    for page in range(1, 11):
        listed = await github.get(
            f"/repos/{plan['repository']}/issues/{plan['number']}/comments",
            per_page=100,
            page=page,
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
    left. The cards come from the round's last review: its unsettled findings, and its unanimous
    ones too when a loop is stuck. ``rounds`` are the rounds of the deep loop."""
    last = rounds[-1]
    review = last["review"]
    stuck = last["state"] != "clean"
    cards = (review["unanimous"] if stuck else []) + review["unsettled"]
    quick = [line for r in rounds for line in r["quick"]]
    counts = {
        "deep_reviews": sum(1 for r in rounds if r["deep"]),
        "quick_reviews": sum(1 for line in quick if line["reviewed"]),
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
        return f"The reviews are clean: no finding of every reviewer is left. {left} {ran}"
    agreed = _count(len(review["unanimous"]), "finding")
    if last["no_fix"]:
        return (
            f"The {tier} review is stuck: the agent committed no fix for its {agreed} of every "
            f"reviewer. Decide on each. {ran}"
        )
    return (
        f"The {tier} review is stuck: its last round still found {agreed} of every reviewer. "
        f"Decide on each. {ran}"
    )


def _count(number: int, one: str, many: str | None = None) -> str:
    return f"{number} {one if number == 1 else many or one + 's'}"


def _decided(brief: dict[str, Any], triage: dict[str, Any]) -> list[dict[str, Any]]:
    """Each card of the triage with the person's decision and note."""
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
    async with GitHub() as github:
        found = await _ledger_comment(github, plan)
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
        repository = plan["repository"]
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
    """The round of the person: the agent's work that it started with, how the reviews ended,
    each finding with the person's decision, and Ready or Rework. On Rework, ``next`` is the
    work that the next round starts with: the fix of the findings marked Fix, each with its
    note, or nothing without one. The output of full_cycle_code_review_round."""
    decided = _decided(brief, triage)
    marked = [f for f in decided if f["decision"] == "fix"]
    following: dict[str, Any] | None = None
    if triage["verdict"] == "rework":
        following = {"kind": "rework" if marked else "none", "pull_request": brief["pull_request"]}
        if marked:
            following["findings"] = marked
    return {
        "pull_request": brief["pull_request"],
        "verdict": triage["verdict"],
        "state": brief["state"],
        "counts": brief["counts"],
        "work": rounds[0]["work"],
        "deep_rounds": [
            {"state": r["state"], "quick": r["quick"], "deep": r["deep"]} for r in rounds
        ],
        # Without the descriptions: the person's loop hands every round to its exit condition.
        "findings": [
            {k: f[k] for k in ("key", "found", "severity", "title", "where", "decision", "note")}
            for f in decided
        ],
        "ledger": recorded,
        "next": following,
    }


# deep_review_round


def gate(rounds: list[dict[str, Any]]) -> str:
    """The case of the round's switch deep: ``clean`` when the quick loop's last review found
    no unanimous finding, ``stuck`` otherwise. The deep review runs after a clean one alone."""
    return "clean" if rounds[-1]["state"] == "clean" else "stuck"


def pull_request_of(rounds: list[dict[str, Any]]) -> str:
    """The pull request's link, as the quick loop's last round holds it: the deep review reads
    it."""
    return str(rounds[-1]["pull_request"])


def deep_outcome(
    quick: list[dict[str, Any]], deep: dict[str, Any] | None, rounds: list[dict[str, Any]]
) -> dict[str, Any]:
    """One round of the deep loop: ``clean``, ``found`` or ``stuck``, with its last review. The
    output of deep_review_round.

    ``deep`` is the deep review, split by ``agreed``, or ``None`` after a stuck quick loop.
    ``found`` is a deep review with a unanimous finding: ``next`` is the fix of those, the work
    that the next round starts with. A stuck round holds the last review that ran, and its
    ``tier``: a quick review of this round, or the deep review of the round before, of
    ``rounds``, when the agent committed no fix for it. ``no_fix`` says so.
    """
    last = quick[-1]
    told = {
        "pull_request": last["pull_request"],
        "work": quick[0]["work"],
        "quick": [_line(q) for q in quick],
    }
    if deep:
        found = bool(deep["unanimous"])
        return {
            **told,
            "state": "found" if found else "clean",
            "tier": "deep",
            "review": _cards(deep),
            "no_fix": False,
            "deep": {"state": "found" if found else "clean", **_counts(deep)},
            "next": _fix_of(deep) if found else None,
        }
    reviewed = [q["review"] for q in quick if q["review"]]
    review, tier = (reviewed[-1], "quick") if reviewed else (rounds[-1]["review"], "deep")
    return {
        **told,
        "state": "stuck",
        "tier": tier,
        "review": review,
        "no_fix": last["state"] == "stuck",
        "deep": None,
        "next": None,
    }


def _line(quick: dict[str, Any]) -> dict[str, Any]:
    """A round of the quick loop in a few words: the agent's work, and what its review found."""
    review = quick["review"]
    return {
        "work": quick["work"]["kind"],
        "pushed": quick["work"]["pushed"],
        "state": quick["state"],
        "reviewed": review is not None,
        **_counts(review or {"unanimous": [], "unsettled": []}),
    }


def _counts(review: dict[str, Any]) -> dict[str, int]:
    return {"unanimous": len(review["unanimous"]), "unsettled": len(review["unsettled"])}


# quick_review_round


def work_kind(work: str) -> str:
    """The case of the round's switch implementer: ``implement``, ``fix`` for a review's
    findings and for a person's rework, or ``none``."""
    kind = str(_told(work)["kind"])
    return "fix" if kind in ("review", "rework") else kind


def implement_deadline(task: str) -> datetime:
    """When the implementation's agent ends: ``MULTI_REVIEW_TASK_MINUTES`` from now."""
    return datetime.now(UTC) + _minutes(TASK_MINUTES, 120)


async def fix_brief(work: str, task: str) -> str:
    """What ``multi-review-fix`` needs, as one string of JSON: the pull request, its branch and
    head as GitHub has them now, the agent and its effort, and the findings to fix. A review's
    fix holds its unanimous findings alone, each with every reviewer's place, detail and fix. A
    person's rework holds the findings marked Fix, each with its note, and the task."""
    told = _told(work)
    plan = multi_review_ci.plan(str(told["pull_request"]), AGENT, EFFORT)
    async with GitHub() as github:
        head = await multi_review_ci.head_of(github, plan)
    brief = {
        "kind": told["kind"],
        "pull_request": plan["pull_request"],
        "repository": plan["repository"],
        "branch": head["branch"],
        "head": head["head"],
        "title": head["title"],
        "agent": plan["agent"],
        "effort": plan["effort"],
        "findings": told["findings"],
    }
    if told["kind"] == "rework":
        brief["task"] = _cut(task.strip(), MOST_TASK_CHARS)
    return json.dumps(brief, ensure_ascii=False)


def fix_pull_request(brief: str) -> str:
    """The link of the pull request that the fix commits to, as its brief names it."""
    return str(json.loads(brief)["pull_request"])


def fix_deadline(brief: str) -> datetime:
    """When the fix's agent ends, from when its brief is ready: ``MULTI_REVIEW_TASK_MINUTES``
    for a person's rework, ``MULTI_REVIEW_FIX_MINUTES`` for a review's findings."""
    rework = json.loads(brief)["kind"] == "rework"
    limit = _minutes(TASK_MINUTES, 120) if rework else _minutes(FIX_MINUTES, 60)
    return datetime.now(UTC) + limit


async def pushed(brief: str, fix: dict[str, Any]) -> dict[str, Any]:
    """The fix, as the pull request holds it: waits until the pull request's head moves past
    the one that the agent started from. A fix with no commit is ``pushed: False``: the agent
    changed nothing, and the pull request stays where it was."""
    told = json.loads(brief)
    result = fix if isinstance(fix, dict) else {}
    response = result.get("response")
    answer: dict[str, Any] = {
        "pushed": False,
        "before": told["head"],
        "after": told["head"],
        "summary": str(response.get("summary", "")) if isinstance(response, dict) else "",
        "usage": result.get("usage"),
        "uncommitted": bool(result.get("uncommitted")),
    }
    if not result.get("pull_requests"):
        return answer
    plan = multi_review_ci.plan(told["pull_request"], told["agent"], told["effort"])
    poll = min(float(os.environ.get(multi_review_ci.POLL) or 30), 10.0)
    ends = time.monotonic() + multi_review_ci.PUSH_SECONDS
    async with GitHub() as github:
        while True:
            head = await multi_review_ci.head_of(github, plan)
            if head["head"] != told["head"]:
                return {**answer, "pushed": True, "after": head["head"]}
            if time.monotonic() > ends:
                raise RuntimeError(
                    f"{plan['pull_request']} is still at {told['head']}: the fix reached no "
                    f"commit of {told['branch']}"
                )
            await asyncio.sleep(poll)


def review_gate(work: str, done: dict[str, Any] | None) -> str:
    """The case of the round's switch reviewers: ``stuck`` when the agent committed no fix for
    a review's findings, ``review`` otherwise. The same code would get the same findings, so a
    stuck round runs no review. A rework with no commit still gets its reviews: the reviewers
    of this round read the person's new decisions."""
    fixed = isinstance(done, dict) and bool(done.get("pushed"))
    return "stuck" if _told(work)["kind"] == "review" and not fixed else "review"


def pull_request(work: str, done: dict[str, Any] | None, work_branch: str) -> str:
    """The link of the round's pull request: the draft that the code worker opened for the
    implementation, or the one that the work names. No pull request fails the run: the agent
    committed nothing."""
    told = _told(work)
    result = done if told["kind"] == "implement" and isinstance(done, dict) else {}
    drafts = result.get("pull_requests")
    if drafts:
        return str(drafts[0]["url"])
    if told["pull_request"]:
        return str(told["pull_request"])
    left = " It left changes without a commit." if result.get("uncommitted") else ""
    raise RuntimeError(f"the agent committed nothing on {work_branch}: no pull request.{left}")


def ci_passed(ci: dict[str, Any]) -> str:
    """The pull request's link, once ci_fix ended: the review reads it, and so runs after CI."""
    return str(ci["pull_request"])


def review_deadline(pull_request: str) -> datetime:
    """When the multi review ends: ``MULTI_REVIEW_REVIEW_MINUTES`` from now."""
    return datetime.now(UTC) + _minutes(REVIEW_MINUTES, 60)


def agreed(review: dict[str, Any]) -> dict[str, Any]:
    """The merged findings of a multi review, split: ``unanimous`` are those that every
    reviewer's findings link to, ``unsettled`` the others. Each holds its reviewers' own
    findings, which the fix's agent reads."""
    total = len(review["reviewers"])
    split: dict[str, list[dict[str, Any]]] = {"unanimous": [], "unsettled": []}
    for group in review["findings"]:
        own = [
            {
                "reviewer": reviewer,
                **{
                    k: review["reviews"][reviewer]["findings"][link["finding"] - 1][k]
                    for k in ("severity", "title", "file", "line", "detail", "fix")
                },
            }
            for reviewer, link in sorted(group["links"].items())
        ]
        places = [f["file"] + (f":{f['line']}" if f["line"] else "") for f in own]
        split["unanimous" if len(own) == total else "unsettled"].append(
            {
                "key": group["key"],
                "found": f"{len(own)}/{total}",
                "severity": group["severity"],
                "title": group["title"],
                "description": group["description"],
                "where": ", ".join(dict.fromkeys(places)),
                "findings": own,
            }
        )
    return {"pull_request": review["pull_request"], "reviewers": review["reviewers"], **split}


def outcome(
    work: str, done: dict[str, Any] | None, review: dict[str, Any] | None
) -> dict[str, Any]:
    """One round of the quick loop: the agent's work, then ``clean``, ``found`` or ``stuck``.
    The output of quick_review_round.

    ``done`` is what the agent's work gave, and ``review`` the quick review, split by
    ``agreed``. ``found`` is a review with a unanimous finding: ``next`` is the fix of those,
    the work of the next round. ``stuck`` is a round whose agent committed no fix for a
    review's findings: it ran no review, and holds none.
    """
    told = _told(work)
    did = _did(str(told["kind"]), done)
    if review is None:
        return {
            "pull_request": told["pull_request"],
            "state": "stuck",
            "review": None,
            "work": did,
            "next": None,
        }
    found = bool(review["unanimous"])
    return {
        "pull_request": review["pull_request"],
        "state": "found" if found else "clean",
        "review": _cards(review),
        "work": did,
        "next": _fix_of(review) if found else None,
    }


def _did(kind: str, done: dict[str, Any] | None) -> dict[str, Any]:
    """The agent's work of a round in a few words: its kind, whether the pull request got a
    commit of it, and the agent's own summary."""
    result = done if isinstance(done, dict) else {}
    if kind == "implement":
        response = result.get("response")
        summary = str(response.get("summary", "")) if isinstance(response, dict) else ""
        commit = bool(result.get("pull_requests"))
    else:
        summary, commit = str(result.get("summary") or ""), bool(result.get("pushed"))
    return {"kind": kind, "pushed": commit, "summary": _cut(summary, MOST_DESCRIPTION_CHARS)}


def _cards(review: dict[str, Any]) -> dict[str, Any]:
    """A review as a round keeps it: its reviewers, and one card per merged finding."""
    return {
        "reviewers": review["reviewers"],
        "unanimous": [_card(g) for g in review["unanimous"]],
        "unsettled": [_card(g) for g in review["unsettled"]],
    }


def _card(group: dict[str, Any]) -> dict[str, Any]:
    """A merged finding as a round keeps it, and as the triage shows it: without its
    reviewers' own findings."""
    return {
        "key": group["key"],
        "found": group["found"],
        "severity": group["severity"],
        "title": group["title"],
        "description": _cut(group["description"], MOST_DESCRIPTION_CHARS),
        "where": group["where"],
    }


def _fix_of(review: dict[str, Any]) -> dict[str, Any]:
    """The work that follows a review with unanimous findings: their fix. Each finding holds
    its reviewers' own findings, which the fix's agent reads, with their long texts cut: a loop
    hands every round's outcome to its exit condition."""
    return {
        "kind": "review",
        "pull_request": review["pull_request"],
        "findings": [
            {
                **_card(group),
                "findings": [
                    {
                        **own,
                        "detail": _cut(str(own["detail"]), MOST_DETAIL_CHARS),
                        "fix": _cut(str(own["fix"]), MOST_DETAIL_CHARS),
                    }
                    for own in group["findings"]
                ],
            }
            for group in review["unanimous"]
        ],
    }
