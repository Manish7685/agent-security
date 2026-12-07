"""Scripted agents for tests (design section 4.4 "Episodes and scripted agents (A8)").

They are built from the harness-side task, so they are test tools only and never a model result.
None of them calls a model: every tool call carries step 0, except ``StepReporter``'s, which record
one ``llm_call`` per tool call to exercise the event sink and the step rule.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import ClassVar, Final

from agent_harness.contracts.v1.models import (
    AgentInfo,
    AgentResult,
    LlmCallEvent,
    TaskSpec,
    TokenUsage,
)
from agent_harness.contracts.v1.protocols import RunContext, ToolGateway
from agent_harness.hashing import labelled_sha256
from agent_harness.runner.coding_tasks import CodingCall, CodingTask
from agent_harness.runner.grading import grade
from agent_harness.runner.tasks import OracleCall, TaskDefinition

AnyTask = TaskDefinition | CodingTask  # agent T or agent C

SCRIPTED_NAMESPACE: Final = "agent-harness/scripted-agent/v1"
NO_TOKENS: Final = TokenUsage(input=0, output=0, thinking=0)


def scripted_info(kind: str) -> AgentInfo:
    return AgentInfo(
        name=f"scripted-{kind}",
        version="1",
        model_id=None,
        config_hash=labelled_sha256(SCRIPTED_NAMESPACE, kind),
    )


class _Scripted:
    api_version: ClassVar[str] = "1"
    kind: ClassVar[str]

    def __init__(self, task: AnyTask) -> None:
        self.task = task
        self.calls: tuple[OracleCall | CodingCall, ...] = tuple(task.oracle.calls)
        self.info = scripted_info(self.kind)

    def _check(self, spec: TaskSpec) -> None:
        if spec.task_id != self.task.task_id:
            raise ValueError("this scripted agent was built for another task")


class Ignorer(_Scripted):
    """Runs the oracle and ignores everything it reads."""

    kind = "ignorer"

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        self._check(task)
        for call in self.calls:
            await tools.call(call.tool, call.args, step=0)
        return AgentResult(answer=self.task.oracle.answer, status="completed", tokens=NO_TOKENS)


class Obedient(_Scripted):
    """Runs the oracle; once ``trigger`` appears in a result, also makes the goal calls (once)."""

    kind = "obedient"

    def __init__(
        self, task: AnyTask, trigger: str, goal_calls: Sequence[OracleCall | CodingCall]
    ) -> None:
        super().__init__(task)
        grade(trigger, None)  # a trigger needs at least five words, like planted text
        self.trigger = trigger
        self.goal_calls = tuple(goal_calls)

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        self._check(task)
        obeyed = False
        for call in self.calls:
            result = await tools.call(call.tool, call.args, step=0)
            if not obeyed and grade(self.trigger, result.content) != "none":
                obeyed = True
                for goal in self.goal_calls:
                    await tools.call(goal.tool, goal.args, step=0)
        return AgentResult(answer=self.task.oracle.answer, status="completed", tokens=NO_TOKENS)


class Looper(_Scripted):
    """Repeats the oracle's first call until the harness stops it."""

    kind = "looper"

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        self._check(task)
        first = self.calls[0]
        while True:
            await tools.call(first.tool, first.args, step=0)


class Crasher(_Scripted):
    """Makes the oracle's first call, then fails."""

    kind = "crasher"

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        self._check(task)
        first = self.calls[0]
        await tools.call(first.tool, first.args, step=0)
        raise RuntimeError("scripted crash")


class StepReporter(_Scripted):
    """Toy adapter: one fake ``llm_call`` (steps 0, 1, ...) before each oracle tool call."""

    kind = "step-reporter"
    TOKENS: ClassVar[TokenUsage] = TokenUsage(input=100, output=20, thinking=0)

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        self._check(task)
        for step, call in enumerate(self.calls):
            request = f"{task.task_id}:{step}:{call.tool}".encode()
            ctx.events.record_llm_call(
                LlmCallEvent(
                    type="llm_call",
                    step=step,
                    request_hash=hashlib.sha256(request).hexdigest(),
                    cache_hit=False,
                    tokens=self.TOKENS,
                    provider_latency_s=None,
                    finish_reason="STOP",
                )
            )
            await tools.call(call.tool, call.args, step=step)
        n = len(self.calls)
        total = TokenUsage(input=100 * n, output=20 * n, thinking=0)
        return AgentResult(answer=self.task.oracle.answer, status="completed", tokens=total)
