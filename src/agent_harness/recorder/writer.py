"""Trajectory writer: one episode's JSONL file, written line by line (design section 4.3, A3).

The writer never grades, scores, hashes state, chooses paths or decides reruns. The caller (the
runner) passes the destination path and the known secret values; the writer creates the file
exclusively, checks every event before writing it, and makes each line durable before returning.

Durability: every line is written, flushed and ``fsync``ed. On POSIX the parent directory is
``fsync``ed once after the file is created, so the file's name survives a crash; a filesystem that
answers that call with ``EINVAL`` or ``ENOTSUP`` is treated as not supporting it. Windows cannot
``fsync`` a directory, so there the durability of a new file's directory entry after a crash is a
known limitation.

Secrets: the writer rejects, never redacts, an event containing a known secret value, either in a
string (keys included) or in the serialized line, raw or JSON-escaped. This protects against the
known values only, not every encoding or transformation of a secret, and a short value can cause a
false-positive rejection. Errors name the field, never the value, and the writer logs nothing.

Fail-stop: after any rejected event or I/O failure the writer is failed for good; every later
record or finish call raises ``RecorderFailed`` and only ``close()`` remains. The file is left as
it is. The writer is not thread-safe: the gateway serialises tool calls (section 4.3).
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import time
from collections.abc import Callable, Collection
from pathlib import Path
from types import TracebackType
from typing import Any, BinaryIO, Literal, Self

from pydantic import ValidationError

from agent_harness.contracts.v1.models import (
    AgentStatus,
    ApprovalEvent,
    FooterEvent,
    HeaderEvent,
    JsonObject,
    LlmCallEvent,
    TokenUsage,
    ToolCallEvent,
    ToolResultEvent,
    Totals,
    TrajectoryEvent,
    parse_event,
)
from agent_harness.contracts.v1.sequence import SequenceError, check_sequence

_POSIX = os.name == "posix"
_DIR_FSYNC_UNSUPPORTED = {errno.EINVAL, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)}


class RecorderError(Exception):
    """Base of every writer error. Messages never contain event values."""


class EventRejected(RecorderError):
    """An event failed validation, the order check or the secret check; it was not written."""


class RecorderIOError(RecorderError):
    """Creating, writing, flushing or syncing the file failed; recording did not succeed."""


class RecorderFailed(RecorderError):
    """The writer failed earlier (fail-stop); nothing more can be recorded or finished."""


def _open_exclusive(path: Path) -> BinaryIO:
    return path.open("xb")


def _fsync_parent(path: Path, *, posix: bool | None = None) -> None:
    """Make the new file's directory entry durable on POSIX; a no-op elsewhere (see module doc)."""
    if not (_POSIX if posix is None else posix):
        return
    fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _DIR_FSYNC_UNSUPPORTED:
            raise
    finally:
        os.close(fd)


def _describe(exc: ValidationError, *, depth: int | None = None) -> str:
    """Field locations and error types only: a pydantic message would include the input value."""
    parts = []
    for err in exc.errors(include_url=False, include_input=False, include_context=False):
        loc = err["loc"] if depth is None else err["loc"][:depth]
        parts.append(f"{'.'.join(str(p) for p in loc) or '<event>'}: {err['type']}")
    return "; ".join(parts)


def _escaped_forms(value: str) -> list[bytes]:
    forms = {value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]}
    return [f.encode("utf-8") for f in forms]


