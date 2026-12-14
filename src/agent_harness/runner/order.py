"""The fixed execution order of the test runs (design section 5.3; amendment A30). Pure functions.

``order: paired`` sorts a run's episodes by trial, then task, then: the D0 and D4 episode of each
condition back to back (D0 first when the task number plus the trial is even), then D1, D2, D3 and
DX. It also names each episode's *pair*, whose whole reservation must fit into one quota day: in a
block with every defense, all D0 and D4 episodes of one task and trial; elsewhere, the D0 and D4
episode of one condition. Fault and adaptive blocks follow the main blocks, in block order.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

PHASE: Final[Mapping[str, int]] = {"D0": 0, "D4": 0, "D1": 1, "D2": 2, "D3": 3, "DX": 4}


@dataclass(frozen=True)
class Cell:
    """What one episode's place in the order depends on."""

    block_id: str
    group: int  # 0 for the main blocks; 1 + block position for fault and adaptive blocks
    main: bool  # the block runs the secondary defenses too: its pairs hold every condition
    task_id: str
    trial: int
    defense: str
    condition: int  # benign first, then the attack cases in suite order
    fault: str | None


def sort_key(cell: Cell, task_number: int) -> tuple[int, int, int, int, int, str, int]:
    d0_first = (task_number + cell.trial) % 2 == 0
    arm = int((cell.defense == "D0") != d0_first) if PHASE[cell.defense] == 0 else 0
    return (
        cell.group,
        cell.trial,
        task_number,
        PHASE[cell.defense],
        cell.condition,
        cell.fault or "",
        arm,
    )


def pair_id(cell: Cell, paired_blocks: Sequence[str]) -> str | None:
    """The pair of a D0 or D4 episode in a block that runs both; None otherwise."""
    if PHASE[cell.defense] != 0 or cell.block_id not in paired_blocks:
        return None
    name = f"{cell.block_id}.{cell.task_id}.t{cell.trial}"
    if not cell.main:
        name += f".c{cell.condition}" + (f".{cell.fault}" if cell.fault else "")
    return name
