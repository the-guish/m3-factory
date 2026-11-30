"""The handlers of the flow ``acme_word_count``, in the code location of the neorc worker.

neorc runs a function defined in its code location alone. So the handler is here, and hands the
task to the runner of ``runners/acme_runner.py`` by its import path.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from m3_worker_neorc import run_task

RUNNER = "acme_runner:count_words"


async def count_words(run_id: str, text: str, deadline: datetime) -> Any:
    """The one task of the flow ``acme_word_count``: the number of words of a text."""
    return await run_task({"text": text}, run_id=run_id, deadline=deadline, runner=RUNNER)
