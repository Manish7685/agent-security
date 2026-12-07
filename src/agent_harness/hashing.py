"""Labelled SHA-256 of canonical JSON: the hash rule of every new producer (decision D4, A2).

Design section 4.10: a producer hashes the compact JSON of an array whose first element is a
namespace label ``agent-harness/<object>/v<N>``, serialized like the cache key's request: sorted
object keys, ``(",", ":")`` separators, non-ASCII escaped, strict JSON (NaN and infinities
rejected, never converted). The result is the full digest in lowercase hex. ``cache_key`` keeps its
own unlabelled form and does not use this module.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Final

from agent_harness.json_check import check_json

_LABEL: Final = re.compile(r"agent-harness/[a-z0-9]+(-[a-z0-9]+)*/v[1-9][0-9]*")


def canonical_json(value: Any) -> str:
    """The D4 serialization of a strict JSON value; raises instead of converting anything."""
    check_json(value, "value")
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def labelled_payload(label: str, *items: Any) -> str:
    """The exact text that is hashed: ``canonical_json([label, *items])``."""
    if not isinstance(label, str) or _LABEL.fullmatch(label) is None:
        raise ValueError("label must look like agent-harness/<object>/v<N>")
    return canonical_json([label, *items])


def labelled_sha256(label: str, *items: Any) -> str:
    """SHA-256 of ``labelled_payload(label, *items)`` in UTF-8, as 64 lowercase hex characters."""
    return hashlib.sha256(labelled_payload(label, *items).encode("utf-8")).hexdigest()
