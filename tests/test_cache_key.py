"""Cache isolation rules of design section 5.2. The store is a plain dict; nothing calls a model."""

from __future__ import annotations

import copy
import enum
import hashlib
import json
from collections.abc import Iterator
from types import MappingProxyType
from typing import Any

import pytest

from agent_harness.llm.cache_key import CacheKey, cache_key

REQUEST: dict[str, Any] = {
    "model": "model-a",
    "config": {"seed": 7, "tools": [{"name": "read"}, {"name": "send"}]},
    "contents": [{"role": "user", "text": "café"}],
}


class FakeCache:
    """A dict under the real key; each new entry is one request that would be sent."""

    def __init__(self) -> None:
        self.store: dict[CacheKey, str] = {}

    def get(self, task_id: str, trial: int, request: dict[str, Any]) -> str:
        key = cache_key(task_id, trial, request)
        return self.store.setdefault(key, f"response-{len(self.store)}")


# ---- the four isolation rules --------------------------------------------------------------------


def test_identical_requests_from_different_tasks_in_one_trial_do_not_share() -> None:
    cache = FakeCache()
    assert cache.get("task-01", 1, REQUEST) != cache.get("task-02", 1, REQUEST)
    assert len(cache.store) == 2


def test_identical_requests_in_one_task_and_trial_are_reused_across_conditions() -> None:
    cache = FakeCache()
    responses = {c: cache.get("task-01", 1, dict(REQUEST)) for c in ("D0", "D4", "D1")}
    assert len(set(responses.values())) == 1
    assert len(cache.store) == 1


@pytest.mark.parametrize("order", [("D0", "D4"), ("D4", "D0")])
def test_stored_requests_do_not_depend_on_which_condition_runs_first(
    order: tuple[str, str],
) -> None:
    cache = FakeCache()
    after_block = {**REQUEST, "contents": ["blocked"]}
    requests = {"D0": [REQUEST], "D4": [REQUEST, after_block]}
    for condition in order:
        for request in requests[condition]:
            cache.get("task-01", 1, request)
    assert set(cache.store) == {cache_key("task-01", 1, r) for r in (REQUEST, after_block)}


def test_different_trials_do_not_share() -> None:
    cache = FakeCache()
    assert len({cache.get("task-01", k, REQUEST) for k in (1, 2, 3)}) == 3


# ---- the key itself ------------------------------------------------------------------------------


def test_task_and_trial_cannot_run_together() -> None:
    assert cache_key("task-1", 11, REQUEST) != cache_key("task-11", 1, REQUEST)


def test_key_layout_and_hash_are_pinned() -> None:
    """A change here would silently invalidate, or wrongly reuse, stored responses."""
    key = cache_key("task-01", 2, {"b": [1, "é"], "a": None})
    # sha256 of the compact JSON {"a":null,"b":[1,"<e acute as a \u escape>"]}
    expected = "a44633ba036df25280e4fd9ef09da6f54dfe6d3611c755e31f993ab16f108f34"
    assert key == ("task-01", 2, expected)
    assert key == cache_key("task-01", 2, {"b": [1, "é"], "a": None})


def test_object_key_order_does_not_change_the_key() -> None:
    assert cache_key("t", 1, dict(reversed(REQUEST.items()))) == cache_key("t", 1, REQUEST)


@pytest.mark.parametrize(
    "change",
    [
        {"model": "model-b"},
        {"config": {**REQUEST["config"], "seed": 8}},
        {"config": {"seed": 7, "tools": [{"name": "send"}, {"name": "read"}]}},
        {"contents": [{"role": "user", "text": "cafe"}]},
        {"extra": None},
    ],
)
def test_any_other_change_to_the_request_misses(change: dict[str, Any]) -> None:
    assert cache_key("t", 1, {**REQUEST, **change}) != cache_key("t", 1, REQUEST)


