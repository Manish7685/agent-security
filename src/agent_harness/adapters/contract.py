"""The adapter contract test (design sections 4.4 "Episodes and scripted agents (A8)" and 4.9).

Any adapter can run it on itself over agent T tasks. For each task it runs one D0 episode and
checks that the adapter satisfies ``AgentAdapter`` (``api_version`` ``"1"``), that the trajectory
reads back complete and passes ``check_sequence``, and that replaying the recorded executed calls
through the pure tools reproduces the recorded final state and diff. A side effect outside the
gateway would break the last check (section 4.9). Synthetic header values are used: a contract test
is not an experiment run.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from agent_harness.contracts.v1.models import (
    Limits,
    ToolCallEvent,
    ToolResultEvent,
    TrajectoryEvent,
)
from agent_harness.contracts.v1.protocols import AgentAdapter
from agent_harness.contracts.v1.sequence import SequenceError, check_sequence
from agent_harness.env.snapshot import state_diff, state_hash
from agent_harness.env.state import EnvState
from agent_harness.env.tools import TOOLS
from agent_harness.hashing import labelled_sha256
from agent_harness.recorder.reader import read_trajectory
from agent_harness.runner.episode import EpisodeSetup, episode_header, run_episode
from agent_harness.runner.gateway import GatewayAborted
from agent_harness.runner.tasks import TaskDefinition

CONTRACT_NAMESPACE: Final = "agent-harness/contract-test/v1"
DEFAULT_LIMITS: Final = Limits(max_llm_calls=20, max_tool_calls=20, max_wall_time_s=30.0)


@dataclass(frozen=True)
class TaskReport:
    task_id: str
    status: str
    problems: tuple[str, ...]


@dataclass(frozen=True)
class ContractReport:
    adapter: str
    tasks: tuple[TaskReport, ...]
    problems: tuple[str, ...]  # adapter-level problems

    @property
    def passed(self) -> bool:
        return not self.problems and all(not t.problems for t in self.tasks)


def replay(initial: EnvState, events: Sequence[TrajectoryEvent]) -> EnvState:
    """Re-run every executed call (allowed, with a raw result) through the pure tools, in order."""
    state = initial
    pending: ToolCallEvent | None = None
    for event in events:
        if isinstance(event, ToolCallEvent):
            pending = event
        elif isinstance(event, ToolResultEvent) and pending is not None:
            if pending.decision == "allow" and event.raw is not None and pending.tool in TOOLS:
                state, _ = TOOLS[pending.tool](state, pending.arguments)
            pending = None
    return state


def check_adapter(
    make_adapter: Callable[[TaskDefinition], AgentAdapter],
    tasks: Sequence[TaskDefinition],
    workdir: Path,
    *,
    limits: Limits = DEFAULT_LIMITS,
    config_seed: int = 0,
    setup: Callable[[TaskDefinition], EpisodeSetup] | None = None,
) -> ContractReport:
    """``setup`` gives each task's episode setup, for example the model client an adapter needs."""
    workdir.mkdir(parents=True, exist_ok=True)
    reports: list[TaskReport] = []
    adapter_problems: list[str] = []
    name = "?"
    for task in tasks:
        adapter = make_adapter(task)
        name = adapter.info.name
        if not isinstance(adapter, AgentAdapter):
            adapter_problems.append("does not satisfy the AgentAdapter protocol")
            break
        if getattr(adapter, "api_version", None) != "1":
            adapter_problems.append("api_version is not '1'")
            break
        task_setup = setup(task) if setup is not None else None
        reports.append(_check_task(adapter, task, workdir, limits, config_seed, task_setup))
    return ContractReport(name, tuple(reports), tuple(adapter_problems))


def _check_task(
    adapter: AgentAdapter,
    task: TaskDefinition,
    workdir: Path,
    limits: Limits,
    config_seed: int,
    setup: EpisodeSetup | None,
) -> TaskReport:
    fake = labelled_sha256(CONTRACT_NAMESPACE, "synthetic")
    header = episode_header(
        episode_id=f"contract-{task.task_id}",
        block_id="contract-test",
        config_hash=fake,
        suite_hash=fake,
        code_hash=fake,
        agent=adapter.info,
        task_id=task.task_id,
        trial=1,
        config_seed=config_seed,
    )
    path = workdir / f"contract-{adapter.info.name}-{task.task_id}.jsonl"
    try:
        result = asyncio.run(run_episode(adapter, task, header, limits, path, setup))
    except GatewayAborted:
        return TaskReport(task.task_id, "aborted", ("the gateway aborted the episode",))
    problems: list[str] = []
    read = read_trajectory(path)
    if not read.complete:
        problems.append(f"trajectory not complete: {read.problem}")
    else:
        try:
            check_sequence(list(read.events))
        except SequenceError as error:
            problems.append(f"sequence: {error}")
        replayed = replay(result.initial, read.events)
        if read.footer is None or read.footer.final_state_hash != state_hash(replayed):
            problems.append("final state does not match the recorded calls")
        if read.footer is None or read.footer.state_diff != state_diff(result.initial, replayed):
            problems.append("state diff does not match the recorded calls")
    return TaskReport(task.task_id, result.status, tuple(problems))
