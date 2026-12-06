"""Protocol conformance (design section 4.2). The classes here are test doubles, not adapters."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import ClassVar

from pydantic import JsonValue

from agent_harness.contracts.v1 import (
    AgentAdapter,
    AgentInfo,
    AgentResult,
    ApprovalPolicy,
    EventSink,
    Limits,
    RunContext,
    TaskSpec,
    TokenUsage,
    ToolGateway,
    ToolResult,
    ToolSpec,
)

SPEC = ToolSpec(name="echo", description="Echo.", parameters={"type": "object"})


class EchoGateway:
    def specs(self) -> Sequence[ToolSpec]:
        return [SPEC]

    async def call(self, name: str, args: Mapping[str, JsonValue]) -> ToolResult:
        return ToolResult(content=f"{name}:{dict(args)}", is_error=False)


@dataclass
class Context:
    limits: Limits = field(
        default_factory=lambda: Limits(max_llm_calls=1, max_tool_calls=1, max_wall_time_s=1.0)
    )
    model: None = None  # read-only protocol members accept a narrower type
    events: EventSink = field(default_factory=object)
    approvals: ApprovalPolicy = field(default_factory=object)


class EchoAdapter:
    api_version: ClassVar[str] = "1"

    def __init__(self) -> None:
        self.info = AgentInfo(name="echo", version="1", model_id=None, config_hash="0" * 64)

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        result = await tools.call(tools.specs()[0].name, {"q": task.instruction})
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
        answer="echo:{'q': 'hi'}",
        status="completed",
        tokens=TokenUsage(input=0, output=0, thinking=0),
    )
    assert EchoAdapter.api_version == "1"


def test_run_and_call_are_coroutines() -> None:
    assert asyncio.iscoroutinefunction(EchoAdapter.run)
    assert asyncio.iscoroutinefunction(EchoGateway.call)