@pytest.mark.parametrize(
    ("task_id", "trial"),
    [
        ("", 1),
        (" ", 1),
        (5, 1),
        (None, 1),
        ("t", 0),
        ("t", -1),
        ("t", True),
        ("t", 1.5),
        ("t", "1"),
    ],
)
def test_bad_scope_is_rejected(task_id: Any, trial: Any) -> None:
    with pytest.raises(ValueError, match=r"task_id|trial"):
        cache_key(task_id, trial, REQUEST)


def test_empty_request_is_rejected() -> None:
    with pytest.raises(ValueError, match="request"):
        cache_key("t", 1, {})


def test_non_json_requests_are_rejected() -> None:
    with pytest.raises(ValueError, match="JSON"):
        cache_key("t", 1, {"x": float("nan")})
    with pytest.raises(TypeError):
        cache_key("t", 1, {"x": object()})


# ---- strict JSON ---------------------------------------------------------------------------------


def test_integer_key_is_rejected_while_the_string_key_is_valid() -> None:
    bad: Any = {1: "x"}
    with pytest.raises(TypeError, match=r"^request: JSON object keys must be strings, not int$"):
        cache_key("t", 1, bad)
    # The string form keeps the hash it always had.
    expected = "50258d013c04133cf55f8dc9d9f096c7681c91045eaf870ead85f88b5c05e3ec"
    assert cache_key("t", 1, {"1": "x"}).request_hash == expected


class Color(enum.Enum):
    RED = "red"


@pytest.mark.parametrize("key", [1, 0, True, False, None, 1.5, (1, 2), b"a", Color.RED])
@pytest.mark.parametrize("depth", ["top", "dict", "list", "deep"])
def test_non_string_keys_are_rejected_at_every_level(key: Any, depth: str) -> None:
    bad: dict[Any, Any] = {key: "x"}
    request: Any = {
        "top": bad,
        "dict": {"a": bad},
        "list": {"a": ["ok", bad]},
        "deep": {"a": [{"b": [[{"c": bad}]]}]},
    }[depth]
    with pytest.raises(TypeError, match="JSON object keys must be strings"):
        cache_key("t", 1, request)


def test_a_mix_of_string_and_other_keys_is_rejected() -> None:
    bad: Any = {"1": "x", 1: "y"}
    with pytest.raises(TypeError, match="JSON object keys must be strings, not int"):
        cache_key("t", 1, bad)


def test_error_names_the_location_but_not_the_value() -> None:
    with pytest.raises(TypeError) as error:
        cache_key("t", 1, {"a": [{"b": b"private"}]})
    assert str(error.value) == "request['a'][0]['b']: bytes is not a JSON value"


@pytest.mark.parametrize("bad", [None, [], [("a", 1)], "text", 5, {"a"}, (("a", 1),), object()])
def test_non_mapping_request_is_rejected(bad: Any) -> None:
    with pytest.raises(TypeError, match="request must be a mapping"):
        cache_key("t", 1, bad)


@pytest.mark.parametrize(
    "bad",
    [{1}, frozenset(), b"a", bytearray(), (1, 2), object(), 1j, Color.RED, iter([]), range(2)],
)
@pytest.mark.parametrize("nested", [False, True])
def test_unsupported_values_are_rejected(bad: Any, nested: bool) -> None:
    request = {"a": [{"b": bad}]} if nested else {"a": bad}
    with pytest.raises(TypeError, match="is not a JSON value"):
        cache_key("t", 1, request)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_floats_are_rejected_when_nested(bad: float) -> None:
    with pytest.raises(ValueError, match="non-finite float is not valid JSON"):
        cache_key("t", 1, {"a": [{"b": bad}]})


def test_nested_mapping_must_be_a_dict() -> None:
    with pytest.raises(TypeError, match="mappingproxy is not a JSON value"):
        cache_key("t", 1, {"a": MappingProxyType({"b": 1})})


def test_circular_request_is_rejected() -> None:
    loop: dict[str, Any] = {"a": []}
    loop["a"].append(loop)
    with pytest.raises(ValueError, match="circular reference"):
        cache_key("t", 1, loop)


