"""``stand-in-agent``: answers a runner's question without an agent, for local runs and tests.

A runner of the deployment's own, in its code worker for every pack: an example of what
code-worker/ adds. It reads the question's schema, as an agent would, and answers in it: here,
sec-triage's schemas. A pull request of an odd number touches authentication, and its review
blocks; one of an even number touches nothing, and its review finds no issue.
SEC_TRIAGE_AGENT=fabric-openshell asks the real agent instead.
"""

from __future__ import annotations

import re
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
        if "touches_security" in schema.get("properties", {}):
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
