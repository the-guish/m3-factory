"""Refresh the ChatGPT sign-in of a Codex home, and print what .env takes of it.

    refresh.py CODEX_HOME [DAYS]

The access token is refreshed when it ends within DAYS, 3 by default. The refresh is Codex's own:
the token endpoint of auth.openai.com, with Codex's client id. The new tokens replace the old ones
in auth.json, as Codex writes them, so a Codex of that home goes on with them.

Prints M3_CHATGPT_ACCESS_TOKEN, M3_CHATGPT_ACCOUNT_ID and M3_CHATGPT_PLAN as lines of .env, for
chatgpt.sh. Says what it did on stderr, with no token.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

TOKEN_URL = "https://auth.openai.com/oauth/token"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
AUTH_CLAIM = "https://api.openai.com/auth"


def claims(jwt: str) -> dict[str, Any]:
    """A JWT's claims, read without its signature: the issuer's own token, as Codex reads it."""
    parts = jwt.split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        read = json.loads(base64.urlsafe_b64decode(payload))
    except ValueError:
        return {}
    return read if isinstance(read, dict) else {}


def refreshed(refresh_token: str) -> dict[str, Any]:
    body = json.dumps(
        {"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": refresh_token}
    ).encode()
    request = urllib.request.Request(
        TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "m3-factory"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            answer = json.loads(response.read())
    except urllib.error.HTTPError as error:
        # The error's code alone: its body could repeat what it was sent.
        try:
            code = json.loads(error.read()).get("error")
        except ValueError:
            code = None
        sys.exit(
            f"auth.openai.com refused the refresh: HTTP {error.code} {code or ''}. "
            "Sign in again: ./chatgpt.sh login"
        )
    if not isinstance(answer, dict) or not answer.get("access_token"):
        sys.exit("auth.openai.com answered no access token")
    return answer


def write(path: str, auth: dict[str, Any]) -> None:
    """Write the whole file at once, readable by its owner alone."""
    handle, written = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".auth.json.")
    with os.fdopen(handle, "w") as file:
        json.dump(auth, file, indent=2)
    os.replace(written, path)


def main() -> None:
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: refresh.py CODEX_HOME [DAYS]")
    path = os.path.join(sys.argv[1], "auth.json")
    days = float(sys.argv[2]) if len(sys.argv) == 3 else 3.0
    try:
        with open(path) as file:
            auth = json.load(file)
    except FileNotFoundError:
        sys.exit(f"{path} is missing: sign in first, with ./chatgpt.sh login")
    tokens = auth.get("tokens") or {}
    if auth.get("auth_mode") != "chatgpt" or not tokens.get("access_token"):
        sys.exit(f"{path} holds no sign-in to ChatGPT: sign in with ./chatgpt.sh login")
    left = (claims(tokens["access_token"]).get("exp") or 0) - time.time()
    if left < days * 86400:
        answer = refreshed(tokens["refresh_token"])
        for name in ("id_token", "access_token", "refresh_token"):
            if answer.get(name):
                tokens[name] = answer[name]
        auth["tokens"] = tokens
        auth["last_refresh"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        write(path, auth)
        left = (claims(tokens["access_token"]).get("exp") or 0) - time.time()
        print(f"Refreshed the access token: it ends in {left / 86400:.1f} days.", file=sys.stderr)
    else:
        print(f"The access token ends in {left / 86400:.1f} days: no refresh.", file=sys.stderr)
    said = {
        **claims(tokens["access_token"]).get(AUTH_CLAIM, {}),
        **claims(tokens["id_token"]).get(AUTH_CLAIM, {}),
    }
    account = tokens.get("account_id") or said.get("chatgpt_account_id")
    plan = said.get("chatgpt_plan_type")
    if not account or not plan:
        sys.exit(f"{path} names no ChatGPT account or plan")
    print(f"M3_CHATGPT_ACCESS_TOKEN={tokens['access_token']}")
    print(f"M3_CHATGPT_ACCOUNT_ID={account}")
    print(f"M3_CHATGPT_PLAN={plan}")


if __name__ == "__main__":
    main()
