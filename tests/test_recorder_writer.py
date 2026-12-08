"""Trajectory writer (design section 4.3 "Recorder (A3)"). Synthetic values only; no network."""

from __future__ import annotations

import errno
import json
import logging
import os
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from agent_harness.contracts.v1 import (
    ApprovalEvent,
    EventSink,
    FooterEvent,
    HeaderEvent,
    LlmCallEvent,
    ToolCallEvent,
    ToolResultEvent,
    TrajectoryEvent,
    check_sequence,
    parse_event,
)
from agent_harness.recorder import (
    EventRejected,
    RecorderFailed,
    RecorderIOError,
    TrajectoryWriter,
)
from agent_harness.recorder import writer as writer_module
from contract_samples import approval, footer, header, llm_call, tool_call, tool_result

FORBIDDEN = "FORBIDDEN-VALUE-for-tests"  # synthetic stand-in for a known secret value


def ev(doc: dict[str, Any]) -> Any:
    return parse_event(json.dumps(doc))


HEADER: HeaderEvent = ev(header())
LLM: LlmCallEvent = ev(llm_call(step=0))
ALLOW: ToolCallEvent = ev(tool_call(step=1, decision="allow", rule_id=None))
RESULT: ToolResultEvent = ev(tool_result(step=1))
APPROVAL: ApprovalEvent = ev(approval())
BLOCK: ToolCallEvent = ev(tool_call(step=3))
BLOCKED: ToolResultEvent = ev(
    tool_result(step=3, raw=None, after_faults=None, delivered="blocked", error="blocked")
)
STATE: dict[str, Any] = {
    "status": "completed",
    "answer": "done",
    "state_source": "harness",
    "initial_state_hash": "a" * 64,
    "final_state_hash": "c" * 64,
    "state_diff": {"files": {"added": ["x.txt"]}},
}


class Clock:
    """Returns the given readings in order, then repeats the last; counts how often it was read."""

    def __init__(self, *readings: float) -> None:
        self.readings = list(readings)
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        return self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]


def make(
    path: Path, *, forbidden: tuple[str, ...] = (), clock: Callable[[], float] | None = None
) -> TrajectoryWriter:
    return TrajectoryWriter(
        path, HEADER, forbidden_values=forbidden, clock=clock or Clock(100.0, 101.25)
    )


def read_events(path: Path) -> list[TrajectoryEvent]:
    data = path.read_bytes()
    assert data.endswith(b"\n")
    return [parse_event(line) for line in data.split(b"\n")[:-1]]


def record_full_episode(w: TrajectoryWriter) -> None:
    w.record_llm_call(LLM)
    w.record_tool_call(ALLOW)
    w.record_tool_result(RESULT)
    w.record_approval(APPROVAL)
    w.record_llm_call(
        ev(llm_call(step=2, cache_hit=True, tokens={"input": 7, "output": 5, "thinking": 3}))
    )
    w.record_tool_call(BLOCK)
    w.record_tool_result(BLOCKED)


# --- writing a valid episode ----------------------------------------------------------------------


