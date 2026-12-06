"""Response-cache key (design section 5.2). Only the key: storage and the client come in SEC-2."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, NamedTuple

from agent_harness.json_check import check_json


class CacheKey(NamedTuple):
    task_id: str
    trial: int
    request_hash: str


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
    check_json(body, "request")
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return CacheKey(task_id, trial, hashlib.sha256(text.encode("utf-8")).hexdigest())
