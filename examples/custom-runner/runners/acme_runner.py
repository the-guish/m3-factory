"""A runner of one's own: a plain ``async`` function of a task and its deadline.

It counts the words of the task's ``text``. A real one would call an API, run a script, or
start an agent of its own. It is in the image as a module, ``acme_runner``, and the handler of
``neorc-code/acme_tasks.py`` names it by its import path, ``acme_runner:count_words``.
"""

from __future__ import annotations

from datetime import datetime

from m3_core import Outcome, Task


async def count_words(task: Task, deadline: datetime) -> Outcome:
    """The number of words of ``text``. A task without a text ends with an error."""
    text = task.inputs.get("text") if isinstance(task.inputs, dict) else None
    if not isinstance(text, str) or not text.strip():
        return Outcome(error="text: expected a text with a word at least")
    return Outcome(result={"words": len(text.split())})
