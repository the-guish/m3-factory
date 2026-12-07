"""The Python tasks of the flows ci_fix and ci_fix_round, on m3-functions: CI, read on GitHub.

ci_fix waits for CI on a pull request, has a code agent fix what fails, and loops until CI
passes; each round is a run of ci_fix_round. These handlers are the parts that need no agent:

- ``plan``: checks the run's inputs, before any wait.
- ``wait_ci``: waits until every check of the pull request's head has ended, and says how CI
  ended: ``passed`` or ``failed``, with what failed and the end of each failed step's log.
- ``verdict``: CI's state, as the name of a case of the round's switch.
- ``brief``: what the fix's runner, ``multi-review-ci-fix`` on the code worker, needs, as one
  string of JSON.
- ``fix_deadline``: when the fix's agent ends, ``MULTI_REVIEW_CI_FIX_MINUTES`` from now.
- ``pushed``: waits until the pull request's head holds the fix.
- ``wait_fixed``: waits for CI on the fix.
- ``round_of``: the round, with its fix: the output of ci_fix_round.
- ``passed``: the exit condition of ci_fix's loop.
- ``report``: the rounds and the fixes, in Markdown: the output of ci_fix.

The checks of DCO sign-offs and of signatures are skipped: the agent's commits carry neither.
``SKIPPED`` holds the rule, by the check's name.

GitHub is read with the functions worker's own client and token, of ``m3_worker_basic.github``:
``M3_GITHUB_TOKEN_FILE``, which every pack's functions share. The token reads the pull request,
its checks and statuses, and its jobs' logs.

The variables of this module:

- ``MULTI_REVIEW_CI_POLL_SECONDS``: the time between two reads of the checks, 30 by default.
- ``MULTI_REVIEW_CI_QUIET_SECONDS``: how long a head may show no check before its round fails,
  600 by default.
- ``MULTI_REVIEW_CI_FIX_MINUTES``: how long a fix's agent works, 60 by default.

The run has no deadline: a round waits as long as CI runs. A fix alone has a time limit, since
the code worker ends each code task at a deadline.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import multi_review_functions

from m3_worker_basic.github import GitHub, GitHubError

AGENTS = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    "codex": ("low", "medium", "high"),
}
"""The agents of a fix by name, each with its efforts. The runner ``multi-review-ci-fix`` holds
the same lists. An agent may also be a row of harness, provider and model, as JSON, which
``multi_review_functions.AGENTS`` checks: full_cycle_code_review's implementer."""

MAX_FIXES = 5
"""The fixes at most, one a round: the ``max_cycles`` of ci_fix's loop."""

SKIPPED = re.compile(
    r"\bdco\b|sign-?offs?\b|signed[- ]off|signature|signed commits?|verified commits?",
    re.IGNORECASE,
)
"""The checks that a round skips, by name: the DCO's sign-offs and the commits' signatures."""

PASSING = frozenset({"success", "neutral", "skipped"})
"""The conclusions of a check run that pass. Every other conclusion fails."""

POLL = "MULTI_REVIEW_CI_POLL_SECONDS"
QUIET = "MULTI_REVIEW_CI_QUIET_SECONDS"
FIX_MINUTES = "MULTI_REVIEW_CI_FIX_MINUTES"

PUSH_SECONDS = 300.0
"""How long ``pushed`` waits for the pull request's head to hold the fix."""

MOST_FAILURES = 6
"""The failed checks whose details a round reads; the rest are named alone."""
LOG_CHARS = 6000
"""The end of a failed step's log that a round keeps."""
SUMMARY_CHARS = 2000
MOST_ANNOTATIONS = 20

_PULL_REQUEST = re.compile(
    r"^https://github\.com/(?P<repository>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/"
    r"(?P<number>[1-9][0-9]*)/?$"
)


