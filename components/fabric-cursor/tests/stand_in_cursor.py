"""A stand-in for Cursor's CLI, ``cursor-agent``, in print mode with ``stream-json``.

It prints the lines that CLI 2026.11.22 prints (``m3_fabric_cursor.stream``), keeps a chat as the
CLI does, under ``~/.cursor/chats/<the workspace's MD5>/<chat>``. It appends its command line, its
token, whether it has a key, and its credential store to the file that ``STAND_IN_LOG`` names.
The prompt picks what it does:

- ``fail``: says why on its standard error, with its token, and ends with 1 and no result;
- ``hang``: starts a command that outlives it, names its chat, and never answers;
- anything else: a few words, a tool call, then its answer, ``{"summary": "<the prompt>"}``.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path


def say(line: dict[str, object]) -> None:
    print(json.dumps(line), flush=True)


def main(argv: list[str]) -> int:
    workspace = argv[argv.index("--workspace") + 1]
    resumed = next((a.split("=", 1)[1] for a in argv if a.startswith("--resume=")), None)
    prompt = argv[-1]
    token = os.environ.get("CURSOR_AUTH_TOKEN", "")
    seen = {
        "argv": argv,
        "token": token,
        "key": "CURSOR_API_KEY" in os.environ,
        "store": os.environ.get("AGENT_CLI_CREDENTIAL_STORE"),
        "cwd": os.getcwd(),
    }
    with Path(os.environ["STAND_IN_LOG"]).open("a") as log:
        log.write(json.dumps(seen) + "\n")
    if prompt == "fail":
        print(f"\x1b[31mError: the token {token} is not valid\x1b[0m", file=sys.stderr)
        return 1
    chat = resumed or str(uuid.uuid4())
    digest = hashlib.md5(workspace.encode()).hexdigest()
    (Path.home() / ".cursor" / "chats" / digest / chat).mkdir(parents=True, exist_ok=True)
    say({"type": "system", "subtype": "init", "session_id": chat, "model": "Auto"})
    if prompt == "hang":
        # A command of the agent's, which the end of the invocation ends too.
        child = subprocess.Popen(["sleep", "300"])
        Path(os.environ["STAND_IN_LOG"] + ".child").write_text(str(child.pid))
        time.sleep(300)
        return 0
    message = {"role": "assistant", "content": [{"type": "text", "text": "Looking."}]}
    say({"type": "assistant", "message": message, "session_id": chat})
    call = {"readToolCall": {"args": {"path": "README.md"}}}
    for subtype in ("started", "completed"):
        say({"type": "tool_call", "subtype": subtype, "call_id": "c1", "tool_call": call})
    answer = json.dumps({"summary": prompt})
    message = {"role": "assistant", "content": [{"type": "text", "text": answer}]}
    say({"type": "assistant", "message": message, "session_id": chat})
    usage = {"inputTokens": 120, "outputTokens": 30, "cacheReadTokens": 80, "cacheWriteTokens": 0}
    say(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "Looking." + answer,
            "session_id": chat,
            "usage": usage,
        }
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
