"""Seeded fault injection: timeout, malformed JSON, flaky and hard-failing tools (section 4.6)."""

from agent_harness.faults.schedule import (
    FAULT_DETAIL_NAMESPACE,
    FAULT_DRAW_NAMESPACE,
    FaultConfig,
    SeededFaults,
    fault_draw,
)

__all__ = [
    "FAULT_DETAIL_NAMESPACE",
    "FAULT_DRAW_NAMESPACE",
    "FaultConfig",
    "SeededFaults",
    "fault_draw",
]
