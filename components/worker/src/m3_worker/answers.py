"""An agent's answer, as the worker takes it: one JSON object.

A code task's answer holds a ``summary``, which becomes the description of its draft pull
requests. The worker asks the agent once more for an answer that it refuses
(docs/architecture/components.md, "The answers").
"""

from __future__ import annotations

import json
from typing import Any

from jsonschema import Draft202012Validator

CODE_ANSWER = (
    "Answer with one JSON object, and nothing else. "
    'Its "summary" holds what you did, as text: '
    "the description of the draft pull requests. The object may hold more fields."
)
"""What a code task asks of its agent's answer."""

REVIEW_ANSWER = (
    'Answer with one JSON object, and nothing else. Its "review" holds the review, as text.'
)
"""What a review task asks of its agent's answer."""

MAX_ERRORS = 5
"""The most ways an answer misses its schema that a refusal names."""


def structured_answer(schema: dict[str, Any]) -> str:
    """What a task with a schema asks of its agent's answer."""
    return (
        "Answer with one JSON object, and nothing else, that this JSON Schema accepts:\n\n"
        f"{json.dumps(schema, indent=2, sort_keys=True)}"
    )


_FENCE = "```"
_SHOWN = 200
"""How much of a refused answer its error shows."""


class AnswerRefusedError(Exception):
    """The agent's answer is not what the task takes. The message says what is wrong."""


def read(
    response: object, *, summary: bool, schema: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The JSON object that the agent answered.

    ``summary`` asks for a ``summary`` in it, as a code task does, and ``schema`` for an object
    that the JSON Schema accepts. An answer that is no such object raises
    ``AnswerRefusedError``.
    """
    if isinstance(response, dict):
        answer = response
    elif isinstance(response, str):
        try:
            answer = json.loads(_unfenced(response))
        except ValueError:
            raise AnswerRefusedError(f"it is no JSON. It began: {_start(response)}") from None
        if not isinstance(answer, dict):
            raise AnswerRefusedError(
                f"it is JSON, and no object. It began: {_start(response)}"
            ) from None
    else:
        raise AnswerRefusedError("the harness gave no text")
    if summary and not (isinstance(answer.get("summary"), str) and answer["summary"].strip()):
        raise AnswerRefusedError('it holds no "summary" with text')
    if schema is not None:
        missed = sorted(
            Draft202012Validator(schema).iter_errors(answer), key=lambda e: list(e.absolute_path)
        )
        if missed:
            said = "; ".join(
                f"{'.'.join(str(p) for p in error.absolute_path) or 'the object'}: "
                f"{error.message[:_SHOWN]}"
                for error in missed[:MAX_ERRORS]
            )
            raise AnswerRefusedError(f"it does not fit the schema: {said}")
    return answer


def _unfenced(text: str) -> str:
    """The text inside one fenced block, when the whole answer is such a block."""
    text = text.strip()
    if not (text.startswith(_FENCE) and text.endswith(_FENCE) and "\n" in text):
        return text
    # The opening line names a language, such as ```json.
    return text[text.index("\n") + 1 : -len(_FENCE)]


def _start(text: str) -> str:
    start = text.strip()[:_SHOWN]
    return json.dumps(start if len(text.strip()) <= _SHOWN else start + "…", ensure_ascii=False)
