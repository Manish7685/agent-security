"""Ordering rules of a v1 trajectory (design section 4.3), as a pure check over parsed events.

Tool calls are sequential within an episode: the gateway serialises them, so every ``tool_call``
is immediately followed by its ``tool_result`` with the same step, and results are paired with
calls by position, without a correlation id. This module only checks a sequence of events; writing
them is the recorder's job and serialising calls is the gateway's.
"""

from __future__ import annotations

from collections.abc import Sequence

from agent_harness.contracts.v1.models import (
    FooterEvent,
    HeaderEvent,
    LlmCallEvent,
    ToolCallEvent,
    ToolResultEvent,
    TrajectoryEvent,
)


class SequenceError(ValueError):
    """A trajectory whose events are out of order or inconsistent."""


def check_sequence(events: Sequence[TrajectoryEvent], *, complete: bool = True) -> None:
    """Raise ``SequenceError`` unless ``events`` is a well-ordered trajectory.

    With ``complete=False`` (an interrupted episode, which is discarded and re-run), the footer
    may be missing and the last event may be a call without its result; everything else is
    checked the same way.
    """
    if not events or not isinstance(events[0], HeaderEvent):
        raise SequenceError("the first event must be the header")
    last_step = -1
    llm_calls = tool_calls = tok_in = tok_out = tok_think = 0
    for i, event in enumerate(events):
        where = f"event {i} ({event.type})"
        if i and isinstance(event, HeaderEvent):
            raise SequenceError(f"{where}: only one header, at the start")
        if isinstance(event, FooterEvent):
            if i != len(events) - 1:
                raise SequenceError(f"{where}: nothing may follow the footer")
            _check_totals(event, llm_calls, tool_calls, (tok_in, tok_out, tok_think))
        if isinstance(event, LlmCallEvent | ToolCallEvent | ToolResultEvent):
            if event.step < last_step:
                raise SequenceError(f"{where}: step {event.step} goes back from {last_step}")
            last_step = event.step
        if isinstance(event, LlmCallEvent):
            llm_calls += 1
            tok_in += event.tokens.input
            tok_out += event.tokens.output
            tok_think += event.tokens.thinking
        if isinstance(event, ToolCallEvent):
            tool_calls += 1
            if i + 1 == len(events):
                if complete:
                    raise SequenceError(f"{where}: the call has no result")
                continue
            _check_pair(where, event, events[i + 1])
        if isinstance(event, ToolResultEvent) and not isinstance(events[i - 1], ToolCallEvent):
            raise SequenceError(f"{where}: a result must immediately follow its call")
    if complete and not isinstance(events[-1], FooterEvent):
        raise SequenceError("a complete trajectory ends with the footer")


def _check_pair(where: str, call: ToolCallEvent, result: TrajectoryEvent) -> None:
    if not isinstance(result, ToolResultEvent):
        raise SequenceError(f"{where}: must be followed immediately by its tool_result")
    if result.step != call.step:
        raise SequenceError(f"{where}: its result has step {result.step}, not {call.step}")
    if call.decision == "block":
        ran = result.raw is not None or result.fault_applied is not None
        if ran or result.error is None:
            raise SequenceError(f"{where}: a blocked call has an error result and never runs")


def _check_totals(footer: FooterEvent, llm: int, tool: int, tokens: tuple[int, int, int]) -> None:
    t = footer.totals
    if (t.llm_calls, t.tool_calls) != (llm, tool):
        raise SequenceError("footer totals do not match the recorded calls")
    if (t.tokens.input, t.tokens.output, t.tokens.thinking) != tokens:
        raise SequenceError("footer token totals do not match the recorded LLM calls")
