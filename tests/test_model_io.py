"""ModelClient request and response types (section 4.2, amendment A10)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent_harness.contracts.v1.model_io import (
    CallPart,
    ModelRequest,
    ModelResponse,
    ResultPart,
    TextPart,
    Turn,
)
from agent_harness.contracts.v1.models import LlmCallEvent, TokenUsage

T = TextPart(kind="text", text="hi")
C = CallPart(kind="call", name="list_mail", args={})
R = ResultPart(kind="result", name="list_mail", content="{}", is_error=False)
TOKENS = TokenUsage(input=3, output=2, thinking=1)


def test_turn_roles_hold_only_their_parts() -> None:
    Turn(role="user", parts=(T, R))
    Turn(role="model", parts=(T, C))
    with pytest.raises(ValidationError, match="user turn cannot hold a CallPart"):
        Turn(role="user", parts=(C,))
    with pytest.raises(ValidationError, match="model turn cannot hold a ResultPart"):
        Turn(role="model", parts=(R,))
    with pytest.raises(ValidationError):
        Turn(role="user", parts=())


def test_request_starts_with_the_user() -> None:
    ModelRequest(system="s", turns=(Turn(role="user", parts=(T,)),), tools=())
    with pytest.raises(ValidationError, match="first turn"):
        ModelRequest(system="s", turns=(Turn(role="model", parts=(T,)),), tools=())
    with pytest.raises(ValidationError):
        ModelRequest(system="s", turns=(), tools=())


def test_response_helpers_and_llm_call_event() -> None:
    response = ModelResponse(
        parts=(T, C, TextPart(kind="text", text=" there")),
        finish_reason="STOP",
        tokens=TOKENS,
        cache_hit=True,
        request_hash="a" * 64,
        provider_latency_s=None,
    )
    assert response.calls == (C,) and response.text == "hi there"
    assert response.llm_call_event(4) == LlmCallEvent(
        type="llm_call", step=4, request_hash="a" * 64, cache_hit=True, tokens=TOKENS,
        provider_latency_s=None, finish_reason="STOP",
    )  # fmt: skip
    with pytest.raises(ValidationError):
        ModelResponse(parts=(R,), finish_reason=None, tokens=TOKENS, cache_hit=False,  # type: ignore[arg-type]
                      request_hash="a" * 64, provider_latency_s=None)  # fmt: skip
    with pytest.raises(ValidationError):
        ModelResponse(parts=(), finish_reason=None, tokens=TOKENS, cache_hit=False,
                      request_hash="A" * 64, provider_latency_s=-1.0)  # fmt: skip


def test_results_round_trip_through_json() -> None:
    turn = Turn(role="user", parts=(T, R))
    assert Turn.model_validate_json(turn.model_dump_json()) == turn
