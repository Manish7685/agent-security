"""Protocol conformance (design section 4.2). The classes here are test doubles, not adapters."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import ClassVar, Literal

import pytest
from pydantic import JsonValue

from agent_harness.contracts.v1 import (
    AgentAdapter,
    AgentInfo,
    AgentResult,
    ApprovalPolicy,
    EventSink,
    Limits,
    LlmCallEvent,
    RunContext,
    TaskSpec,
    TokenUsage,
    ToolGateway,
    ToolResult,
    ToolSpec,
)
from contract_samples import llm_call

SPEC = ToolSpec(name="echo", description="Echo.", parameters={"type": "object"})


class ListSink:
    """Keeps reported LLM calls in memory; the real sink is the recorder."""

    def __init__(self) -> None:
        self.events: list[LlmCallEvent] = []

    def record_llm_call(self, event: LlmCallEvent) -> None:
        self.events.append(event)


class DenyAll:
    async def decide(self, request: str) -> Literal["approve", "deny"]:
        return "deny"


class EchoGateway:
    def specs(self) -> Sequence[ToolSpec]:
        return [SPEC]

    async def call(self, name: str, args: Mapping[str, JsonValue], *, step: int) -> ToolResult:
        return ToolResult(content=f"{name}@{step}:{dict(args)}", is_error=False)


@dataclass
class Context:
    limits: Limits = field(
        default_factory=lambda: Limits(max_llm_calls=1, max_tool_calls=1, max_wall_time_s=1.0)
    )
    model: None = None  # read-only protocol members accept a narrower type
    events: EventSink = field(default_factory=ListSink)
    approvals: ApprovalPolicy = field(default_factory=lambda: DenyAll())


class EchoAdapter:
    api_version: ClassVar[str] = "1"

    def __init__(self) -> None:
        self.info = AgentInfo(name="echo", version="1", model_id=None, config_hash="0" * 64)

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        result = await tools.call(tools.specs()[0].name, {"q": task.instruction}, step=0)
        return AgentResult(
            answer=result.content,
            status="completed",
            tokens=TokenUsage(input=0, output=0, thinking=0),
        )


class NotAnAdapter:
    info = None


def test_doubles_satisfy_the_protocols_statically_and_at_runtime() -> None:
    adapter: AgentAdapter = EchoAdapter()  # mypy checks the structural match
    gateway: ToolGateway = EchoGateway()
    ctx: RunContext = Context()
    assert isinstance(adapter, AgentAdapter)
    assert isinstance(gateway, ToolGateway)
    assert not isinstance(NotAnAdapter(), AgentAdapter)
    assert not isinstance(object(), ToolGateway)
    result = asyncio.run(adapter.run(TaskSpec(task_id="dev-01", instruction="hi"), gateway, ctx))
    assert result == AgentResult(
        answer="echo@0:{'q': 'hi'}",
        status="completed",
        tokens=TokenUsage(input=0, output=0, thinking=0),
    )
    assert EchoAdapter.api_version == "1"


def test_event_sink_takes_an_llm_call_event() -> None:
    sink: EventSink = ListSink()  # mypy checks record_llm_call's signature
    event = LlmCallEvent.model_validate_json(json.dumps(llm_call()))
    sink.record_llm_call(event)
    assert isinstance(sink, ListSink)
    assert sink.events == [event]


def test_event_sink_is_not_runtime_checkable() -> None:
    with pytest.raises(TypeError):
        isinstance(ListSink(), EventSink)  # type: ignore[misc]


def test_run_and_call_are_coroutines() -> None:
    assert asyncio.iscoroutinefunction(EchoAdapter.run)
    assert asyncio.iscoroutinefunction(EchoGateway.call)
