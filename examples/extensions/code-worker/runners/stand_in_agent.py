"""``stand-in-agent``: answers a runner's question without an agent, for local runs and tests.

A runner of the deployment's own, in its code worker for every pack: an example of what
code-worker/ adds. It reads the question's schema, as an agent would, and answers in it: here,
sec-triage's schemas and multi-review's.

- sec-triage: a pull request of an odd number touches authentication, and its review blocks; one
  of an even number touches nothing, and its review finds no issue.
- multi-review: every reviewer finds the session token compared in variable time, Haiku as high
  and the others as blocker; Sonnet and Opus also find a missing test. The consolidation groups
  the findings by title, and grades each group by majority vote. The verifier confirms each
  finding that it is given.

SEC_TRIAGE_AGENT=fabric-openshell and MULTI_REVIEW_AGENT=fabric-openshell ask the real agent
instead.

STAND_IN_REVIEW_SECONDS makes each multi-review reviewer take that long, 0 by default: the tests
see then whether the reviews overlap.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections import Counter
from datetime import datetime
from typing import Any

from m3_core import Outcome, Runner, Task


class StandInAgent(Runner):
    async def run(self, task: Task, deadline: datetime) -> Outcome:
        inputs: dict[str, Any] = task.inputs if isinstance(task.inputs, dict) else {}
        schema: dict[str, Any] = inputs.get("answer_schema") or {}
        number = re.search(r"/pull/(\d+)", str(inputs.get("pull_request", "")))
        risky = bool(number) and int(number.group(1)) % 2 == 1 if number else False
        answer: dict[str, Any]
        properties = set(schema.get("properties", {}))
        if properties == {"summary", "findings"}:
            model = str((inputs.get("model") or {}).get("model", ""))
            await asyncio.sleep(float(os.environ.get("STAND_IN_REVIEW_SECONDS") or 0))
            return Outcome(result={"response": _review(model), "usage": None})
        if properties == {"findings"}:
            reviews = _reviews_in(str(inputs.get("prompt", "")))
            return Outcome(result={"response": _consolidation(reviews), "usage": None})
        if properties == {"checks"}:
            checks: list[Any] = [
                {
                    "key": f["key"],
                    "verdict": "confirmed",
                    "reason": f"A stand-in check: {f['title']} is as the reviewers say.",
                }
                for f in _reviews_in(str(inputs.get("prompt", "")))
            ]
            return Outcome(result={"response": {"checks": checks}, "usage": None})
        if "touches_security" in properties:
            answer = {
                "touches_security": risky,
                "areas": ["authentication", "sessions_and_tokens"] if risky else [],
                "reason": (
                    "app/auth/session.py changes how a session token is compared."
                    if risky
                    else "The change edits documentation alone."
                ),
            }
        elif risky:
            answer = {
                "verdict": "block",
                "summary": "The session token is compared with ==, which leaks its length "
                "and prefix through timing.",
                "findings": [
                    {
                        "severity": "high",
                        "file": "app/auth/session.py",
                        "line": 42,
                        "title": "Session token compared in variable time",
                        "detail": "An attacker who can time requests recovers a valid token "
                        "byte by byte, and takes over the session.",
                        "fix": "Compare with hmac.compare_digest.",
                    }
                ],
            }
        else:
            answer = {
                "verdict": "no_issues",
                "summary": "Nothing touches security.",
                "findings": [],
            }
        return Outcome(result={"response": answer, "usage": None})


SEVERITIES = ("blocker", "high", "medium", "low")


def _review(model: str) -> dict[str, Any]:
    """A multi-review reviewer's answer, by its model."""
    findings: list[dict[str, Any]] = [
        {
            "severity": "high" if "haiku" in model else "blocker",
            "title": "Session token compared in variable time",
            "file": "app/auth/session.py",
            "line": 42,
            "detail": "An attacker who can time requests recovers a valid token byte by byte.",
            "fix": "Compare with hmac.compare_digest.",
        }
    ]
    if "haiku" not in model:
        findings.append(
            {
                "severity": "low" if "sonnet" in model else "medium",
                "title": "No test for an expired session",
                "file": "tests/test_session.py",
                "line": None,
                "detail": "Nothing checks that an expired session is refused.",
                "fix": "Add a test that signs in with an expired session.",
            }
        )
    return {"summary": f"A stand-in review, as {model or 'no model'}.", "findings": findings}


def _reviews_in(prompt: str) -> list[dict[str, Any]]:
    """The reviews that multi-review-consolidate's question holds, or the findings of
    multi-review-verify's, in its last JSON block."""
    blocks = re.findall(r"```json\n(.*?)\n```", prompt, re.DOTALL)
    found = json.loads(blocks[-1]) if blocks else []
    return found if isinstance(found, list) else []


def _consolidation(reviews: list[dict[str, Any]]) -> dict[str, Any]:
    """The reviews' findings, grouped by title, each group graded by majority vote."""
    groups: dict[str, dict[str, Any]] = {}
    for review in reviews:
        for finding in review["findings"]:
            group = groups.setdefault(
                finding["title"],
                {"title": finding["title"], "description": finding["detail"], "links": {}},
            )
            group["links"][review["reviewer"]] = {
                "finding": finding["finding"],
                "severity": finding["severity"],
            }
    merged = []
    for group in groups.values():
        votes = Counter(link["severity"] for link in group["links"].values())
        group["severity"] = min(votes, key=lambda s: (-votes[s], SEVERITIES.index(s)))
        merged.append(group)
    merged.sort(key=lambda g: SEVERITIES.index(g["severity"]))
    return {"findings": [{"key": f"G{i}", **g} for i, g in enumerate(merged, start=1)]}