def plan(pull_request: str, agent: str, effort: str) -> dict[str, Any]:
    """The run's inputs, checked: the pull request's repository and number, the agent, the
    effort. A wrong input fails the run before any wait.

    ``agent`` is a name of ``AGENTS``, or a row as JSON: ``{"harness": ..., "model_provider":
    ..., "model": ...}``. The plan holds a row as an object, which the runner asks as it is.
    """
    match = _PULL_REQUEST.match(pull_request.strip())
    if match is None:
        raise ValueError(
            f"pull_request: expected a link such as https://github.com/owner/name/pull/7, "
            f"not {pull_request!r}"
        )
    chosen: str | dict[str, str] = agent
    if agent.lstrip().startswith("{"):
        try:
            row = json.loads(agent)
        except json.JSONDecodeError as error:
            raise ValueError(f"agent: expected a name or a JSON row: {error}") from None
        if not isinstance(row, dict):
            raise ValueError(f"agent: expected a row of harness, provider and model: {agent!r}")
        checked = multi_review_functions.agent({**row, "effort": effort}, "agent")
        effort = checked.pop("effort")
        chosen = checked
    elif agent not in AGENTS:
        raise ValueError(f"agent: expected one of {', '.join(AGENTS)}, or a row, not {agent!r}")
    elif effort not in AGENTS[agent]:
        raise ValueError(f"effort: {agent} takes one of {', '.join(AGENTS[agent])}, not {effort!r}")
    return {
        "pull_request": match.group(0).rstrip("/"),
        "repository": match.group("repository"),
        "number": int(match.group("number")),
        "agent": chosen,
        "effort": effort,
    }


async def head_of(github: GitHub, plan: dict[str, Any]) -> dict[str, str]:
    """The pull request's head: its commit, its branch and its title. The pull request is open,
    and its branch is under m3/ in the same repository, since the code worker pushes there."""
    repository, number = plan["repository"], plan["number"]
    found = await github.get(f"/repos/{repository}/pulls/{number}")
    if found.get("state") != "open":
        raise RuntimeError(f"{plan['pull_request']} is {found.get('state')}, not open")
    head = found["head"]
    if (head.get("repo") or {}).get("full_name") != repository:
        raise RuntimeError(
            f"{plan['pull_request']} comes from a fork: the agent pushes to {repository} alone"
        )
    if not str(head["ref"]).startswith("m3/"):
        raise RuntimeError(
            f"{plan['pull_request']} is on {head['ref']}: the code worker pushes to a branch "
            "under m3/ alone"
        )
    return {"head": str(head["sha"]), "branch": str(head["ref"]), "title": str(found["title"])}


def is_skipped(name: str) -> bool:
    return SKIPPED.search(name) is not None


async def checks_of(github: GitHub, repository: str, sha: str) -> list[dict[str, Any]]:
    """Every check of a commit: its check runs, the latest of each name, and its statuses.

    Each holds its ``name``, its ``state`` (``pending``, ``passed`` or ``failed``), its
    ``conclusion`` as GitHub gives it, its ``url``, and what reads its details.
    """
    runs: dict[tuple[str, str], dict[str, Any]] = {}
    for page in range(1, 11):
        found = await github.get(
            f"/repos/{repository}/commits/{sha}/check-runs", per_page=100, page=page
        )
        listed = found.get("check_runs") or []
        for run in listed:
            app = str((run.get("app") or {}).get("slug") or "")
            key = (app, str(run["name"]))
            # A run again of a check is a new check run, with a higher id.
            if key not in runs or int(run["id"]) > int(runs[key]["id"]):
                runs[key] = run
        if len(listed) < 100:
            break
    checks: list[dict[str, Any]] = []
    for (app, name), run in sorted(runs.items(), key=lambda item: item[0][1]):
        conclusion = run.get("conclusion")
        if run.get("status") != "completed":
            state = "pending"
        else:
            state = "passed" if conclusion in PASSING else "failed"
        output = run.get("output") or {}
        checks.append(
            {
                "name": name,
                "state": state,
                "conclusion": conclusion,
                "url": run.get("html_url") or run.get("details_url"),
                "check_run": int(run["id"]),
                # A check run of GitHub Actions has its job's id: its log is the job's.
                "job": int(run["id"]) if app == "github-actions" else None,
                "summary": "\n\n".join(
                    str(part)
                    for part in (output.get("title"), output.get("summary"), output.get("text"))
                    if part
                ),
            }
        )
    combined = await github.get(f"/repos/{repository}/commits/{sha}/status")
    for status in combined.get("statuses") or []:
        given = status.get("state")
        checks.append(
            {
                "name": str(status["context"]),
                "state": {"success": "passed", "pending": "pending"}.get(given, "failed"),
                "conclusion": given,
                "url": status.get("target_url"),
                "check_run": None,
                "job": None,
                "summary": str(status.get("description") or ""),
            }
        )
    return checks


