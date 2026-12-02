"""The reading of the CLI's lines, without the CLI."""

from __future__ import annotations

from typing import Any

from m3_fabric_cursor.stream import Turn

CHAT = "6b0d4c1e-0000-4000-8000-000000000001"


def said(text: str) -> dict[str, Any]:
    message = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "message": message, "session_id": CHAT}


def read(*lines: dict[str, Any]) -> Turn:
    turn = Turn()
    for line in lines:
        turn.read(line)
    return turn


INIT = {"type": "system", "subtype": "init", "session_id": CHAT}
TOOL = {"type": "tool_call", "subtype": "started", "call_id": "c1", "tool_call": {}}
DONE = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "ab",
    "session_id": CHAT,
}


def test_the_messages_after_the_last_tool_call_are_the_answer() -> None:
    turn = read(INIT, said("before"), TOOL, said("one"), said("two"), DONE)
    assert turn.answer() == "one\n\ntwo"
    assert turn.chat == CHAT
    assert turn.failure() is None


def test_a_turn_without_messages_answers_with_the_results_text() -> None:
    assert read(INIT, DONE).answer() == "ab"


def test_a_turn_without_a_count_has_no_usage() -> None:
    assert read(INIT, DONE).usage() is None


def test_a_turn_without_a_result_failed() -> None:
    assert read(INIT, said("half")).failure() == "Cursor's CLI ended without a result"


def test_a_result_with_an_error_says_it() -> None:
    error = {"type": "result", "subtype": "error", "is_error": True, "result": "quota"}
    assert read(INIT, error).failure() == "quota"
    assert read(INIT, {**error, "result": ""}).failure() == (
        "Cursor's CLI ended the turn with 'error'"
    )


def test_a_result_without_a_chat_failed() -> None:
    done = {key: value for key, value in DONE.items() if key != "session_id"}
    assert read(done).failure() == "Cursor's CLI answered without naming its chat"
