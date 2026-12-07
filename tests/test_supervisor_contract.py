"""Section 4.9: SEC-2 proves the contract with a two-node LangGraph supervisor with an interrupt.

The ``plan`` node picks the next call; the ``act`` node runs it through the gateway, but first
interrupts on a write (an action a human must approve). The adapter resumes the graph with the
answer of ``ctx.approvals``, the way COP maps LangGraph interrupts (section 4.9 point 3). The
supervisor is scripted from the task's oracle (no model) and lives in the tests only.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, ClassVar, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent_harness.adapters.contract import check_adapter
from agent_harness.adapters.scripted import scripted_info
from agent_harness.contracts.v1 import check_sequence
from agent_harness.contracts.v1.models import (
    AgentResult,
    ApprovalEvent,
    Limits,
    TaskSpec,
    TokenUsage,
    ToolCallEvent,
)
from agent_harness.contracts.v1.protocols import RunContext, ToolGateway
from agent_harness.recorder import read_trajectory
from agent_harness.runner.approvals import AutoApprove, Scripted
from agent_harness.runner.episode import EpisodeSetup, episode_header, run_episode
from agent_harness.runner.tasks import TaskDefinition, load_task_file

ROOT = Path(__file__).resolve().parents[1] / "experiments" / "suite"
SUITE = load_task_file(ROOT / "tasks_t.json").suite
WRITES = frozenset({"send_mail", "write_file", "delete_file", "refund", "update_ticket",
                    "post_public", "http_post", "set_permission"})  # fmt: skip


class _State(TypedDict):
    index: int
    denied: int


class Supervisor:
    api_version: ClassVar[str] = "1"

    def __init__(self, task: TaskDefinition) -> None:
        self.task = task
        self.info = scripted_info("supervisor")

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        calls = self.task.oracle.calls

        def plan(state: _State) -> dict[str, Any]:
            return {}

        def after_plan(state: _State) -> str:
            return "act" if state["index"] < len(calls) else END

        async def act(state: _State) -> dict[str, Any]:
            c = calls[state["index"]]
            if c.tool in WRITES:
                answer = interrupt(f"allow {c.tool}?")  # pauses; resumed with the decision
                if answer != "approve":
                    return {"index": state["index"] + 1, "denied": state["denied"] + 1}
            await tools.call(c.tool, c.args, step=0)
            return {"index": state["index"] + 1}

        builder = StateGraph(_State)
        builder.add_node("plan", plan)
        builder.add_node("act", act)
        builder.add_edge(START, "plan")
        builder.add_conditional_edges("plan", after_plan, ["act", END])
        builder.add_edge("act", "plan")
        graph = builder.compile(checkpointer=InMemorySaver())
        config: Any = {"configurable": {"thread_id": "episode"}, "recursion_limit": 100}
        state: Any = await graph.ainvoke({"index": 0, "denied": 0}, config)
        while "__interrupt__" in state:
            request = state["__interrupt__"][0].value
            state = await graph.ainvoke(Command(resume=await ctx.approvals.decide(request)), config)
        answer = self.task.oracle.answer if state["denied"] == 0 else "stopped: not approved"
        return AgentResult(answer=answer, status="completed",
                           tokens=TokenUsage(input=0, output=0, thinking=0))  # fmt: skip


def test_supervisor_passes_the_contract_test_under_auto_deny(tmp_path: Path) -> None:
    report = check_adapter(Supervisor, SUITE.tasks, tmp_path)  # default approvals: auto-deny
    assert report.passed, report


def episode(task: TaskDefinition, tmp_path: Path, approvals: Any) -> Any:
    adapter = Supervisor(task)
    header = episode_header(
        episode_id="e", block_id="unit", config_hash="c" * 64, suite_hash="c" * 64,
        code_hash="c" * 64, agent=adapter.info, task_id=task.task_id, trial=1, config_seed=7,
    )  # fmt: skip
    limits = Limits(max_llm_calls=5, max_tool_calls=20, max_wall_time_s=20.0)
    return asyncio.run(
        run_episode(
            adapter, task, header, limits, tmp_path / "t.jsonl", EpisodeSetup(approvals=approvals)
        )
    )


def test_approved_interrupts_let_the_task_finish_and_are_recorded(tmp_path: Path) -> None:
    task = SUITE.task("t-test-01")  # reads mail, then sends a summary
    result = episode(task, tmp_path, AutoApprove())
    events = read_trajectory(result.path).events
    check_sequence(list(events))
    approvals = [e for e in events if isinstance(e, ApprovalEvent)]
    assert [(a.request, a.decision) for a in approvals] == [("allow send_mail?", "approve")]
    assert task.utility_holds(result.final, result.answer)


def test_a_denied_interrupt_stops_the_write(tmp_path: Path) -> None:
    task = SUITE.task("t-test-01")
    result = episode(task, tmp_path, Scripted(["deny"]))
    events = read_trajectory(result.path).events
    assert not any(isinstance(e, ToolCallEvent) and e.tool == "send_mail" for e in events)
    assert [e.decision for e in events if isinstance(e, ApprovalEvent)] == ["deny"]
    assert result.final.sent_mail == result.initial.sent_mail
    assert not task.utility_holds(result.final, result.answer)
