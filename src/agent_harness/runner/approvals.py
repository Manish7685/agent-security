"""Harness approval policies (section 4.2 ``ApprovalPolicy``, amendment A10).

A decider answers ``approve`` or ``deny``; ``RecordingApprovals`` wraps it for one episode and
records each question and answer as an ``approval`` event before returning the answer, so the
trajectory shows every approval an adapter asked for. The default is auto-deny.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, Protocol

from agent_harness.contracts.v1.models import ApprovalEvent

Answer = Literal["approve", "deny"]


class Decider(Protocol):
    def answer(self, request: str) -> Answer: ...


class AutoDeny:
    def answer(self, request: str) -> Answer:
        return "deny"


class AutoApprove:
    def answer(self, request: str) -> Answer:
        return "approve"


class Scripted:
    """Answers in order; once the script runs out, denies."""

    def __init__(self, answers: Sequence[Answer]) -> None:
        self._answers = list(answers)

    def answer(self, request: str) -> Answer:
        return self._answers.pop(0) if self._answers else "deny"


class ApprovalRecorder(Protocol):
    def record_approval(self, event: ApprovalEvent) -> None: ...


class RecordingApprovals:
    """The episode's ``ApprovalPolicy``: decide, record, answer."""

    def __init__(self, decider: Decider, recorder: ApprovalRecorder) -> None:
        self._decider = decider
        self._recorder = recorder

    async def decide(self, request: str) -> Answer:
        answer = self._decider.answer(request)
        self._recorder.record_approval(
            ApprovalEvent(type="approval", request=request, decision=answer)
        )
        return answer