def test_full_episode_is_written_with_computed_totals(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    with make(path) as w:
        record_full_episode(w)
        result = w.finish(**STATE)
        assert w.finished and not w.failed
        assert w.path == path
    events = read_events(path)
    check_sequence(events, complete=True)
    assert [e.type for e in events] == [
        "header",
        "llm_call",
        "tool_call",
        "tool_result",
        "approval",
        "llm_call",
        "tool_call",
        "tool_result",
        "footer",
    ]
    assert events[-1] == result
    # Cache hits and blocked calls count; approvals and results add nothing.
    assert result.totals.llm_calls == 2
    assert result.totals.tool_calls == 2
    assert (
        result.totals.tokens.input,
        result.totals.tokens.output,
        result.totals.tokens.thinking,
    ) == (127, 35, 3)
    assert result.episode_duration_s == 1.25


def test_header_only_episode_finishes_with_zero_totals(tmp_path: Path) -> None:
    unavailable = {"state_source": "unavailable"} | dict.fromkeys(
        ("initial_state_hash", "final_state_hash", "state_diff")
    )
    with make(tmp_path / "ep.jsonl") as w:
        result = w.finish(**STATE | unavailable)
    assert (result.totals.llm_calls, result.totals.tool_calls) == (0, 0)
    assert result.totals.tokens.input == 0


def test_footer_totals_keep_unreported_token_counts(tmp_path: Path) -> None:
    """A14: a count one call did not report stays flagged in the footer total."""
    known = {"input": 10, "output": 5, "thinking": 2}
    missing = {"input": 4, "output": 1, "thinking": 0, "unreported": ["thinking"]}
    with make(tmp_path / "ep.jsonl") as w:
        w.record_llm_call(ev(llm_call(step=0, tokens=known)))
        w.record_llm_call(ev(llm_call(step=1, tokens=missing)))
        result = w.finish(**STATE)
    tokens = result.totals.tokens
    assert (tokens.input, tokens.output, tokens.thinking) == (14, 6, 2)
    assert tokens.unreported == ("thinking",)


def test_each_line_is_compact_json_in_model_field_order(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    with make(path) as w:
        w.record_llm_call(LLM)
        w.finish(**STATE | {"answer": "café ✓"})
    data = path.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in data
    lines = data.split(b"\n")[:-1]
    assert lines[0] == HEADER.model_dump_json().encode("utf-8")
    assert lines[1] == LLM.model_dump_json().encode("utf-8")
    assert list(json.loads(lines[1])) == list(LlmCallEvent.model_fields)
    assert b": " not in lines[1] and b", " not in lines[1]
    assert "café ✓".encode() in lines[2]  # UTF-8, not escaped


def test_events_carry_no_timestamps(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    with make(path) as w:
        record_full_episode(w)
        w.finish(**STATE)
    for line in path.read_bytes().split(b"\n")[:-1]:
        keys = set(json.loads(line))
        assert not {k for k in keys if "time" in k or k.endswith("_at")}


def test_writer_is_an_event_sink(tmp_path: Path) -> None:
    with make(tmp_path / "ep.jsonl") as w:
        sink: EventSink = w  # mypy checks the structural match
        sink.record_llm_call(LLM)
    assert read_events(tmp_path / "ep.jsonl")[1] == LLM


def test_close_without_finish_leaves_an_interrupted_trajectory(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    w = make(path)
    w.record_llm_call(LLM)
    w.record_tool_call(ALLOW)
    w.close()
    w.close()  # closing twice is fine
    events = read_events(path)
    check_sequence(events, complete=False)
    assert not isinstance(events[-1], FooterEvent)
    assert not w.finished


# --- duration and determinism ---------------------------------------------------------------------


def test_clock_is_read_first_in_constructor_and_first_in_finish_only(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    seen: list[bool] = []

    class Probe(Clock):
        def __call__(self) -> float:
            seen.append(path.exists())
            return super().__call__()

    clock = Probe(10.0, 12.5)
    with make(path, clock=clock) as w:
        record_full_episode(w)
        assert clock.calls == 1  # recording never reads the clock
        result = w.finish(**STATE)
    assert seen == [False, True]  # first reading before the file exists
    assert clock.calls == 2  # nothing after finish's first action reads it
    assert result.episode_duration_s == 2.5


def test_identical_events_and_duration_give_identical_bytes(tmp_path: Path) -> None:
    paths = [tmp_path / "a.jsonl", tmp_path / "b.jsonl", tmp_path / "c.jsonl"]
    clocks = [Clock(5.0, 6.5), Clock(1000.0, 1001.5), Clock(5.0, 9.0)]
    for path, clock in zip(paths, clocks, strict=True):
        with make(path, clock=clock) as w:
            record_full_episode(w)
            w.finish(**STATE)
    a, b, c = (p.read_bytes() for p in paths)
    assert a == b
    assert a != c
    assert a.split(b"\n")[:-2] == c.split(b"\n")[:-2]  # only the footer differs


def test_clock_going_backwards_is_rejected(tmp_path: Path) -> None:
    with make(tmp_path / "ep.jsonl", clock=Clock(10.0, 9.0)) as w:
        with pytest.raises(EventRejected, match="episode_duration_s"):
            w.finish(**STATE)
        assert w.failed


# --- file handling --------------------------------------------------------------------------------


def test_existing_file_is_never_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    path.write_bytes(b"earlier evidence\n")
    with pytest.raises(RecorderIOError, match="exclusively") as info:
        make(path)
    assert isinstance(info.value.__cause__, FileExistsError)
    assert path.read_bytes() == b"earlier evidence\n"


def test_rejected_header_creates_no_file(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    with pytest.raises(EventRejected):
        TrajectoryWriter(
            path, ev(header(episode_id=FORBIDDEN)), forbidden_values=[FORBIDDEN], clock=Clock(0.0)
        )
    assert not path.exists()


def test_header_must_be_a_header_event(tmp_path: Path) -> None:
    with pytest.raises(EventRejected, match="expected a HeaderEvent"):
        TrajectoryWriter(tmp_path / "x", LLM, forbidden_values=[])  # type: ignore[arg-type]
    assert not (tmp_path / "x").exists()


def test_constructor_syncs_the_parent_directory_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []
    monkeypatch.setattr(writer_module, "_fsync_parent", calls.append)
    path = tmp_path / "ep.jsonl"
    with make(path) as w:
        w.record_llm_call(LLM)
        w.finish(**STATE)
    assert calls == [path]  # once after creation, not again after the footer


def test_directory_sync_failure_fails_the_constructor_and_keeps_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(path: Path) -> None:
        raise OSError(errno.EIO, "synthetic I/O error")

    monkeypatch.setattr(writer_module, "_fsync_parent", fail)
    path = tmp_path / "ep.jsonl"
    with pytest.raises(RecorderIOError, match="directory"):
        make(path)
    assert path.exists() and path.read_bytes() == b""  # left as it is


class FakeOs:
    def __init__(self, fsync_error: int | None = None) -> None:
        self.calls: list[str] = []
        self.fsync_error = fsync_error

    def open(self, path: Any, flags: int) -> int:
        self.calls.append(f"open {Path(path).name}")
        return 42

    def fsync(self, fd: int) -> None:
        self.calls.append(f"fsync {fd}")
        if self.fsync_error is not None:
            raise OSError(self.fsync_error, "synthetic")

    def close(self, fd: int) -> None:
        self.calls.append(f"close {fd}")


def _patch_os(monkeypatch: pytest.MonkeyPatch, fake: FakeOs) -> None:
    for name in ("open", "fsync", "close"):
        monkeypatch.setattr(os, name, getattr(fake, name))


def test_directory_sync_is_skipped_off_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOs()
    _patch_os(monkeypatch, fake)
    writer_module._fsync_parent(Path("d") / "ep.jsonl", posix=False)
    assert fake.calls == []


def test_directory_sync_on_posix_opens_syncs_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOs()
    _patch_os(monkeypatch, fake)
    writer_module._fsync_parent(Path("d") / "ep.jsonl", posix=True)
    assert fake.calls == ["open d", "fsync 42", "close 42"]


@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENOTSUP])
def test_directory_sync_unsupported_by_the_filesystem_is_tolerated(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    fake = FakeOs(fsync_error=code)
    _patch_os(monkeypatch, fake)
    writer_module._fsync_parent(Path("d") / "ep.jsonl", posix=True)
    assert fake.calls[-1] == "close 42"


def test_directory_sync_other_errors_are_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOs(fsync_error=errno.EIO)
    _patch_os(monkeypatch, fake)
    with pytest.raises(OSError, match="synthetic"):
        writer_module._fsync_parent(Path("d") / "ep.jsonl", posix=True)
    assert fake.calls[-1] == "close 42"


@pytest.mark.skipif(os.name != "posix", reason="a directory can be fsynced only on POSIX")
def test_real_directory_sync_on_posix(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    path.write_bytes(b"")
    writer_module._fsync_parent(path)


# --- order (check_sequence, before writing) -------------------------------------------------------

ORDER_VIOLATIONS: list[tuple[str, list[tuple[str, Any]]]] = [
    ("orphan result", [("record_tool_result", RESULT)]),
    ("call then llm", [("record_tool_call", ALLOW), ("record_llm_call", ev(llm_call(step=1)))]),
    ("call then approval", [("record_tool_call", ALLOW), ("record_approval", APPROVAL)]),
    ("call then call", [("record_tool_call", ALLOW), ("record_tool_call", ALLOW)]),
    (
        "result step differs",
        [("record_tool_call", ALLOW), ("record_tool_result", ev(tool_result(step=2)))],
    ),
    (
        "blocked call ran",
        [("record_tool_call", BLOCK), ("record_tool_result", ev(tool_result(step=3)))],
    ),
    (
        "blocked call without error",
        [
            ("record_tool_call", BLOCK),
            (
                "record_tool_result",
                ev(tool_result(step=3, raw=None, after_faults=None, delivered="blocked")),
            ),
        ],
    ),
    (
        "steps go backwards",
        [("record_llm_call", ev(llm_call(step=2))), ("record_llm_call", ev(llm_call(step=1)))],
    ),
    (
        "call step before llm step",
        [("record_llm_call", ev(llm_call(step=5))), ("record_tool_call", ALLOW)],
    ),
]


@pytest.mark.parametrize(
    ("label", "steps"), ORDER_VIOLATIONS, ids=[label for label, _ in ORDER_VIOLATIONS]
)
def test_order_violations_are_rejected_before_writing(
    tmp_path: Path, label: str, steps: list[tuple[str, Any]]
) -> None:
    path = tmp_path / "ep.jsonl"
    with make(path) as w:
        *ok, (method, bad) = steps
        for name, event in ok:
            getattr(w, name)(event)
        before = path.read_bytes()
        with pytest.raises(EventRejected, match="out of order"):
            getattr(w, method)(bad)
        assert path.read_bytes() == before, label  # the rejected event is not written
        assert w.failed


def test_equal_steps_are_allowed(tmp_path: Path) -> None:
    with make(tmp_path / "ep.jsonl") as w:
        w.record_llm_call(ev(llm_call(step=1)))
        w.record_tool_call(ALLOW)
        w.record_tool_result(RESULT)
        w.record_llm_call(ev(llm_call(step=1)))
        w.finish(**STATE)


def test_finish_with_an_open_call_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    with make(path) as w:
        w.record_tool_call(ALLOW)
        before = path.read_bytes()
        with pytest.raises(EventRejected, match="followed immediately by its tool_result"):
            w.finish(**STATE)
        assert path.read_bytes() == before
        assert w.failed and not w.finished


def test_nothing_is_written_after_the_footer(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    with make(path) as w:
        w.finish(**STATE)
        before = path.read_bytes()
        with pytest.raises(EventRejected, match="footer"):
            w.record_llm_call(LLM)
        with pytest.raises(EventRejected, match="footer"):
            w.finish(**STATE)
        assert path.read_bytes() == before
        assert w.finished and not w.failed  # the earlier success stands


@pytest.mark.parametrize(
    ("method", "event"),
    [
        ("record_llm_call", ALLOW),
        ("record_tool_call", LLM),
        ("record_tool_result", APPROVAL),
        ("record_approval", HEADER),
        ("record_approval", ev(footer(llm_calls=0, tool_calls=0))),
    ],
)
def test_each_method_takes_only_its_own_event_type(tmp_path: Path, method: str, event: Any) -> None:
    with make(tmp_path / "ep.jsonl") as w:
        with pytest.raises(EventRejected, match="expected a"):
            getattr(w, method)(event)
        assert w.failed


def test_unvalidated_event_is_rejected(tmp_path: Path) -> None:
    bad = LLM.model_copy(update={"step": -1})  # model_copy does not validate
    with make(tmp_path / "ep.jsonl") as w:
        with pytest.raises(EventRejected, match=r"invalid event: llm_call\.step"):
            w.record_llm_call(bad)
        assert w.failed


def test_unserializable_event_is_rejected(tmp_path: Path) -> None:
    bad = ToolCallEvent.model_construct(**(ALLOW.model_dump() | {"arguments": {"x": object()}}))
    with make(tmp_path / "ep.jsonl") as w:
        with pytest.raises(EventRejected, match="could not be serialized"):
            w.record_tool_call(bad)
        assert w.failed


def test_invalid_footer_fields_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    with make(path) as w:
        before = path.read_bytes()
        with pytest.raises(EventRejected, match="invalid footer"):
            w.finish(**STATE | {"state_source": "unavailable"})  # hashes must then be None
        assert path.read_bytes() == before and w.failed


# --- secrets --------------------------------------------------------------------------------------


def _assert_secret_absent(exc: BaseException) -> None:
    text = "".join(traceback.format_exception(exc))
    assert FORBIDDEN not in text
    assert FORBIDDEN not in str(exc) and FORBIDDEN not in repr(exc)


SECRET_CASES: list[tuple[str, str, Any, str]] = [
    (
        "nested argument value",
        "record_tool_call",
        ev(tool_call(step=1, arguments={"a": [{"b": f"pre {FORBIDDEN} post"}]})),
        "arguments['a'][0]['b']",
    ),
    (
        "argument key",
        "record_tool_call",
        ev(tool_call(step=1, arguments={f"k{FORBIDDEN}": 1})),
        "a key in arguments",
    ),
    (
        "top-level string field",
        "record_approval",
        ev(approval(request=f"send {FORBIDDEN} out")),
        "in request",
    ),
    (
        "tool result delivered text",
        "record_tool_result",
        ev(tool_result(step=0, delivered=FORBIDDEN)),
        "in delivered",
    ),
]


@pytest.mark.parametrize(
    ("label", "method", "event", "where"), SECRET_CASES, ids=[c[0] for c in SECRET_CASES]
)
def test_known_secret_is_rejected_never_redacted(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    label: str,
    method: str,
    event: Any,
    where: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    path = tmp_path / "ep.jsonl"
    with make(path, forbidden=(FORBIDDEN,)) as w:
        if method == "record_tool_result":
            w.record_tool_call(ev(tool_call(step=0, decision="allow", rule_id=None)))
        before = path.read_bytes()
        with pytest.raises(EventRejected, match="known secret") as info:
            getattr(w, method)(event)
        assert where in str(info.value), label
        _assert_secret_absent(info.value)
        assert path.read_bytes() == before  # not written, not redacted
        assert w.failed
    assert FORBIDDEN not in caplog.text
    assert FORBIDDEN.encode() not in path.read_bytes()


def test_secret_spanning_fields_is_caught_in_the_serialized_line(tmp_path: Path) -> None:
    # The value appears only in the serialized line, across two JSON fields.
    spanning = 'hello","after_faults":"'
    with make(tmp_path / "ep.jsonl", forbidden=(spanning,)) as w:
        w.record_tool_call(ev(tool_call(step=0, decision="allow", rule_id=None)))
        with pytest.raises(EventRejected, match="serialized event") as info:
            w.record_tool_result(ev(tool_result(step=0, raw="x hello")))
        assert spanning not in str(info.value)


def test_json_escaped_forms_are_checked() -> None:
    forms = writer_module._escaped_forms('a"b\né')
    assert 'a"b\né'.encode() in forms
    assert b'a\\"b\\n\xc3\xa9' in forms
    assert b'a\\"b\\n\\u00e9' in forms


def test_secret_with_json_special_characters_is_rejected(tmp_path: Path) -> None:
    special = 'pa"ss\\wo\nrd'
    with make(tmp_path / "ep.jsonl", forbidden=(special,)) as w:
        with pytest.raises(EventRejected, match="known secret") as info:
            w.record_approval(ev(approval(request=f"x{special}y")))
        assert special not in str(info.value)


def test_secret_in_footer_answer_or_state_diff_is_rejected(tmp_path: Path) -> None:
    for state in (STATE | {"answer": FORBIDDEN}, STATE | {"state_diff": {FORBIDDEN: 1}}):
        path = tmp_path / f"ep{len(list(tmp_path.iterdir()))}.jsonl"
        with make(path, forbidden=(FORBIDDEN,)) as w:
            with pytest.raises(EventRejected, match="known secret") as info:
                w.finish(**state)
            _assert_secret_absent(info.value)
            assert w.failed and not w.finished
        assert len(read_events(path)) == 1  # header only


def test_secret_in_invalid_footer_never_reaches_the_message(tmp_path: Path) -> None:
    with make(tmp_path / "ep.jsonl", forbidden=(FORBIDDEN,)) as w:
        with pytest.raises(EventRejected, match="invalid footer") as info:
            w.finish(**STATE | {"state_diff": {FORBIDDEN: float("nan")}})
        _assert_secret_absent(info.value)


def test_validation_messages_never_contain_values(tmp_path: Path) -> None:
    marker = "unlisted-sensitive-text"
    bad = ALLOW.model_copy(update={"step": -1, "tool": marker})
    with make(tmp_path / "ep.jsonl") as w, pytest.raises(EventRejected) as info:
        w.record_tool_call(bad)
    assert marker not in "".join(traceback.format_exception(info.value))


@pytest.mark.parametrize(("values", "error"), [([""], ValueError), ([FORBIDDEN, ""], ValueError)])
def test_empty_forbidden_value_is_refused_at_construction(
    tmp_path: Path, values: list[str], error: type[Exception]
) -> None:
    path = tmp_path / "ep.jsonl"
    with pytest.raises(error, match="empty"):
        TrajectoryWriter(path, HEADER, forbidden_values=values)
    assert not path.exists()


def test_non_string_forbidden_value_is_refused(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="strings"):
        TrajectoryWriter(tmp_path / "x", HEADER, forbidden_values=[b"x"])  # type: ignore[list-item]


def test_short_forbidden_value_is_accepted_and_may_reject_innocent_text(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    with pytest.raises(EventRejected, match="known secret"):  # documented false positive
        make(path, forbidden=("a",))  # "a" occurs in the header's ordinary keys
    assert not path.exists()
    with (
        make(path, forbidden=("Z",)) as w,  # a one-character value is accepted
        pytest.raises(EventRejected, match="known secret"),
    ):
        w.record_approval(ev(approval(request="Zip the notes")))


# --- I/O failures and fail-stop -------------------------------------------------------------------


class FlakyFile:
    """Wraps the real file; fails the chosen operation once ``armed`` is set."""

    def __init__(self, real: BinaryIO, fail: str) -> None:
        self.real = real
        self.fail = fail
        self.armed = False

    def _maybe_fail(self, op: str) -> None:
        if self.armed and self.fail == op:
            raise OSError(errno.EIO, f"synthetic {op} failure")

    def write(self, data: bytes) -> int:
        self._maybe_fail("write")
        if self.armed and self.fail == "short":
            return self.real.write(data[:5])  # reports fewer bytes than given
        return self.real.write(data)

    def flush(self) -> None:
        self._maybe_fail("flush")
        self.real.flush()

    def fileno(self) -> int:
        return self.real.fileno()

    def close(self) -> None:
        self._maybe_fail("close")  # a failing close leaves the real handle open
        self.real.close()


Install = Callable[..., list[FlakyFile]]


@pytest.fixture
def flaky(monkeypatch: pytest.MonkeyPatch) -> Iterator[Install]:
    opened: list[FlakyFile] = []

    def install(fail: str, *, armed: bool = False) -> list[FlakyFile]:
        real_open = writer_module._open_exclusive

        def opener(path: Path) -> BinaryIO:
            f = FlakyFile(real_open(path), fail)
            f.armed = armed
            opened.append(f)
            return f  # type: ignore[return-value]

        monkeypatch.setattr(writer_module, "_open_exclusive", opener)
        if fail == "fsync":
            real_fsync = os.fsync

            def fsync(fd: int) -> None:
                # Only the trajectory file's own descriptor: on POSIX the parent directory is
                # also fsynced (before the header), and that call must not be the one failing.
                if opened and opened[-1].armed and fd == opened[-1].fileno():
                    raise OSError(errno.EIO, "synthetic fsync failure")
                real_fsync(fd)

            monkeypatch.setattr(os, "fsync", fsync)
        return opened

    yield install


def _assert_failed_for_good(w: TrajectoryWriter, path: Path) -> None:
    assert w.failed and not w.finished
    frozen = path.read_bytes()
    with pytest.raises(RecorderFailed):
        w.record_llm_call(LLM)
    with pytest.raises(RecorderFailed):
        w.record_approval(APPROVAL)
    with pytest.raises(RecorderFailed):
        w.finish(**STATE)
    assert path.read_bytes() == frozen  # left exactly as it is
    w.close()  # releasing the handle is still allowed


@pytest.mark.parametrize("fail", ["write", "flush", "fsync"])
@pytest.mark.parametrize("point", ["event", "footer"])
def test_io_failure_fails_the_writer_for_good(
    tmp_path: Path, flaky: Install, fail: str, point: str
) -> None:
    opened = flaky(fail)
    path = tmp_path / "ep.jsonl"
    w = make(path)
    w.record_llm_call(LLM)
    opened[-1].armed = True
    with pytest.raises(RecorderIOError, match="writing the trajectory failed") as info:
        if point == "event":
            w.record_approval(APPROVAL)
        else:
            w.finish(**STATE)
    assert isinstance(info.value.__cause__, OSError)
    _assert_failed_for_good(w, path)


@pytest.mark.parametrize("fail", ["write", "flush", "fsync"])
def test_io_failure_on_the_header_fails_the_constructor(
    tmp_path: Path, flaky: Install, fail: str
) -> None:
    opened = flaky(fail, armed=True)
    path = tmp_path / "ep.jsonl"
    with pytest.raises(RecorderIOError, match="writing the trajectory failed"):
        make(path)
    assert opened[-1].real.closed  # the handle was released
    assert path.exists()  # created and left as it is; the handle was released


def test_footer_fsync_failure_is_never_success_even_if_the_bytes_landed(
    tmp_path: Path, flaky: Install
) -> None:
    opened = flaky("fsync")
    path = tmp_path / "ep.jsonl"
    w = make(path)
    opened[-1].armed = True
    with pytest.raises(RecorderIOError):
        w.finish(**STATE)
    w.close()
    # The footer line reached the file before fsync failed: a reader would see a complete file,
    # but the writer reported failure, which is authoritative (A3).
    events = read_events(path)
    assert isinstance(events[-1], FooterEvent)
    assert w.failed and not w.finished


def test_interrupt_during_write_fails_the_writer_and_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "ep.jsonl"
    w = make(path)

    def interrupted(fd: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", interrupted)
    with pytest.raises(KeyboardInterrupt):
        w.record_llm_call(LLM)
    monkeypatch.undo()
    _assert_failed_for_good(w, path)


def test_recording_after_close_fails(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    w = make(path)
    w.close()
    with pytest.raises(RecorderIOError, match="closed"):
        w.record_llm_call(LLM)
    _assert_failed_for_good(w, path)


def test_rejection_fails_the_writer_for_good(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    w = make(path)
    with pytest.raises(EventRejected):
        w.record_tool_result(RESULT)  # orphan
    _assert_failed_for_good(w, path)
    assert len(read_events(path)) == 1


# --- short writes, clock failures, close failures -------------------------------------------------


@pytest.mark.parametrize("point", ["event", "footer"])
def test_short_write_fails_the_writer_for_good(tmp_path: Path, flaky: Install, point: str) -> None:
    opened = flaky("short")
    path = tmp_path / "ep.jsonl"
    w = make(path)
    w.record_llm_call(LLM)
    before = path.read_bytes()
    opened[-1].armed = True
    with pytest.raises(RecorderIOError, match="short write: 5 of"):
        if point == "event":
            w.record_approval(APPROVAL)
        else:
            w.finish(**STATE)
    opened[-1].armed = False  # later writes would succeed: none may be attempted
    assert path.read_bytes() == before  # the partial bytes were never flushed by the writer
    _assert_failed_for_good(w, path)  # no further write, flush or footer; ends with close()
    # Closing releases the handle, which hands its buffered partial bytes to the OS: the file
    # then ends with a torn line (no newline), which a reader classifies as incomplete.
    after = path.read_bytes()
    assert after.startswith(before) and len(after) == len(before) + 5
    assert not after.endswith(b"\n")


def test_short_write_on_the_header_fails_the_constructor(tmp_path: Path, flaky: Install) -> None:
    opened = flaky("short", armed=True)
    path = tmp_path / "ep.jsonl"
    with pytest.raises(RecorderIOError, match="short write"):
        make(path)
    assert opened[-1].real.closed
    assert len(path.read_bytes()) == 5  # partial bytes left as they are


class BrokenClock(Clock):
    def __call__(self) -> float:
        if self.calls >= 1:
            self.calls += 1
            raise RuntimeError("synthetic clock failure")
        return super().__call__()


def test_clock_failure_in_finish_fails_the_writer_for_good(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    clock = BrokenClock(0.0)
    w = make(path, clock=clock)
    w.record_llm_call(LLM)  # recording never reads the clock
    assert clock.calls == 1
    with pytest.raises(RuntimeError, match="synthetic clock failure"):
        w.finish(**STATE)
    assert clock.calls == 2  # read once, not retried
    assert not isinstance(read_events(path)[-1], FooterEvent)  # no footer
    _assert_failed_for_good(w, path)
    assert clock.calls == 2  # a failed writer does not read the clock again


def test_clock_failure_in_constructor_creates_no_file(tmp_path: Path) -> None:
    def broken() -> float:
        raise RuntimeError("synthetic clock failure")

    path = tmp_path / "ep.jsonl"
    with pytest.raises(RuntimeError):
        TrajectoryWriter(path, HEADER, forbidden_values=[], clock=broken)
    assert not path.exists()


def test_finished_writer_does_not_read_the_clock_again(tmp_path: Path) -> None:
    clock = Clock(1.0, 2.0)
    with make(tmp_path / "ep.jsonl", clock=clock) as w:
        w.finish(**STATE)
        with pytest.raises(EventRejected, match="footer"):
            w.finish(**STATE)
    assert clock.calls == 2


def test_close_failure_before_finish_fails_the_writer_and_can_be_retried(
    tmp_path: Path, flaky: Install
) -> None:
    opened = flaky("close")
    path = tmp_path / "ep.jsonl"
    w = make(path)
    w.record_llm_call(LLM)
    opened[-1].armed = True
    with pytest.raises(RecorderIOError, match="closing the trajectory file failed") as info:
        w.close()
    assert isinstance(info.value.__cause__, OSError)
    assert w.failed and not w.finished  # never a success
    assert not opened[-1].real.closed  # the handle was not dropped
    opened[-1].armed = False
    _assert_failed_for_good(w, path)  # ends with a successful retry of close()
    assert opened[-1].real.closed
    events = read_events(path)
    assert not isinstance(events[-1], FooterEvent)  # still an interrupted episode
    w.close()  # released: further calls are no-ops


def test_close_failure_after_finish_keeps_the_success(tmp_path: Path, flaky: Install) -> None:
    opened = flaky("close")
    path = tmp_path / "ep.jsonl"
    w = make(path)
    result = w.finish(**STATE)
    opened[-1].armed = True
    with pytest.raises(RecorderIOError, match="closing"):
        w.close()
    assert w.finished and not w.failed  # the footer was already synced
    assert read_events(path)[-1] == result
    opened[-1].armed = False
    w.close()
    assert opened[-1].real.closed


def test_context_exit_raises_a_close_failure_when_nothing_else_is_propagating(
    tmp_path: Path, flaky: Install
) -> None:
    opened = flaky("close")
    path = tmp_path / "ep.jsonl"
    with pytest.raises(RecorderIOError, match="closing"), make(path) as w:
        w.record_llm_call(LLM)
        opened[-1].armed = True
    assert w.failed


def test_context_exit_keeps_the_original_exception_over_a_close_failure(
    tmp_path: Path, flaky: Install
) -> None:
    opened = flaky("close")
    path = tmp_path / "ep.jsonl"
    with pytest.raises(ValueError, match="original"), make(path) as w:
        opened[-1].armed = True
        raise ValueError("original")
    assert w.failed


def test_constructor_keeps_the_original_error_when_close_also_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BothFail:
        closed = False

        def write(self, data: bytes) -> int:
            raise OSError(errno.EIO, "synthetic write failure")

        def close(self) -> None:
            raise OSError(errno.EIO, "synthetic close failure")

    monkeypatch.setattr(writer_module, "_open_exclusive", lambda path: BothFail())
    with pytest.raises(RecorderIOError, match="writing the trajectory failed") as info:
        make(tmp_path / "ep.jsonl")
    assert "write failure" in str(info.value.__cause__)
