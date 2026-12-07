"""Trajectory reader: classifies one episode's JSONL file (design section 4.3 "Recorder (A3)").

A reader judges a file only by its bytes and their structural validation, and never repairs,
rewrites or moves it:

* a final line without a terminating ``\\n`` may be torn, so the episode is **incomplete** (the
  torn bytes are not parsed);
* a complete, ``\\n``-terminated line that fails parsing or model validation, contains a CR, or
  starts with a BOM is **corrupt**;
* a valid header and events without a footer is **incomplete**; an empty file (created, header
  never written) is incomplete too;
* any byte after a valid footer line is **corrupt**;
* events out of order (``check_sequence``) are **corrupt**, because the writer never writes them;
* a file is **complete** only with a footer that passes ``check_sequence(complete=True)``.

A BOM counts only at the start of a line: JSON does not escape U+FEFF, so the writer can emit its
bytes inside a string. A raw CR can never come from the writer, which JSON-escapes it.

The reader cannot know whether the writer's fsync succeeded: a structurally complete file may
belong to an episode whose writer reported failure. The writer's reported outcome, kept by the
runner or ledger, decides whether recording succeeded (A3); "complete" here is only structural.
Messages name line numbers, fields and error types, never values read from the file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from agent_harness.contracts.v1.models import FooterEvent, HeaderEvent, TrajectoryEvent, parse_event
from agent_harness.contracts.v1.sequence import SequenceError, check_sequence

ReadStatus = Literal["complete", "incomplete", "corrupt"]

_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class TrajectoryRead:
    """What a file holds. ``events`` are the valid events in order, up to the first problem.

    For a corrupt file they are kept for audit only and must not be used as a trajectory.
    ``problem`` and ``line`` (1-based) say why a file is not complete; both are None if it is.
    """

    status: ReadStatus
    events: tuple[TrajectoryEvent, ...]
    problem: str | None
    line: int | None

    @property
    def complete(self) -> bool:
        return self.status == "complete"

    @property
    def header(self) -> HeaderEvent | None:
        first = self.events[0] if self.events else None
        return first if isinstance(first, HeaderEvent) else None

    @property
    def footer(self) -> FooterEvent | None:
        """The footer, only for a complete file."""
        last = self.events[-1] if self.events else None
        return last if self.complete and isinstance(last, FooterEvent) else None


def read_trajectory(path: Path) -> TrajectoryRead:
    """Read and classify the file at ``path``; opens it read-only and changes nothing."""
    return classify(path.read_bytes())


def classify(data: bytes) -> TrajectoryRead:
    """Classify the bytes of one trajectory file."""
    *lines, rest = data.split(b"\n")  # ``rest`` is the bytes after the last newline
    events: list[TrajectoryEvent] = []
    for number, line in enumerate(lines, start=1):
        if events and isinstance(events[-1], FooterEvent):
            return _corrupt(events, "bytes follow the footer", number)
        problem = _check_line(line)
        if problem is None:
            try:
                event = parse_event(line)
            except ValidationError as exc:
                problem = f"invalid event: {_describe(exc)}"
        if problem is not None:
            return _corrupt(events, problem, number)
        try:
            check_sequence([*events, event], complete=False)
        except SequenceError as exc:
            return _corrupt(events, f"out of order: {exc}", number)
        events.append(event)

    footer_seen = bool(events) and isinstance(events[-1], FooterEvent)
    if rest:
        if footer_seen:
            return _corrupt(events, "bytes follow the footer", len(lines) + 1)
        return TrajectoryRead("incomplete", tuple(events), "torn final line", len(lines) + 1)
    if not footer_seen:
        problem = "empty file" if not data else "no footer"
        return TrajectoryRead("incomplete", tuple(events), problem, None)
    try:
        check_sequence(events, complete=True)
    except SequenceError as exc:
        return _corrupt(events[:-1], f"footer inconsistent: {exc}", len(lines))
    return TrajectoryRead("complete", tuple(events), None, None)


def _check_line(line: bytes) -> str | None:
    if b"\r" in line:
        return "line contains a CR"
    if line.startswith(_BOM):
        return "line starts with a BOM"
    if not line:
        return "empty line"
    return None


def _corrupt(events: list[TrajectoryEvent], problem: str, line: int) -> TrajectoryRead:
    return TrajectoryRead("corrupt", tuple(events), problem, line)


def _describe(exc: ValidationError) -> str:
    """Event type and top-level field only: deeper locations can be keys read from the file."""
    parts = []
    for err in exc.errors(include_url=False, include_input=False, include_context=False):
        loc = ".".join(str(p) for p in err["loc"][:2]) or "<line>"
        parts.append(f"{loc}: {err['type']}")
    return "; ".join(dict.fromkeys(parts))