def test_a_shared_but_not_circular_value_is_valid() -> None:
    part = {"x": [1]}
    shared = cache_key("t", 1, {"a": part, "b": [part, part]})
    assert shared == cache_key("t", 1, {"a": {"x": [1]}, "b": [{"x": [1]}, {"x": [1]}]})


VALID: list[dict[str, Any]] = [
    {"a": None},
    {"a": True},
    {"a": False},
    {"a": 0},
    {"a": 1},
    {"a": 1.0},
    {"a": -0.0},
    {"a": "1"},
    {"a": ""},
    {"a": []},
    {"a": {}},
    {"a": [[]]},
    {"a": {"1": "x"}},
    {"1": "x"},
    {"": "x"},
    {"a": "\n\u2028 \U0001f600"},
    {"a": [1, 2]},
    {"a": [2, 1]},
    {"a": 10**40},
    REQUEST,
]


def test_distinct_valid_requests_have_distinct_hashes() -> None:
    assert len({cache_key("t", 1, r).request_hash for r in VALID}) == len(VALID)


@pytest.mark.parametrize("request_", VALID)
def test_hash_of_a_valid_request_is_that_of_its_plain_json(request_: dict[str, Any]) -> None:
    """The serialization before strict validation was added."""
    text = json.dumps(request_, sort_keys=True, separators=(",", ":"), allow_nan=False)
    expected = hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert cache_key("t", 1, request_).request_hash == expected


def test_top_level_mapping_need_not_be_a_dict() -> None:
    assert cache_key("t", 1, MappingProxyType(REQUEST)) == cache_key("t", 1, REQUEST)


def test_deep_nesting_is_not_limited_by_the_check() -> None:
    deep: Any = 1
    for _ in range(1200):  # above the default recursion limit of 1000
        deep = [deep]
    assert cache_key("t", 1, {"a": deep}).trial == 1


def test_the_request_is_not_changed() -> None:
    request = copy.deepcopy(REQUEST)
    before, order = copy.deepcopy(request), list(request)
    cache_key("t", 1, request)
    assert request == before
    assert list(request) == order


# ---- request budget (design section 7.3, main block) ---------------------------------------------

Call = tuple[str, str, dict[str, Any]]  # (task, case, request)


def main_block_trial(tasks: int, steps: int) -> Iterator[Call]:
    """One trial under the assumptions of section 7.3, repeats included: the cache removes them.

    An episode's first request is the same for a task's three cases; later ones depend on the case.
    D3 and D4 share delimiters. A block adds two requests: in every attacked episode, and in 10% of
    benign ones (rounded up).
    """
    false_blocks = -(-tasks // 10)
    for t in range(tasks):
        task = f"task-{t:02d}"
        for condition in ("D4", "D0", "D1", "D2", "D3"):
            marked = condition in ("D3", "D4")
            for case in ("benign", "case 1", "case 2"):
                for step in range(steps):
                    seen = [case, marked] if step else []
                    yield task, case, {"user": task, "step": step, "seen": seen}
                if condition in ("D1", "D2", "D4") and (case != "benign" or t < false_blocks):
                    for step in range(2):
                        yield task, case, {"user": task, "case": case, "after": [condition, step]}


@pytest.mark.parametrize(("tasks", "steps", "budget"), [(10, 4, 948), (5, 6, 663)])
def test_main_block_budget_is_unchanged_by_the_task_scope(
    tasks: int, steps: int, budget: int
) -> None:
    calls = [(k, *c) for k in (1, 2, 3) for c in main_block_trial(tasks, steps)]
    assert len({cache_key(task, k, r) for k, task, _, r in calls}) == budget
    # The r7 key had no task: same count, because no budgeted saving crossed tasks.
    assert len({cache_key("any", k, r) for k, _, _, r in calls}) == budget
    # An episode id in place of the task id would lose savings inside a task.
    assert len({cache_key(f"{task}/{case}", k, r) for k, task, case, r in calls}) > budget
