"""The worker's process: ``m3-worker``, or ``python -m m3_worker``.

``M3_FACTORY_WORKER_MAX_CONCURRENCY`` holds the most tasks the worker runs in parallel, and
defaults to 1. ``M3_TASK_SOURCE`` names the task source, and defaults to ``http``. ``M3_RUNNER``
names the runner, and defaults to ``fabric-openshell``. The task API and the runner read their
own variables (``api.py``, ``fabric.py``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from collections.abc import Mapping

from m3_core import AccessError, Runner, TaskSource, adapters
from m3_worker.api import M3TaskApi
from m3_worker.loop import Worker

_log = logging.getLogger("m3_worker")


def max_concurrency(environ: Mapping[str, str] = os.environ) -> int:
    value = environ.get("M3_FACTORY_WORKER_MAX_CONCURRENCY") or "1"
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise SystemExit(f"M3_FACTORY_WORKER_MAX_CONCURRENCY={value}: expected 1 or more")
    return number


async def _run() -> None:
    concurrency = max_concurrency()
    # A wrong setting of the runner stops the start, before the worker takes a task.
    runner = adapters.load(Runner)()
    try:
        api = M3TaskApi.from_env()
        try:
            source = adapters.load(TaskSource)(api)
            worker = Worker(source, api, runner, max_concurrency=concurrency)
            loop = asyncio.get_running_loop()
            for stop in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(stop, worker.stop)
            await worker.run()
        finally:
            await api.close()
    finally:
        # The runner's sandbox ends with the worker.
        await runner.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # httpx logs every request at INFO, an idle poll included.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(_run())
    except AccessError as error:
        _log.error("the worker stops: %s", error)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
