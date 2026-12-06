"""Strict JSON-value check shared by the cache key (section 5.2) and the v1 contracts.

Rejects whatever ``json.dumps`` would silently convert, or fail on. Moved here unchanged from
``agent_harness.llm.cache_key`` so the contracts do not depend on the LLM package.
"""

from __future__ import annotations

import math
from typing import Any


def check_json(value: Any, where: str) -> None:
    """Raise if ``value`` is not strict JSON; ``where`` names the root in messages.

    TypeError for a wrong type, ValueError for a value JSON cannot hold (a non-finite float, or a
    circular reference). Iterative, so nesting depth is limited only by json.dumps. Messages name
    the location, never a value.
    """
    ancestors: set[int] = set()
    stack: list[tuple[Any, str, bool]] = [(value, where, False)]
    while stack:
        item, here, leaving = stack.pop()
        if leaving:
            ancestors.remove(id(item))
        elif isinstance(item, dict | list):
            if id(item) in ancestors:
                raise ValueError(f"{here}: circular reference is not valid JSON")
            ancestors.add(id(item))
            stack.append((item, here, True))
            if isinstance(item, dict):
                for key, child in item.items():
                    if not isinstance(key, str):
                        kind = type(key).__name__
                        raise TypeError(f"{here}: JSON object keys must be strings, not {kind}")
                    stack.append((child, f"{here}[{key!r}]", False))
            else:
                stack.extend((child, f"{here}[{i}]", False) for i, child in enumerate(item))
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError(f"{here}: non-finite float is not valid JSON")
        elif item is not None and not isinstance(item, str | int):  # bool is an int
            raise TypeError(f"{here}: {type(item).__name__} is not a JSON value")
