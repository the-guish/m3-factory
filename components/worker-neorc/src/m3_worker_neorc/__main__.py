"""``m3-worker-neorc``: neorc's worker, on the queue of m3-factory's code tasks.

It runs ``neorc worker start`` with the code location of m3-factory's handlers, and neorc's
worker then keeps the leases, the heartbeats and the startup checks. The variables:

- ``NEORC_MANAGER_ADDRESS``: the address of neorc's manager, as neorc reads it.
- ``M3_NEORC_TOKEN_FILE``: a file with the secret of the worker's neorc caller. The caller's
  role holds ``neorc/queues/m3-code:work``. ``NEORC_API_TOKEN`` holds the secret itself instead.
- ``M3_NEORC_CODE_LOCATION``: the folder of the handlers, ``neorc-code/`` of the image by
  default.
- ``M3_NEORC_QUEUE``: the queue, ``m3-code`` by default.
- ``M3_RUNNER``, and the runner's own variables: the runner each task is handed to
  (``m3_worker_neorc.code_task``).

The arguments go on to ``neorc worker start``, such as ``--poll-timeout``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from m3_worker_neorc.code_task import CODE_TASK_QUEUE

DEFAULT_CODE_LOCATION = "/app/neorc-code"


def command(
    environ: Mapping[str, str], arguments: Sequence[str] = ()
) -> tuple[list[str], dict[str, str]]:
    """The command of neorc's worker, and its environment."""
    env = dict(environ)
    token_file = env.get("M3_NEORC_TOKEN_FILE")
    if token_file:
        try:
            token = Path(token_file).read_text().strip()
        except OSError as error:
            raise SystemExit(f"M3_NEORC_TOKEN_FILE={token_file}: {error.strerror}") from None
        if not token:
            raise SystemExit(f"M3_NEORC_TOKEN_FILE={token_file}: the file is empty")
        env["NEORC_API_TOKEN"] = token
    if not env.get("NEORC_API_TOKEN"):
        raise SystemExit("M3_NEORC_TOKEN_FILE names no file with the worker's neorc token")
    if not env.get("NEORC_MANAGER_ADDRESS"):
        raise SystemExit("NEORC_MANAGER_ADDRESS holds no address of neorc's manager")
    argv = [
        "neorc",
        "worker",
        "start",
        "--code-location",
        env.get("M3_NEORC_CODE_LOCATION") or DEFAULT_CODE_LOCATION,
        "--queue",
        env.get("M3_NEORC_QUEUE") or CODE_TASK_QUEUE,
        *arguments,
    ]
    return argv, env


def main() -> None:
    argv, env = command(os.environ, sys.argv[1:])
    os.execvpe(argv[0], argv, env)


if __name__ == "__main__":
    main()