async def failure_of(github: GitHub, repository: str, check: dict[str, Any]) -> dict[str, Any]:
    """A failed check, with what the agent reads of it: its summary, its annotations, and the
    end of its failed step's log."""
    failure: dict[str, Any] = {
        "name": check["name"],
        "conclusion": check["conclusion"],
        "url": check["url"],
        "summary": _cut(check["summary"], SUMMARY_CHARS),
        "annotations": [],
        "log": None,
    }
    if check["check_run"] is not None:
        try:
            found = await github.get(
                f"/repos/{repository}/check-runs/{check['check_run']}/annotations",
                per_page=MOST_ANNOTATIONS,
            )
            failure["annotations"] = [
                {
                    "path": a.get("path"),
                    "line": a.get("start_line"),
                    "level": a.get("annotation_level"),
                    "message": _cut(str(a.get("message") or ""), 500),
                }
                for a in found[:MOST_ANNOTATIONS]
            ]
        except (GitHubError, httpx.HTTPError):
            pass
    if check["job"] is not None:
        try:
            log = await github.text(f"/repos/{repository}/actions/jobs/{check['job']}/logs")
            failure["log"] = _tail(_failed_step(log), LOG_CHARS)
        except (GitHubError, httpx.HTTPError) as error:
            failure["log"] = f"(the log could not be read: {error})"
    return failure


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1] + "…"


_STEP_FAILED = "##[error]Process completed with exit code"


def _failed_step(log: str) -> str:
    """A job's log up to the end of its failed step, where the failure is.

    GitHub ends a failed step with the line ``##[error]Process completed with exit code N.``.
    The job's cleanup and its services' logs come after it, and can be longer than the end that
    a round keeps. A log without that line ends at its last error line, or is whole."""
    lines = log.splitlines(keepends=True)
    errors = [i for i, line in enumerate(lines) if "##[error]" in line]
    if not errors:
        return log
    end = next((i for i in errors if _STEP_FAILED in lines[i]), errors[-1])
    return "".join(lines[: end + 1])


def _tail(text: str, most: int) -> str:
    """The end of a log, from the start of a line."""
    if len(text) <= most:
        return text
    end = text[-most:]
    return "…" + end[end.find("\n") + 1 :] if "\n" in end else "…" + end


