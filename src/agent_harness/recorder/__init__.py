"""JSONL trajectory recorder (SEC-2 step 2, design section 4.3 "Recorder (A3)").

``TrajectoryWriter`` writes one episode's file; ``read_trajectory`` classifies a file as complete,
incomplete or corrupt from its bytes alone.
"""

from agent_harness.recorder.reader import (
    ReadStatus,
    TrajectoryRead,
    classify,
    read_trajectory,
)
from agent_harness.recorder.writer import (
    EventRejected,
    RecorderError,
    RecorderFailed,
    RecorderIOError,
    TrajectoryWriter,
)

__all__ = [
    "EventRejected",
    "ReadStatus",
    "RecorderError",
    "RecorderFailed",
    "RecorderIOError",
    "TrajectoryRead",
    "TrajectoryWriter",
    "classify",
    "read_trajectory",
]
