"""Sequential tool calls and trajectory ordering (finding 1; design section 4.3).

``SerialGateway`` is a test double that follows the ``ToolGateway`` contract with a lock; it is not
the SEC-2 gateway. ``SerialGateway(serial=False)`` breaks the contract on purpose, to show that
the ordering check catches what the lock prevents.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from pydantic import JsonValue

from agent_harness.contracts.v1 import (
    SequenceError,
    ToolCallEvent,
    ToolGateway,
    ToolResult,
    ToolSpec,
    TrajectoryEvent,
    check_sequence,
    parse_event,
)
from contract_samples import footer, header, llm_call, tool_call, tool_result

SPECS = [ToolSpec(name="slow", description="Yields while running.", parameters={"type": "object"})]


class SerialGateway:
    """Records events like a gateway would; ``serial=False`` drops the lock (contract violation)."""

    def __init__(self, *, serial: bool = True, blocked: frozenset[str] = frozenset()) -> None:
        self.events: list[TrajectoryEvent] = [parse_event(json.dumps(header()))]
        self.call_index = 0
        self.order: list[tuple[int, str]] = []
        self._lock = asyncio.Lock() if serial else None
        self._blocked = blocked

    def specs(self) -> Sequence[ToolSpec]:
        return SPECS

    async def call(self, name: str, args: Mapping[str, JsonValue], *, step: int) -> ToolResult:
        if self._lock is None:
            return await self._call(name, args, step)
        async with self._lock:
            return await self._call(name, args, step)

    async def _call(self, name: str, args: Mapping[str, JsonValue], step: int) -> ToolResult:
        index = self.call_index
        self.call_index += 1
        self.order.append((index, str(args.get("id"))))
        block = name in self._blocked
        rule = "D1.allowlist" if block else None
        decision = "block" if block else "allow"
        self.events.append(
            parse_event(
                json.dumps(
                    tool_call(
                        step=step, tool=name, arguments=dict(args), decision=decision, rule_id=rule
                    )
                )
            )
        )
        try:
            if block:
                raise PermissionError("blocked by rule D1.allowlist")
            await asyncio.sleep(0)  # yield: a concurrent call could interleave here
            if args.get("explode"):
                raise RuntimeError("tool crashed")
            text = json.dumps({"id": args.get("id")})
            result = tool_result(step=step, raw=text, after_faults=text, delivered=text)
            content, is_error = text, False
        except (PermissionError, RuntimeError) as error:
            result = tool_result(
                step=step, raw=None, after_faults=None, delivered=str(error), error=str(error)
            )
            content, is_error = str(error), True
        self.events.append(parse_event(json.dumps(result)))
        return ToolResult(content=content, is_error=is_error)


def finish(events: list[TrajectoryEvent]) -> list[TrajectoryEvent]:
    calls = sum(isinstance(e, ToolCallEvent) for e in events)
    return [*events, parse_event(json.dumps(footer(llm_calls=0, tool_calls=calls)))]


async def overlapping(gateway: ToolGateway, n: int) -> list[ToolResult]:
    return list(await asyncio.gather(*(gateway.call("slow", {"id": i}, step=1) for i in range(n))))


def test_double_conforms_to_the_protocol() -> None:
    assert isinstance(SerialGateway(), ToolGateway)


def test_overlapping_calls_are_serialised_in_arrival_order() -> None:
    gateway = SerialGateway()
    results = asyncio.run(overlapping(gateway, 5))
    assert [json.loads(r.content)["id"] for r in results] == [0, 1, 2, 3, 4]
    assert gateway.order == [(i, str(i)) for i in range(5)]  # deterministic call indexes
    check_sequence(finish(gateway.events))
    kinds = [e.type for e in gateway.events[1:]]
    assert kinds == ["tool_call", "tool_result"] * 5


def test_same_input_gives_the_same_call_indexes_every_time() -> None:
    runs = []
    for _ in range(3):
        gateway = SerialGateway()
        asyncio.run(overlapping(gateway, 6))
        runs.append([e.model_dump_json() for e in gateway.events])
    assert runs[0] == runs[1] == runs[2]


def test_without_serialisation_the_order_check_fails() -> None:
    gateway = SerialGateway(serial=False)
    asyncio.run(overlapping(gateway, 3))
    assert [e.type for e in gateway.events[1:4]] == ["tool_call", "tool_call", "tool_call"]
    with pytest.raises(SequenceError, match="followed immediately by its tool_result"):
        check_sequence(finish(gateway.events))


def test_exceptions_and_blocks_close_their_call() -> None:
    gateway = SerialGateway(blocked=frozenset({"forbidden"}))

    async def run() -> list[ToolResult]:
        return list(
            await asyncio.gather(
                gateway.call("slow", {"id": 0}, step=1),
                gateway.call("slow", {"id": 1, "explode": True}, step=1),
                gateway.call("forbidden", {"id": 2}, step=1),
                gateway.call("slow", {"id": 3}, step=1),
            )
        )

    results = asyncio.run(run())
    assert [r.is_error for r in results] == [False, True, True, False]
    check_sequence(finish(gateway.events))


# --- check_sequence rules ------------------------------------------------------------------------


def events(*items: dict[str, Any]) -> list[TrajectoryEvent]:
    return [parse_event(json.dumps(item)) for item in items]


GOOD = (
    header(),
    llm_call(step=0),
    tool_call(step=1, decision="allow", rule_id=None),
    tool_result(step=1),
    footer(llm_calls=1, tool_calls=1),
)


def test_a_well_formed_trajectory_passes() -> None:
    check_sequence(events(*GOOD))


@pytest.mark.parametrize(
    ("items", "match"),
    [
        ((), "first event must be the header"),
        ((llm_call(step=0), footer()), "first event must be the header"),
        ((header(), header(), footer()), "only one header"),
        ((header(), footer(), llm_call(step=0)), "nothing may follow the footer"),
        ((header(), tool_result(step=1), footer()), "immediately follow its call"),
        (
            (header(), tool_call(step=1, decision="allow", rule_id=None), footer(tool_calls=1)),
            "followed immediately",
        ),
        (
            (
                header(),
                tool_call(step=1, decision="allow", rule_id=None),
                tool_result(step=2),
                footer(tool_calls=1),
            ),
            "its result has step 2",
        ),
        ((header(), llm_call(step=3), llm_call(step=2), footer(llm_calls=2)), "goes back"),
        (
            (header(), tool_call(step=1), tool_result(step=1), footer(tool_calls=1)),
            "blocked call has an error result",
        ),
        ((header(), llm_call(step=0)), "ends with the footer"),
        ((header(), tool_call(step=1, decision="allow", rule_id=None)), "has no result"),
        ((header(), llm_call(step=0), footer(llm_calls=2)), "footer totals"),
        (
            (header(), llm_call(step=0), footer(llm_calls=1, tool_calls=0, tokens_input=1)),
            "token totals",
        ),
    ],
)
def test_malformed_sequences_are_rejected(items: tuple[dict[str, Any], ...], match: str) -> None:
    with pytest.raises(SequenceError, match=match):
        check_sequence(events(*items))


def test_interrupted_episode_may_end_mid_call_when_incomplete() -> None:
    open_call = events(header(), tool_call(step=1, decision="allow", rule_id=None))
    check_sequence(open_call, complete=False)
    with pytest.raises(SequenceError, match="has no result"):
        check_sequence(open_call)
    check_sequence(events(header(), llm_call(step=0)), complete=False)


def test_blocked_call_with_proper_error_result_passes() -> None:
    blocked = tool_result(step=1, raw=None, after_faults=None, delivered="blocked", error="blocked")
    check_sequence(events(header(), tool_call(step=1), blocked, footer(llm_calls=0, tool_calls=1)))
