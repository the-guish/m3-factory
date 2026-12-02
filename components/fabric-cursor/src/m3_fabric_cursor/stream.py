"""The CLI's ``stream-json`` lines of one turn, read for what the adapter answers.

Pure: it is handed the parsed lines, so it is tested without the CLI. The format is Cursor's
(https://cursor.com/docs/cli/reference/output-format). The shapes that Cursor does not document
are the ones that CLI 2026.11.22 prints, without ``--stream-partial-output``:

- ``system`` / ``init`` names the chat, as ``session_id``. Every later line names it too.
- ``assistant`` carries one whole message of the model, in ``message.content``.
- ``tool_call`` comes as ``started`` and ``completed``, between the messages.
- ``result`` ends a turn that went well, with the ``usage`` of the turn. Its own ``result``
  joins the text of every message of the turn, with nothing between them. A turn that failed
  ends without a ``result``, or with ``is_error``.

The answer is the agent's last words: the messages after its last tool call. A line of another
type is skipped.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nemo_fabric_adapter_contract import models as contract

BREAK = "\n\n"
"""What parts two messages of the answer."""


def _text_of(message: Any) -> str:
    """The text parts of an ``assistant`` line's message, joined."""
    if not isinstance(message, Mapping):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        str(part.get("text", ""))
        for part in content
        if isinstance(part, Mapping) and part.get("type") == "text"
    )


def _count(usage: Mapping[str, Any], key: str) -> int | None:
    value = usage.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


class Turn:
    """One turn's lines in; its chat, its answer, its usage and its failure out."""

    def __init__(self) -> None:
        self._answer: list[str] = []
        self.chat: str | None = None
        self.result: Mapping[str, Any] | None = None

    def read(self, line: Mapping[str, Any]) -> None:
        chat = line.get("session_id")
        if isinstance(chat, str) and chat:
            self.chat = chat
        kind = line.get("type")
        if kind == "assistant":
            text = _text_of(line.get("message"))
            if text:
                self._answer.append(text)
        elif kind == "tool_call":
            # Words before a tool call are on the way, and not the answer.
            self._answer = []
        elif kind == "result":
            self.result = line

    def answer(self) -> str:
        """The agent's last words, else the result's text."""
        if self._answer:
            return BREAK.join(self._answer)
        said = None if self.result is None else self.result.get("result")
        return said if isinstance(said, str) else ""

    def usage(self) -> contract.AgentUsage | None:
        """The tokens of the turn, as the result counts them, or ``None`` without a count."""
        usage = None if self.result is None else self.result.get("usage")
        if not isinstance(usage, Mapping):
            return None
        counted = contract.AgentUsage(
            input_tokens=_count(usage, "inputTokens"),
            output_tokens=_count(usage, "outputTokens"),
            cached_input_tokens=_count(usage, "cacheReadTokens"),
        )
        return counted if counted.to_mapping() else None

    def failure(self) -> str | None:
        """Why the turn did not end well, or ``None`` when it did."""
        result = self.result
        if result is None:
            return "Cursor's CLI ended without a result"
        if result.get("is_error") or result.get("subtype") not in (None, "success"):
            said = result.get("result")
            if isinstance(said, str) and said:
                return said
            return f"Cursor's CLI ended the turn with {result.get('subtype')!r}"
        if self.chat is None:
            return "Cursor's CLI answered without naming its chat"
        return None
