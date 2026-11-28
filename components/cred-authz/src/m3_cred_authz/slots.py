"""Finds the task token in a request: in `x-task-token`, or where the client writes a credential.

The agent holds a placeholder of the task token. OpenShell swaps the placeholder for the token
where the client itself sent it, and a stock client sends a credential in its own header alone:
git in Basic, Codex as a Bearer token, Claude Code in `x-api-key`.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping

HEADERS = ("x-task-token", "authorization", "x-api-key")
"""The headers that may hold the task token, in the order that they are read.

Envoy sends these three to the check, and no other header of the client's. An answer of the
check sets or removes each of them, so an upstream gets none as the client wrote it.
"""


def task_token(headers: Mapping[str, str]) -> str | None:
    """The task token of a request, from the first of HEADERS that the request carries.

    That header decides alone. A header without a token in it leaves the request without one,
    whatever a later header holds.
    """
    for name in HEADERS:
        value = headers.get(name, "").strip()
        if value:
            return _authorization(value) if name == "authorization" else value
    return None


def _authorization(value: str) -> str | None:
    """The token of an `Authorization` header: after `Bearer` or `token`, or Basic's password."""
    scheme, _, credential = value.partition(" ")
    credential = credential.strip()
    match scheme.lower():
        case "bearer" | "token":
            return credential or None
        case "basic":
            try:
                decoded = base64.b64decode(credential, validate=True).decode()
            except ValueError:
                return None
            # The user's name is the client's own, such as `x-access-token` for git.
            _, _, password = decoded.partition(":")
            return password or None
    return None
