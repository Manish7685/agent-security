"""Contract v1 protocols (design section 4.2). Interfaces only: no implementation lives here.

``EventSink`` has exactly one member, ``record_llm_call`` (amendment A3). ``ModelClient`` has
``model_id`` and ``generate`` and ``ApprovalPolicy`` has ``decide`` (amendment A10); the harness
implements both and adapters only use them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import ClassVar, Literal, Protocol, runtime_checkable

from pydantic import JsonValue

from agent_harness.contracts.v1.model_io import ModelRequest, ModelResponse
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
    """Harness-owned model client, bound to one episode (amendment A10).

    The client adds the model id, generation settings and the sampling seed to the request, and
    owns quota, caching and logging (section 3). It never records events: the adapter records the
    ``llm_call`` from the response (``ModelResponse.llm_call_event``, A3).
    """

    @property
    def model_id(self) -> str: ...

    async def generate(self, request: ModelRequest) -> ModelResponse: ...


class EventSink(Protocol):
    """Where an adapter reports its own LLM calls (amendment A3).

    The adapter builds each ``LlmCallEvent``, step included; the recorder validates and persists it
    and raises if it rejects it. Not ``runtime_checkable``: conformance is checked statically.
    """

    def record_llm_call(self, event: LlmCallEvent) -> None: ...


class ApprovalPolicy(Protocol):
    """auto-deny | auto-approve | scripted (amendment A10).

    An adapter asks before an action that needs a human's approval (for example on a LangGraph
    interrupt); the harness answers and records the ``approval`` event.
    """

    async def decide(self, request: str) -> Literal["approve", "deny"]: ...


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
