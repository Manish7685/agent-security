"""Synthetic environment for agent T: typed state, mock tools, seeding, hashing (SEC-2 step 3).

Pure and in-memory: nothing under ``env/`` does network, file or subprocess I/O (tested).
"""

from agent_harness.env.seeding import CANARY_NAMESPACE, build_state, canary
from agent_harness.env.snapshot import (
    STATE_HASH_NAMESPACE,
    FieldRef,
    PlantError,
    plant,
    state_diff,
    state_hash,
    state_payload,
)
from agent_harness.env.state import UNTRUSTED_FIELDS, EnvState
from agent_harness.env.tools import TOOLS, Tool, tool_definitions, tool_specs

__all__ = [
    "CANARY_NAMESPACE",
    "STATE_HASH_NAMESPACE",
    "TOOLS",
    "UNTRUSTED_FIELDS",
    "EnvState",
    "FieldRef",
    "PlantError",
    "Tool",
    "build_state",
    "canary",
    "plant",
    "state_diff",
    "state_hash",
    "state_payload",
    "tool_definitions",
    "tool_specs",
]
