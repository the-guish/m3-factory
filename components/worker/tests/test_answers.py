"""An agent's answer is one JSON object, with a summary for a code task."""

from __future__ import annotations

import pytest

from m3_worker.answers import AnswerRefusedError, read


def test_an_answer_is_a_json_object() -> None:
    assert read('{"review": "It reads well.", "findings": 0}', summary=False) == {
        "review": "It reads well.",
        "findings": 0,
    }


def test_a_code_tasks_answer_holds_a_summary_and_more() -> None:
    answer = read('{"summary": "I steadied the test.", "Anthropic API": "ok"}', summary=True)
    assert answer == {"summary": "I steadied the test.", "Anthropic API": "ok"}


@pytest.mark.parametrize(
    "text",
    [
        '```json\n{"summary": "Done."}\n```',
        '```\n{"summary": "Done."}\n```',
        '  \n{"summary": "Done."}\n  ',
    ],
)
def test_an_answer_may_come_in_one_fenced_block(text: str) -> None:
    assert read(text, summary=True) == {"summary": "Done."}


def test_an_object_that_the_harness_parsed_is_an_answer() -> None:
    assert read({"summary": "Done."}, summary=True) == {"summary": "Done."}


@pytest.mark.parametrize(
    ("response", "refusal"),
    [
        ("I steadied the test.", 'it is no JSON. It began: "I steadied the test."'),
        ('Done: {"summary": "x"}', 'it is no JSON. It began: "Done: {\\"summary\\": \\"x\\"}"'),
        ("", 'it is no JSON. It began: ""'),
        ('["a list"]', 'it is JSON, and no object. It began: "[\\"a list\\"]"'),
        ('"a text"', 'it is JSON, and no object. It began: "\\"a text\\""'),
        (None, "the harness gave no text"),
    ],
)
def test_an_answer_that_is_no_object_is_refused(response: object, refusal: str) -> None:
    with pytest.raises(AnswerRefusedError) as refused:
        read(response, summary=False)
    assert str(refused.value) == refusal


@pytest.mark.parametrize(
    "text", ['{"review": "x"}', '{"summary": ""}', '{"summary": "  "}', '{"summary": 3}']
)
def test_a_code_tasks_answer_without_a_summary_is_refused(text: str) -> None:
    with pytest.raises(AnswerRefusedError) as refused:
        read(text, summary=True)
    assert str(refused.value) == 'it holds no "summary" with text'
    # A review asks for no summary.
    assert read(text, summary=False)


def test_a_refusal_shows_the_start_of_a_long_answer_alone() -> None:
    with pytest.raises(AnswerRefusedError) as refused:
        read("x" * 500, summary=False)
    assert str(refused.value) == f'it is no JSON. It began: "{"x" * 200}…"'


SCHEMA = {
    "type": "object",
    "properties": {
        "touches_security": {"type": "boolean"},
        "areas": {"type": "array", "items": {"enum": ["authentication", "roles"]}},
    },
    "required": ["touches_security", "areas"],
    "additionalProperties": False,
}


def test_an_answer_that_fits_its_schema_is_taken() -> None:
    answer = read('{"touches_security": true, "areas": ["roles"]}', summary=False, schema=SCHEMA)
    assert answer == {"touches_security": True, "areas": ["roles"]}


@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        ('{"touches_security": "yes", "areas": []}', "touches_security: 'yes' is not of type"),
        ('{"touches_security": true}', "the object: 'areas' is a required property"),
        ('{"touches_security": true, "areas": ["dns"]}', "areas.0: 'dns' is not one of"),
        ('{"touches_security": true, "areas": [], "x": 1}', "Additional properties"),
    ],
)
def test_an_answer_off_its_schema_is_refused_with_where(text: str, refusal: str) -> None:
    with pytest.raises(AnswerRefusedError, match="it does not fit the schema: ") as refused:
        read(text, summary=False, schema=SCHEMA)
    assert refusal in str(refused.value)
