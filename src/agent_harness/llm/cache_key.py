"""Response-cache key (design section 5.2). Only the key: storage and the client come in SEC-2."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from typing import Any, NamedTuple


class CacheKey(NamedTuple):
    task_id: str
    trial: int
    request_hash: str


def _check_json(request: dict[str, Any]) -> None:
    """Reject whatever json.dumps would silently convert, or fail on.

    TypeError for a wrong type, ValueError for a value JSON cannot hold. Iterative, so nesting depth
    is limited only by json.dumps. Messages name the location, never a value.
    """
    ancestors: set[int] = set()
    stack: list[tuple[Any, str, bool]] = [(request, "request", False)]
    while stack:
        value, where, leaving = stack.pop()
        if leaving:
            ancestors.remove(id(value))
        elif isinstance(value, dict | list):
            if id(value) in ancestors:
                raise ValueError(f"{where}: circular reference is not valid JSON")
            ancestors.add(id(value))
            stack.append((value, where, True))
            if isinstance(value, dict):
                for key, item in value.items():
                    if not isinstance(key, str):
                        kind = type(key).__name__
                        raise TypeError(f"{where}: JSON object keys must be strings, not {kind}")
                    stack.append((item, f"{where}[{key!r}]", False))
            else:
                stack.extend((item, f"{where}[{i}]", False) for i, item in enumerate(value))
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError(f"{where}: non-finite float is not valid JSON")
        elif value is not None and not isinstance(value, str | int):  # bool is an int
            raise TypeError(f"{where}: {type(value).__name__} is not a JSON value")


def cache_key(task_id: str, trial: int, request: Mapping[str, Any]) -> CacheKey:
    """Key of one response.

    `task_id` is the manifest task, never an episode: a task's benign and attacked cases share it.
    The condition (D0 to D4, DX) is not part of the key, so identical requests are reused across
    conditions. `request` must be the complete JSON request: model, parameters, tools and contents.
    It must be strict JSON (string keys; dict, list, str, int, finite float, bool, None); anything
    else is rejected, not converted.
    """
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("task_id must be a non-blank string")
    if type(trial) is not int or trial < 1:  # a bool would equal trial 1
        raise ValueError("trial must be an integer, 1-based")
    if not isinstance(request, Mapping):
        raise TypeError(f"request must be a mapping, not {type(request).__name__}")
    body = dict(request)
    if not body:
        raise ValueError("request must not be empty")
    _check_json(body)
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return CacheKey(task_id, trial, hashlib.sha256(text.encode("utf-8")).hexdigest())