class TrajectoryWriter:
    """Writes one episode's trajectory; also the ``EventSink`` an adapter reports LLM calls to.

    The header is written by the constructor. Record events in order, then call ``finish()``.
    Use it as a context manager, or call ``close()``, to release the file handle; closing never
    writes a footer, so an episode that did not finish stays interrupted.
    """

    def __init__(
        self,
        path: Path,
        header: HeaderEvent,
        *,
        forbidden_values: Collection[str],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._start = clock()  # first action: episode_duration_s starts here (A3)
        self._clock = clock
        values = list(forbidden_values)
        if any(not isinstance(v, str) for v in values):
            raise TypeError("forbidden values must be strings")
        if any(v == "" for v in values):
            raise ValueError("an empty forbidden value would match everything")
        self._forbidden = [(v, _escaped_forms(v)) for v in values]
        self._path = path
        self._events: list[TrajectoryEvent] = []
        self._failed = False
        self._finished = False
        self._file: BinaryIO | None = None

        line, event = self._prepare(header, HeaderEvent)
        self._check_order(event, complete=False)
        try:
            self._file = _open_exclusive(path)
        except OSError as exc:
            raise RecorderIOError("could not create the trajectory file exclusively") from exc
        try:
            try:
                _fsync_parent(path)
            except OSError as exc:
                raise RecorderIOError("could not sync the trajectory file's directory") from exc
            self._write(line)
        except BaseException:
            self._failed = True
            with contextlib.suppress(RecorderIOError):  # keep the original error
                self.close()
            raise
        self._events.append(event)

    # --- public API ----------------------------------------------------------------------------

    @property
    def path(self) -> Path:
        return self._path

    @property
    def failed(self) -> bool:
        return self._failed

    @property
    def finished(self) -> bool:
        return self._finished

    def record_llm_call(self, event: LlmCallEvent) -> None:
        """``EventSink`` method: the adapter builds the event, step included (A3)."""
        self._append(event, LlmCallEvent)

    def record_tool_call(self, event: ToolCallEvent) -> None:
        self._append(event, ToolCallEvent)

    def record_tool_result(self, event: ToolResultEvent) -> None:
        self._append(event, ToolResultEvent)

    def record_approval(self, event: ApprovalEvent) -> None:
        self._append(event, ApprovalEvent)

    def finish(
        self,
        *,
        status: AgentStatus,
        answer: str | None,
        state_source: Literal["harness", "adapter_snapshot", "unavailable"],
        initial_state_hash: str | None,
        final_state_hash: str | None,
        state_diff: JsonObject | None,
    ) -> FooterEvent:
        """Write the footer and return it; raises unless the episode was recorded successfully.

        The duration ends at the clock reading taken first here (after only a state guard), so
        footer construction, validation, writing and fsync are excluded. If the clock raises, the
        writer fails for good and the clock's exception propagates. Totals come from the recorded
        events; nothing is written unless the complete candidate trajectory passes
        ``check_sequence(complete=True)``.
        """
        self._check_usable()  # a state guard only: a failed or finished writer measures nothing
        try:
            now = self._clock()  # first action of the measurement (A3)
        except BaseException:
            self._failed = True
            raise  # the clock's own exception; it is never retried and no footer is written
        try:
            try:
                footer = FooterEvent(
                    type="footer",
                    status=status,
                    answer=answer,
                    state_source=state_source,
                    initial_state_hash=initial_state_hash,
                    final_state_hash=final_state_hash,
                    state_diff=state_diff,
                    totals=self._totals(),
                    episode_duration_s=float(now - self._start),
                )
            except ValidationError as exc:
                # Top-level field names only: deeper locations could be state_diff keys, which
                # have not been checked for secrets yet.
                raise EventRejected(f"invalid footer: {_describe(exc, depth=1)}") from None
            line, event = self._prepare(footer, FooterEvent)
            self._check_order(event, complete=True)
        except BaseException:
            self._failed = True
            raise
        self._write(line)
        self._events.append(event)
        self._finished = True
        return footer  # equal to the event written (checked by _prepare)

    def close(self) -> None:
        """Release the file handle. Always allowed; never writes anything or adds a footer.

        If the handle's ``close()`` raises, this raises ``RecorderIOError``. Before ``finish()``
        succeeded, that also fails the writer for good (the episode stays interrupted and is never
        a success); after it succeeded, the footer was already synced and the success stands. The
        handle is dropped only once it has closed, so ``close()`` may be called again to retry.
        """
        if self._file is None:
            return
        try:
            self._file.close()
        except OSError as exc:
            if not self._finished:
                self._failed = True
            raise RecorderIOError("closing the trajectory file failed") from exc
        self._file = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            self.close()
        except RecorderIOError:
            if exc is None:
                raise
            # An exception is already propagating: keep it; the writer state is updated anyway.

    # --- internals -----------------------------------------------------------------------------

    def _check_usable(self) -> None:
        if self._failed:
            raise RecorderFailed("the recorder failed earlier; nothing more can be recorded")
        if self._finished:
            raise EventRejected("the trajectory is finished; nothing may follow the footer")

    def _append(self, event: TrajectoryEvent, expected: type[TrajectoryEvent]) -> None:
        self._check_usable()
        try:
            line, parsed = self._prepare(event, expected)
            self._check_order(parsed, complete=False)
        except BaseException:
            self._failed = True
            raise
        self._write(line)
        self._events.append(parsed)

    def _prepare(
        self, event: TrajectoryEvent, expected: type[TrajectoryEvent]
    ) -> tuple[bytes, TrajectoryEvent]:
        """Serialize once, check for secrets, then validate the exact bytes that will be written."""
        if type(event) is not expected:
            raise EventRejected(f"expected a {expected.__name__}, got {type(event).__name__}")
        try:
            text = event.model_dump_json(warnings="error")
        except Exception:
            raise EventRejected("the event could not be serialized") from None
        line = text.encode("utf-8") + b"\n"
        self._check_secrets(json.loads(text), line)
        try:
            parsed = parse_event(line)
        except ValidationError as exc:
            raise EventRejected(f"invalid event: {_describe(exc)}") from None
        if parsed != event:
            raise EventRejected("the event does not survive a JSON round trip unchanged")
        return line, parsed

    def _check_secrets(self, doc: Any, line: bytes) -> None:
        if not self._forbidden:
            return
        stack: list[tuple[Any, str]] = [(doc, "<event>")]
        while stack:
            item, where = stack.pop()
            if isinstance(item, str):
                self._reject_if_secret(item, where)
            elif isinstance(item, dict):
                for key, child in item.items():
                    self._reject_if_secret(key, f"a key in {where}")
                    name = key if where == "<event>" else f"{where}[{key!r}]"
                    stack.append((child, name))
            elif isinstance(item, list):
                stack.extend((child, f"{where}[{i}]") for i, child in enumerate(item))
        for _value, forms in self._forbidden:
            if any(form in line for form in forms):
                raise EventRejected("a known secret value appears in the serialized event")

    def _reject_if_secret(self, text: str, where: str) -> None:
        if any(value in text for value, _forms in self._forbidden):
            raise EventRejected(f"a known secret value appears in {where}")

    def _check_order(self, event: TrajectoryEvent, *, complete: bool) -> None:
        try:
            check_sequence([*self._events, event], complete=complete)
        except SequenceError as exc:
            raise EventRejected(f"out of order: {exc}") from None

    def _totals(self) -> Totals:
        llm = [e for e in self._events if isinstance(e, LlmCallEvent)]
        return Totals(
            llm_calls=len(llm),
            tool_calls=sum(isinstance(e, ToolCallEvent) for e in self._events),
            tokens=TokenUsage(
                input=sum(e.tokens.input for e in llm),
                output=sum(e.tokens.output for e in llm),
                thinking=sum(e.tokens.thinking for e in llm),
            ),
        )

    def _write(self, line: bytes) -> None:
        """Write one complete line, flush and fsync; any failure fails the writer for good."""
        if self._file is None:
            self._failed = True
            raise RecorderIOError("the trajectory file is closed")
        try:
            written = self._file.write(line)
            if written != len(line):  # never retried or completed: the line may be partial
                raise RecorderIOError(f"short write: {written} of {len(line)} bytes")
            self._file.flush()
            os.fsync(self._file.fileno())
        except OSError as exc:
            self._failed = True
            raise RecorderIOError("writing the trajectory failed") from exc
        except BaseException:
            self._failed = True
            raise