def _number(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        raise ValueError(f"{name}: expected a number") from None


async def wait_ci(plan: dict[str, Any]) -> dict[str, Any]:
    """One round: waits until every check of the pull request's head has ended, and says how
    CI ended on it.

    A new head starts the wait again. The skipped checks count for nothing. A head that shows
    no other check for ``MULTI_REVIEW_CI_QUIET_SECONDS`` fails the round, as a CI that never
    started.
    """
    poll, quiet = _number(POLL, 30), _number(QUIET, 600)
    repository = plan["repository"]
    async with GitHub() as github:
        seen: str | None = None
        since = time.monotonic()
        while True:
            head = await head_of(github, plan)
            if head["head"] != seen:
                seen, since = head["head"], time.monotonic()
            checks = await checks_of(github, repository, head["head"])
            kept = [c for c in checks if not is_skipped(c["name"])]
            skipped = sorted({c["name"] for c in checks if is_skipped(c["name"])})
            if kept and all(c["state"] != "pending" for c in kept):
                failed = [c for c in kept if c["state"] == "failed"]
                return {
                    "pull_request": plan["pull_request"],
                    "repository": repository,
                    **head,
                    "state": "failed" if failed else "passed",
                    "checks": [
                        {k: c[k] for k in ("name", "state", "conclusion", "url")} for c in kept
                    ],
                    "skipped": skipped,
                    "failures": [
                        await failure_of(github, repository, check)
                        for check in failed[:MOST_FAILURES]
                    ],
                    "more_failures": [c["name"] for c in failed[MOST_FAILURES:]],
                }
            if not kept and time.monotonic() - since > quiet:
                raise RuntimeError(
                    f"no CI check started on {head['head']} in {quiet:.0f} seconds"
                    + (f", but the skipped {', '.join(skipped)}" if skipped else "")
                )
            await asyncio.sleep(poll)


def verdict(ci: dict[str, Any]) -> str:
    """CI's state, ``passed`` or ``failed``: a case of the round's switch fix."""
    return str(ci["state"])


def _failed(ci: dict[str, Any]) -> list[str]:
    return [f["name"] for f in ci["failures"]] + list(ci["more_failures"])


def brief(plan: dict[str, Any], ci: dict[str, Any]) -> str:
    """What ``multi-review-ci-fix`` needs to fix this round's failures, as one string of JSON:
    the fix's task takes it as its ``prompt``."""
    return json.dumps(
        {
            "pull_request": plan["pull_request"],
            "repository": plan["repository"],
            "branch": ci["branch"],
            "head": ci["head"],
            "title": ci["title"],
            "agent": plan["agent"],
            "effort": plan["effort"],
            "failures": ci["failures"],
            "more_failures": ci["more_failures"],
        },
        ensure_ascii=False,
    )


def fix_deadline(brief: str) -> datetime:
    """When the fix's agent ends: ``MULTI_REVIEW_CI_FIX_MINUTES`` after its brief is ready."""
    return datetime.now(UTC) + timedelta(minutes=_number(FIX_MINUTES, 60))


async def pushed(plan: dict[str, Any], ci: dict[str, Any], fix: dict[str, Any]) -> dict[str, Any]:
    """Waits until the pull request's head moves past the failed one, and records the fix."""
    poll = min(_number(POLL, 30), 10.0)
    ends = time.monotonic() + PUSH_SECONDS
    async with GitHub() as github:
        while True:
            head = await head_of(github, plan)
            if head["head"] != ci["head"]:
                break
            if time.monotonic() > ends:
                raise RuntimeError(
                    f"{plan['pull_request']} is still at {ci['head']}: the fix reached no "
                    f"commit of {ci['branch']}"
                )
            await asyncio.sleep(poll)
    response = fix.get("response")
    return {
        "before": ci["head"],
        "after": head["head"],
        "fixed": _failed(ci),
        "summary": str(response.get("summary", "")) if isinstance(response, dict) else "",
        "usage": fix.get("usage"),
    }


async def wait_fixed(plan: dict[str, Any], pushed: dict[str, Any]) -> dict[str, Any]:
    """The fix, with CI on it: ``wait_ci`` once the pull request's head holds the fix."""
    return {**pushed, "ci": await wait_ci(plan)}


def round_of(ci: dict[str, Any], fix: dict[str, Any] | None) -> dict[str, Any]:
    """The round: CI on the head it found, and the fix with CI on it, or ``None`` when CI
    passed. ``state`` and ``head`` are the round's last: the fix's when there is one. The
    output of the sub-flow ci_fix_round."""
    last = fix["ci"] if fix else ci
    return {
        "pull_request": ci["pull_request"],
        "state": last["state"],
        "head": last["head"],
        "ci": _brief_ci(ci),
        "fix": {**fix, "ci": _brief_ci(fix["ci"])} if fix else None,
        # What still fails, which the loop's exit condition names.
        "failed": _failed(last),
    }


def _brief_ci(ci: dict[str, Any]) -> dict[str, Any]:
    return {k: ci[k] for k in ("head", "state", "checks", "skipped")}


def passed(rounds: list[dict[str, Any]], count: int) -> bool:
    """The exit condition of ci_fix's loop: CI passed in the last round so far. CI that still
    fails after the last fix fails the run, with what fails."""
    last = rounds[-1]
    if last["state"] == "passed":
        return True
    if int(count) >= MAX_FIXES:
        raise RuntimeError(
            f"CI still fails on {last['head']} after {int(count)} fixes: "
            + (", ".join(last["failed"]) or "?")
        )
    return False


def report(rounds: list[dict[str, Any]]) -> dict[str, Any]:
    """The output of ci_fix: each round of CI with its fix, and the same in Markdown."""
    last = rounds[-1]
    fixes = [r["fix"] for r in rounds if r["fix"]]
    lines = [
        f"## CI fix of {last['pull_request']}",
        "",
        f"CI passed on `{last['head'][:12]}` after {len(fixes)} "
        f"{'fix' if len(fixes) == 1 else 'fixes'}.",
        "",
        "| round | head | CI | failed checks | fixed in | CI on the fix |",
        "|---|---|---|---|---|---|",
    ]
    for number, r in enumerate(rounds, start=1):
        ci, fix = r["ci"], r["fix"]
        failed = ", ".join(c["name"] for c in ci["checks"] if c["state"] == "failed")
        after = f"`{fix['after'][:12]}` | {fix['ci']['state']}" if fix else " | "
        lines.append(f"| {number} | `{ci['head'][:12]}` | {ci['state']} | {failed} | {after} |")
    if last["ci"]["skipped"]:
        lines += ["", "Skipped: " + ", ".join(last["ci"]["skipped"]) + "."]
    for number, r in enumerate(rounds, start=1):
        if r["fix"]:
            summary = r["fix"]["summary"] or "(no summary)"
            lines += ["", f"### The fix of round {number}", "", summary]
    return {
        "pull_request": last["pull_request"],
        "state": "passed",
        "head": last["head"],
        "rounds": rounds,
        "report": "\n".join(lines) + "\n",
    }
