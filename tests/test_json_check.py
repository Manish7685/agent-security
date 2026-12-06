"""The shared strict-JSON check and its two consumers (cache key, contracts) behave the same."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from agent_harness.contracts.v1 import FooterEvent, ToolCallEvent
from agent_harness.json_check import check_json
from agent_harness.llm.cache_key import cache_key
from contract_samples import footer, tool_call

NON_FINITE = [float("nan"), float("inf"), float("-inf")]


def nestings(value: Any) -> list[Any]:
    return [value, [value], {"a": value}, {"a": [1, {"b": [value]}]}]


@pytest.mark.parametrize("bad", NON_FINITE)
def test_non_finite_values_are_rejected_at_any_depth_by_both_consumers(bad: float) -> None:
    for value in nestings(bad):
        with pytest.raises(ValueError, match="non-finite float is not valid JSON"):
            check_json(value, "value")
        with pytest.raises(ValueError, match="non-finite float is not valid JSON"):
            cache_key("t", 1, {"x": value})
        with pytest.raises(ValidationError, match="finite"):
            ToolCallEvent.model_validate(tool_call(arguments={"x": value}))
        with pytest.raises(ValidationError, match="finite"):
            FooterEvent.model_validate(footer(state_diff={"d": value}))


def test_messages_name_the_location_under_the_given_root() -> None:
    with pytest.raises(ValueError, match=r"^request\['a'\]\[1\]: non-finite"):
        check_json({"a": [0, float("nan")]}, "request")
    with pytest.raises(ValueError, match=r"^value\[0\]: non-finite"):
        check_json([float("inf")], "value")


def test_finite_values_pass_unchanged() -> None:
    value = {"f": 1.5, "big": 1e300, "z": -0.0, "s": "é", "n": None, "b": True, "l": [2**70]}
    before = json.dumps(value, sort_keys=True)
    check_json(value, "value")
    assert json.dumps(value, sort_keys=True) == before
    event = ToolCallEvent.model_validate(tool_call(arguments=value))
    assert json.loads(event.model_dump_json())["arguments"] == value


@pytest.mark.parametrize(
    ("value", "error", "match"),
    [
        ({1: "x"}, TypeError, "keys must be strings, not int"),
        ({"a": {1, 2}}, TypeError, "set is not a JSON value"),
        ((1, 2), TypeError, "tuple is not a JSON value"),
    ],
)
def test_type_errors_are_unchanged(value: Any, error: type[Exception], match: str) -> None:
    with pytest.raises(error, match=match):
        check_json(value, "value")


def test_circular_reference_is_rejected() -> None:
    loop: list[Any] = []
    loop.append(loop)
    with pytest.raises(ValueError, match="circular reference"):
        check_json(loop, "value")


# Computed with cache_key.py at commit 11bca5a, before the check moved to json_check.py.
PINNED = [
    (
        "dev-01",
        1,
        {
            "model": "gemini-3.1-flash-lite",
            "contents": [{"role": "user", "text": "café"}],
            "config": {"seed": 422078233, "temperature": None},
        },
        "877f6efb4b5f3510c2e96cd08aca6002ca87b898df1c55aa459bc221b93f3b6e",
    ),
    (
        "test-15",
        3,
        {
            "model": "m",
            "config": {"tools": [{"name": "read"}, {"name": "send"}], "n": 1.5, "flag": True},
        },
        "9815df347318012dc6e8041c668667b16a2fc382d73dc148217d16620bbeb569",
    ),
    (
        "t01",
        4,
        {"z": [1, 2, {"b": -0.0, "a": 1e300}], "a": "\u2028\U0001f642"},
        "f3bc7618079be77395a7d9558540e107b33b78953cf78b39c3ee1d6fd95c1f9c",
    ),
]


@pytest.mark.parametrize(("task_id", "trial", "req", "expected"), PINNED)
def test_cache_key_outputs_are_identical_to_before_the_move(
    task_id: str, trial: int, req: dict[str, Any], expected: str
) -> None:
    assert cache_key(task_id, trial, req).request_hash == expected
