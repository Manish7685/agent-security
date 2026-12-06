"""Sampling-seed derivation (design section 5.2, decision I-8; header fields from I-14).

The sampling seed is derived, never chosen:

    seed = 1 + (SHA-256(b) mod (2**31 - 1))

where ``b`` is the compact JSON array ``[namespace, task_id, trial]``, serialized like the cache
key's request (compact separators, non-ASCII escaped), and the digest is read as a big-endian
integer. The range 1 to 2**31 - 1 is a local decision, not a provider limit. The configuration
seed (canaries, fault schedules, delimiters) is a separate value and is not derived here.
"""

from __future__ import annotations

import hashlib
import json
from typing import Final, Literal

SEED_NAMESPACE: Final = "agent-harness/sampling-seed/v1"
"""Namespace version recorded as ``seed_namespace_version``. A change means a new version."""

SeedNamespace = Literal["agent-harness/sampling-seed/v1"]

SAMPLING_SEED_MIN: Final = 1
SAMPLING_SEED_MAX: Final = 2**31 - 1


def derive_sampling_seed(task_id: str, trial: int) -> int:
    """Seed shared by every condition, case and step of one (task, trial) unit.

    ``task_id`` and ``trial`` follow the cache key's rules: a non-blank manifest task id and a
    1-based integer trial (a bool is rejected, as in ``cache_key``).
    """
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("task_id must be a non-blank string")
    if type(trial) is not int or trial < 1:
        raise ValueError("trial must be an integer, 1-based")
    payload = json.dumps([SEED_NAMESPACE, task_id, trial], separators=(",", ":"), ensure_ascii=True)
    digest = int.from_bytes(hashlib.sha256(payload.encode("utf-8")).digest(), "big")
    return 1 + digest % SAMPLING_SEED_MAX
