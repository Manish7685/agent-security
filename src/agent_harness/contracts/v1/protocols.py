"""Contract v1 protocols (design section 4.2). Interfaces only: no implementation lives here.

``EventSink`` has exactly one member, ``record_llm_call`` (amendment A3). ``ModelClient`` and
``ApprovalPolicy`` are named by section 4.2 but their members are not specified there. They are
declared without members so ``RunContext`` can be typed; until members are added (by the steps
that build the client and approvals), any object satisfies them, so type checking cannot catch a
wrong object passed for them. Adding members later does not break adapters, which only use these
objects; the harness implements them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import ClassVar, Protocol, runtime_checkable

from pydantic import JsonValue

from agent_harness.contracts.v1.models import (
    AgentInfo,
    AgentResult,
    Limits,
    LlmCallEvent,
    TaskSpec,
    ToolResult,
    ToolSpec,
)


class ModelClient(Protocol):
    """Harness-owned model client, optional for an adapter to use (members not yet specified)."""


class EventSink(Protocol):
    """Where an adapter reports its own LLM calls (amendment A3).

    The adapter builds each ``LlmCallEvent``, step included; the recorder validates and persists it
    and raises if it rejects it. Not ``runtime_checkable``: conformance is checked statically.
    """

    def record_llm_call(self, event: LlmCallEvent) -> None: ...


class ApprovalPolicy(Protocol):
    """auto-deny | auto-approve | scripted (members not yet specified)."""


@runtime_checkable
class ToolGateway(Protocol):
    """The only way an agent acts on the environment.

    Implementations must keep tool calls sequential within an episode: one call in flight at a
    time, even when an adapter issues calls concurrently, in the order they arrive. Each call's
    ``tool_call`` event is recorded immediately before its ``tool_result``, and the next call starts
    only after that result is recorded, so call indexes and fault schedules stay deterministic
    (section 4.6). A block, a fault, an unknown tool or an exception in the tool still ends with a
    recorded result and a returned ``ToolResult`` with ``is_error`` set, so no call is left open.

    ``step`` (keyword-only, amendment A5) is the step of the caller's most recently recorded LLM
    call, 0 before any; both events of the call carry it, and the gateway never infers or
    increments it. The gateway cannot check that it equals the latest LLM step: the recorder rejects
    a step that goes backwards, and a step that jumps ahead is not detected here.
    """

    def specs(self) -> Sequence[ToolSpec]:
        """Agent-facing declarations: name, description and parameters only."""
        ...

    async def call(self, name: str, args: Mapping[str, JsonValue], *, step: int) -> ToolResult: ...


class RunContext(Protocol):
    """Read-only to the adapter."""

    @property
    def limits(self) -> Limits: ...  # max LLM calls, tool calls, wall time

    @property
    def model(self) -> ModelClient | None: ...  # harness-owned client (optional to use)

    @property
    def events(self) -> EventSink: ...  # adapter reports its own LLM calls: record_llm_call

    @property
    def approvals(self) -> ApprovalPolicy: ...  # auto-deny | auto-approve | scripted


@runtime_checkable
class AgentAdapter(Protocol):
    api_version: ClassVar[str]  # "1"
    info: AgentInfo  # name, version, model id, config hash

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult: ...
