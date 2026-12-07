"""What an adapter sends to and gets from the harness-owned ``ModelClient`` (section 4.2, A10).

Provider-neutral and close to Gemini's shape: a request is a system instruction, the conversation
as turns of parts, and the agent-facing tool specs; the client adds the model id, generation
settings and the sampling seed, so the complete request (and its cache key's ``request_hash``) is
the client's. A response carries the model's parts and the metadata the adapter needs for its
``llm_call`` event, so the adapter builds that event without knowing the provider. Some providers
attach opaque data to parts (Gemini's thought signatures and call ids); an adapter keeps the
model's parts unchanged in later turns so that data goes back as the provider requires.
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from agent_harness.contracts.v1.models import (
    ContractModel,
    Identifier,
    JsonObject,
    LlmCallEvent,
    Sha256,
    TokenUsage,
    ToolSpec,
)


class TextPart(ContractModel):
    kind: Literal["text"]
    text: str
    signature: str | None = None  # opaque provider data (base64); send back unchanged


class CallPart(ContractModel):
    """A tool call the model asked for; the gateway decides whether the tool exists."""

    kind: Literal["call"]
    name: str
    args: JsonObject
    id: str | None = None  # the provider's call id, echoed in the matching ResultPart
    signature: str | None = None  # opaque provider data (base64); send back unchanged


class ResultPart(ContractModel):
    """A delivered tool result fed back to the model (``ToolResult.content`` and ``is_error``)."""

    kind: Literal["result"]
    name: str
    content: str
    is_error: bool
    call_id: str | None = None  # CallPart.id of the call this answers


Part = Annotated[TextPart | CallPart | ResultPart, Field(discriminator="kind")]
ModelPart = Annotated[TextPart | CallPart, Field(discriminator="kind")]


class Turn(ContractModel):
    """``user`` turns hold text and tool results; ``model`` turns hold text and tool calls."""

    role: Literal["user", "model"]
    parts: Annotated[tuple[Part, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        wrong = CallPart if self.role == "user" else ResultPart
        if any(isinstance(p, wrong) for p in self.parts):
            raise ValueError(f"a {self.role} turn cannot hold a {wrong.__name__}")
        return self


class ModelRequest(ContractModel):
    system: str
    turns: Annotated[tuple[Turn, ...], Field(min_length=1)]
    tools: tuple[ToolSpec, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.turns[0].role != "user":
            raise ValueError("the first turn must be the user's")
        return self


class ModelResponse(ContractModel):
    """One model call's outcome. ``parts`` may be empty (for example a blocked response)."""

    parts: tuple[ModelPart, ...]
    finish_reason: Identifier | None
    tokens: TokenUsage
    cache_hit: bool
    request_hash: Sha256
    provider_latency_s: Annotated[float, Field(ge=0)] | None

    @property
    def calls(self) -> tuple[CallPart, ...]:
        return tuple(p for p in self.parts if isinstance(p, CallPart))

    @property
    def text(self) -> str:
        return "".join(p.text for p in self.parts if isinstance(p, TextPart))

    def llm_call_event(self, step: int) -> LlmCallEvent:
        """The event the adapter records for this call; the caller assigns ``step`` (A3)."""
        return LlmCallEvent(
            type="llm_call",
            step=step,
            request_hash=self.request_hash,
            cache_hit=self.cache_hit,
            tokens=self.tokens,
            provider_latency_s=self.provider_latency_s,
            finish_reason=self.finish_reason,
        )
