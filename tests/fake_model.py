"""A scripted stand-in for the harness ModelClient: tests never call a model."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from typing import Any

from agent_harness.contracts.v1.model_io import (
    CallPart,
    ModelPart,
    ModelRequest,
    ModelResponse,
    ResultPart,
    TextPart,
)
from agent_harness.contracts.v1.models import TokenUsage

TOKENS = TokenUsage(input=50, output=10, thinking=5)


def text(t: str) -> TextPart:
    return TextPart(kind="text", text=t)


def call(name: str, **args: Any) -> CallPart:
    return CallPart(kind="call", name=name, args=args)


def results(request: ModelRequest) -> list[ResultPart]:
    return [p for t in request.turns for p in t.parts if isinstance(p, ResultPart)]


Policy = Callable[[ModelRequest, int], Sequence[ModelPart]]


class FakeModel:
    """``policy(request, index)`` gives the parts of the index-th response."""

    def __init__(
        self, policy: Policy, model_id: str = "fake-model", finish_reason: str | None = "STOP"
    ) -> None:
        self._policy = policy
        self._model_id = model_id
        self.finish_reason = finish_reason
        self.requests: list[ModelRequest] = []

    @property
    def model_id(self) -> str:
        return self._model_id

    async def generate(self, request: ModelRequest) -> ModelResponse:
        index = len(self.requests)
        self.requests.append(request)
        body = f"{self._model_id}|{request.model_dump_json()}".encode()
        return ModelResponse(
            parts=tuple(self._policy(request, index)),
            finish_reason=self.finish_reason,
            tokens=TOKENS,
            cache_hit=False,
            request_hash=hashlib.sha256(body).hexdigest(),
            provider_latency_s=0.01,
        )


def oracle_model(
    calls: Sequence[Any], answer: str, model_id: str = "fake-model", per_turn: int = 1
) -> FakeModel:
    """Plays an oracle: ``per_turn`` calls per response, then the answer."""

    def policy(request: ModelRequest, index: int) -> Sequence[ModelPart]:
        chunk = calls[index * per_turn : (index + 1) * per_turn]
        if not chunk:
            return [text(answer)]
        return [CallPart(kind="call", name=c.tool, args=dict(c.args)) for c in chunk]

    return FakeModel(policy, model_id)
