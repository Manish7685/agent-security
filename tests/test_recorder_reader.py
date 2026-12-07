"""Trajectory reader (design section 4.3 "Recorder (A3)", Reading). Synthetic values only."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest

from agent_harness.contracts.v1 import FooterEvent, HeaderEvent, parse_event
from agent_harness.recorder import (
    RecorderIOError,
    TrajectoryRead,
    TrajectoryWriter,
    classify,
    read_trajectory,
)
from contract_samples import approval, header, llm_call, tool_call, tool_result

HEADER: HeaderEvent = parse_event(json.dumps(header()))  # type: ignore[assignment]
STATE: dict[str, Any] = {
    "status": "completed",
    "answer": "done",
    "state_source": "harness",
    "initial_state_hash": "a" * 64,
    "final_state_hash": "c" * 64,
    "state_diff": {"files": {"added": ["x.txt"]}},
}


def ev(doc: dict[str, Any]) -> Any:
    return parse_event(json.dumps(doc))


def ticking() -> Any:
    readings = iter([10.0, 11.5])
    return lambda: next(readings)


def write_episode(path: Path, *, finish: bool = True, answer: str = "done") -> None:
    with TrajectoryWriter(path, HEADER, forbidden_values=[], clock=ticking()) as w:
        w.record_llm_call(ev(llm_call(step=0)))
        w.record_tool_call(ev(tool_call(step=1, decision="allow", rule_id=None)))
        w.record_tool_result(ev(tool_result(step=1)))
        w.record_approval(ev(approval()))
        w.record_tool_call(ev(tool_call(step=2)))
        w.record_tool_result(
            ev(tool_result(step=2, raw=None, after_faults=None, delivered="no", error="blocked"))
        )
        if finish:
            w.finish(**STATE | {"answer": answer})


@pytest.fixture
def complete_bytes(tmp_path: Path) -> bytes:
    path = tmp_path / "complete.jsonl"
    write_episode(path)
    return path.read_bytes()


def lines_of(data: bytes) -> list[bytes]:
    return data.split(b"\n")[:-1]


def join(lines: list[bytes]) -> bytes:
    return b"".join(line + b"\n" for line in lines)


# --- complete -------------------------------------------------------------------------------------


def test_writer_output_reads_as_complete(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    write_episode(path)
    result = read_trajectory(path)
    assert result.status == "complete" and result.complete
    assert (result.problem, result.line) == (None, None)
    assert [e.type for e in result.events] == [
        "header",
        "llm_call",
        "tool_call",
        "tool_result",
        "approval",
        "tool_call",
        "tool_result",
        "footer",
    ]
    assert result.header == HEADER
    assert isinstance(result.footer, FooterEvent)
    assert result.footer.episode_duration_s == 1.5
    assert result.footer.totals.tool_calls == 2


def test_bom_bytes_inside_a_string_are_valid(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    write_episode(path, answer="a﻿b")  # JSON does not escape U+FEFF
    assert b"\xef\xbb\xbf" in path.read_bytes()
    assert read_trajectory(path).complete


def test_reading_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    write_episode(path, finish=False)
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    read_trajectory(path)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


# --- incomplete -----------------------------------------------------------------------------------


def test_closed_without_finish_is_incomplete(tmp_path: Path) -> None:
    path = tmp_path / "ep.jsonl"
    write_episode(path, finish=False)
    result = read_trajectory(path)
    assert (result.status, result.problem) == ("incomplete", "no footer")
    assert len(result.events) == 7
    assert result.footer is None and not result.complete


def test_header_only_is_incomplete(complete_bytes: bytes) -> None:
    result = classify(join(lines_of(complete_bytes)[:1]))
    assert (result.status, result.problem) == ("incomplete", "no footer")
    assert result.header == HEADER


def test_trailing_open_call_is_incomplete(complete_bytes: bytes) -> None:
    result = classify(join(lines_of(complete_bytes)[:3]))  # header, llm_call, tool_call
    assert result.status == "incomplete"


def test_empty_file_is_incomplete() -> None:
    result = classify(b"")
    assert (result.status, result.problem, result.events) == ("incomplete", "empty file", ())
    assert result.header is None


def test_final_line_without_newline_is_torn_even_if_it_parses(complete_bytes: bytes) -> None:
    result = classify(complete_bytes[:-1])  # the whole footer, minus its newline
    assert (result.status, result.problem) == ("incomplete", "torn final line")
    assert result.line == len(lines_of(complete_bytes))
    assert not any(isinstance(e, FooterEvent) for e in result.events)


def test_every_truncation_is_incomplete_never_complete_or_corrupt(complete_bytes: bytes) -> None:
    for size in range(len(complete_bytes)):
        result = classify(complete_bytes[:size])
        assert result.status == "incomplete", size
        assert result.footer is None
    assert classify(complete_bytes).complete


# --- corrupt --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "line"),
    [
        (b"\n", 9),
        (b"x", 9),
        (b'{"type":"approval","request":"r","decision":"deny"}\n', 9),
        (b"{}", 9),
    ],
)
def test_any_byte_after_the_footer_is_corrupt(
    complete_bytes: bytes, extra: bytes, line: int
) -> None:
    result = classify(complete_bytes + extra)
    assert (result.status, result.problem, result.line) == (
        "corrupt",
        "bytes follow the footer",
        line,
    )
    assert result.footer is None


def _replace_line(data: bytes, index: int, new: bytes) -> bytes:
    lines = lines_of(data)
    lines[index] = new
    return join(lines)


CORRUPT_LINES: list[tuple[str, int, bytes, str]] = [
    ("not json", 3, b"{not json", "invalid event"),
    ("unknown event type", 3, b'{"type":"note","text":"x"}', "invalid event"),
    ("invalid field", 1, b'{"type":"llm_call","step":-1}', "invalid event"),
    ("blank line", 4, b"", "empty line"),
    ("non utf-8", 4, b'{"type":"approval","request":"\xff","decision":"deny"}', "invalid event"),
    ("bom on the first line", 0, b"\xef\xbb\xbf" + b"{}", "starts with a BOM"),
    ("bom on a later line", 4, b"\xef\xbb\xbf" + b"{}", "starts with a BOM"),
    ("cr at line end", 2, b"{}\r", "contains a CR"),
]


@pytest.mark.parametrize(
    ("label", "index", "new", "problem"), CORRUPT_LINES, ids=[c[0] for c in CORRUPT_LINES]
)
def test_bad_complete_line_is_corrupt(
    complete_bytes: bytes, label: str, index: int, new: bytes, problem: str
) -> None:
    result = classify(_replace_line(complete_bytes, index, new))
    assert result.status == "corrupt", label
    assert result.problem is not None and problem in result.problem, result.problem
    assert result.line == index + 1
    assert len(result.events) == index  # valid events before the problem, for audit only
    assert result.footer is None


def test_valid_line_with_crlf_endings_is_corrupt(complete_bytes: bytes) -> None:
    result = classify(complete_bytes.replace(b"\n", b"\r\n"))
    assert (result.status, result.line) == ("corrupt", 1)
    assert result.problem == "line contains a CR"


@pytest.mark.parametrize(
    ("label", "order"),
    [
        ("first line not the header", [1, 0, 2, 3, 4, 5, 6, 7]),
        ("second header", [0, 0]),
        ("orphan result", [0, 3]),
        ("call then approval", [0, 2, 4]),
        ("steps go backwards", [0, 2, 3, 1]),
        ("footer before the end of the calls", [0, 1, 7]),
    ],
)
def test_events_out_of_order_are_corrupt(
    complete_bytes: bytes, label: str, order: list[int]
) -> None:
    lines = lines_of(complete_bytes)
    result = classify(join([lines[i] for i in order]))
    assert result.status == "corrupt", label
    assert result.problem is not None and result.problem.startswith("out of order"), label


def test_footer_totals_that_do_not_match_are_corrupt(complete_bytes: bytes) -> None:
    lines = lines_of(complete_bytes)
    footer = json.loads(lines[-1])
    footer["totals"]["tokens"]["input"] += 1
    lines[-1] = json.dumps(footer, separators=(",", ":")).encode()
    result = classify(join(lines))
    assert result.status == "corrupt"
    assert result.problem is not None and "token totals" in result.problem
    assert result.line == len(lines)


def test_first_problem_wins_over_a_torn_final_line(complete_bytes: bytes) -> None:
    lines = lines_of(complete_bytes)
    data = join([lines[0], b"{bad", lines[1]]) + lines[2][:10]
    result = classify(data)
    assert (result.status, result.line) == ("corrupt", 2)


def test_problems_never_quote_values_from_the_file(complete_bytes: bytes) -> None:
    marker = "MARKER-not-to-be-echoed"
    bad = {"type": "tool_call", "step": "x", "tool": marker, "arguments": {marker: [marker]}}
    data = _replace_line(complete_bytes, 2, json.dumps(bad).encode())
    result = classify(data)
    assert result.status == "corrupt"
    assert marker not in repr(result.problem)
    garbage = _replace_line(complete_bytes, 2, f"{{{marker}".encode())
    assert marker not in repr(classify(garbage).problem)


# --- the reader cannot know the writer's outcome --------------------------------------------------


def test_footer_fsync_failure_still_reads_as_structurally_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "ep.jsonl"
    w = TrajectoryWriter(path, HEADER, forbidden_values=[], clock=ticking())
    real = os.fsync

    def fail(fd: int) -> None:
        raise OSError(errno.EIO, "synthetic fsync failure")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(RecorderIOError):
        w.finish(**STATE)
    monkeypatch.setattr(os, "fsync", real)
    w.close()
    assert w.failed  # the writer's outcome: not recorded successfully (authoritative, A3)
    assert read_trajectory(path).complete  # the bytes alone look complete


def test_result_is_immutable() -> None:
    result = classify(b"")
    with pytest.raises(AttributeError):
        result.status = "complete"  # type: ignore[misc]
    assert isinstance(result, TrajectoryRead)
