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
- ``M3_FACTORY_WORKER_MAX_CONCURRENCY``: the most tasks the worker runs at once, 1 by default.
  It goes to ``neorc worker start`` as ``--concurrency``, and the runner keeps as many
  workspaces.

The arguments go on to ``neorc worker start``, such as ``--poll-timeout``. ``--concurrency`` is
not one of them: the variable alone sets it, so neorc's worker and the runner agree.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence

from m3_worker.__main__ import max_concurrency
from m3_worker_basic import DEFAULT_CODE_LOCATION
from m3_worker_basic import command as basic_command
from m3_worker_neorc.code_task import CODE_TASK_QUEUE

__all__ = ["DEFAULT_CODE_LOCATION", "command", "main"]


def command(
    environ: Mapping[str, str], arguments: Sequence[str] = ()
) -> tuple[list[str], dict[str, str]]:
    """The command of neorc's worker, and its environment: m3-worker-basic's, on ``m3-code``
    unless ``M3_NEORC_QUEUE`` names another queue, running up to
    ``M3_FACTORY_WORKER_MAX_CONCURRENCY`` tasks at once."""
    if any(a == "--concurrency" or a.startswith("--concurrency=") for a in arguments):
        raise SystemExit(
            "--concurrency: set M3_FACTORY_WORKER_MAX_CONCURRENCY instead, which also sets the "
            "runner's workspaces"
        )
    concurrency = ["--concurrency", str(max_concurrency(environ))]
    return basic_command(environ, [*concurrency, *arguments], queue=CODE_TASK_QUEUE)


def main() -> None:
    argv, env = command(os.environ, sys.argv[1:])
    os.execvpe(argv[0], argv, env)


if __name__ == "__main__":
    main()
