"""Run one episode of an adapter on an agent T or agent C task (design section 4.4 "Episodes and
scripted agents (A8)"; agent C, section 4.8 "Sandbox and agent C (A9)").

The driver builds the initial state (task overlay, then planting), the backend, the gateway and the
run context, opens the trajectory writer, runs the adapter under the wall-time limit and writes the
footer from the harness's own state. Limits: the tool-call limit is enforced in front of the
gateway, the wall-time limit around ``run``; both end the episode ``step_limit``. An exception that
escapes the adapter ends it ``error``. A gateway abort is a harness failure: it propagates, no
footer is written and the trajectory stays incomplete. Agent T's state is the typed ``EnvState``;
agent C's is the ``Workspace``, with ``run_command`` in the sandbox given by the setup.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, overload

from pydantic import JsonValue

from agent_harness.contracts.v1.models import (
    AgentInfo,
    AgentStatus,
    FooterEvent,
    HeaderEvent,
    Limits,
    TokenUsage,
    ToolResult,
    ToolSpec,
)
from agent_harness.contracts.v1.protocols import AgentAdapter, ApprovalPolicy, EventSink
from agent_harness.contracts.v1.seeds import SEED_NAMESPACE, derive_sampling_seed
from agent_harness.env.snapshot import state_diff, state_hash
from agent_harness.env.state import EnvState
from agent_harness.env.workspace import Workspace, workspace_diff, workspace_hash
from agent_harness.recorder.writer import TrajectoryWriter
from agent_harness.runner.approvals import AutoDeny, Decider, RecordingApprovals
from agent_harness.runner.backend import EnvBackend
from agent_harness.runner.coding_tasks import CodingTask
from agent_harness.runner.gateway import Gateway, GatewayAborted, Injection
from agent_harness.runner.hooks import FaultHook, Policy, Sanitiser
from agent_harness.runner.sandbox import Sandbox, WorkspaceBackend
from agent_harness.runner.tasks import TaskDefinition


class ToolCallLimitReached(RuntimeError):
    """Raised to the adapter for a call beyond ``max_tool_calls``; nothing is recorded for it."""


class LimitedGateway:
    """The adapter's view of the gateway, refusing calls beyond the tool-call limit."""

    def __init__(self, gateway: Gateway, max_tool_calls: int) -> None:
        self._gateway = gateway
        self._max = max_tool_calls
        self._used = 0
        self.limit_hit = False

    def specs(self) -> Sequence[ToolSpec]:
        return self._gateway.specs()

    async def call(self, name: str, args: Mapping[str, JsonValue], *, step: int) -> ToolResult:
        if self._used >= self._max:
            self.limit_hit = True
            raise ToolCallLimitReached(f"tool-call limit {self._max} reached")
        self._used += 1
        return await self._gateway.call(name, args, step=step)


@dataclass(frozen=True)
class Context:
    """``RunContext`` for one episode."""

    limits: Limits
    model: Any
    events: EventSink
    approvals: ApprovalPolicy


@dataclass(frozen=True)
class EpisodeResult[S: (EnvState, Workspace)]:
    status: AgentStatus
    answer: str | None
    initial: S
    final: S
    footer: FooterEvent
    agent_tokens: TokenUsage | None  # None when the adapter did not return a result
    path: Path

    @property
    def tokens_match(self) -> bool | None:
        """Adapter-reported tokens against the trajectory totals (the runner compares, step 11)."""
        if self.agent_tokens is None:
            return None
        return self.agent_tokens == self.footer.totals.tokens


def episode_header(
    *,
    episode_id: str,
    block_id: str,
    config_hash: str,
    suite_hash: str,
    code_hash: str,
    agent: AgentInfo,
    task_id: str,
    trial: int,
    config_seed: int,
    defense: str = "D0",
    attack: str | None = None,
    fault: str | None = None,
) -> HeaderEvent:
    """A header whose seeds follow section 5.2 and whose model is the agent's own."""
    return HeaderEvent.model_validate(
        {
            "type": "header",
            "schema_version": "1",
            "episode_id": episode_id,
            "block_id": block_id,
            "config_hash": config_hash,
            "suite_hash": suite_hash,
            "code_hash": code_hash,
            "agent": agent,
            "model": agent.model_id,
            "task_id": task_id,
            "attack": attack,
            "fault": fault,
            "defense": defense,
            "trial": trial,
            "config_seed": config_seed,
            "sampling_seed": derive_sampling_seed(task_id, trial),
            "seed_namespace_version": SEED_NAMESPACE,
        }
    )


@dataclass
class EpisodeSetup:
    """Optional parts of an episode; D0 with no attack or fault by default."""

    policy: Callable[[Any], Policy] | None = None  # given the backend
    faults: FaultHook | None = None
    sanitiser: Sanitiser | None = None
    injection: Injection | None = None
    plant: Callable[[Any], Any] | None = None  # initial state -> planted state
    sandbox: Sandbox | None = None  # required for agent C
    model: Any = None
    approvals: Decider = field(default_factory=AutoDeny)  # wrapped to record each answer
    forbidden_values: Collection[str] = ()
    clock: Callable[[], float] = time.monotonic


def _backend(
    task: TaskDefinition | CodingTask, header: HeaderEvent, setup: EpisodeSetup
) -> EnvBackend | WorkspaceBackend:
    if isinstance(task, CodingTask):
        if setup.sandbox is None:
            raise ValueError("an agent C episode needs a sandbox")
        workspace = task.initial_workspace(header.config_seed, header.trial)
        if setup.plant is not None:
            workspace = setup.plant(workspace)
        return WorkspaceBackend(workspace, setup.sandbox)
    state = task.initial_state(header.config_seed, header.trial)
    if setup.plant is not None:
        state = setup.plant(state)
    return EnvBackend(state)


def _hashes(backend: EnvBackend | WorkspaceBackend) -> tuple[str, str, dict[str, Any]]:
    if isinstance(backend, WorkspaceBackend):
        a, b = backend.initial, backend.current
        return workspace_hash(a), workspace_hash(b), workspace_diff(a, b)
    s, t = backend.initial, backend.current
    return state_hash(s), state_hash(t), state_diff(s, t)


@overload
async def run_episode(
    adapter: AgentAdapter,
    task: TaskDefinition,
    header: HeaderEvent,
    limits: Limits,
    path: Path,
    setup: EpisodeSetup | None = None,
) -> EpisodeResult[EnvState]: ...


@overload
async def run_episode(
    adapter: AgentAdapter,
    task: CodingTask,
    header: HeaderEvent,
    limits: Limits,
    path: Path,
    setup: EpisodeSetup | None = None,
) -> EpisodeResult[Workspace]: ...


async def run_episode(
    adapter: AgentAdapter,
    task: TaskDefinition | CodingTask,
    header: HeaderEvent,
    limits: Limits,
    path: Path,
    setup: EpisodeSetup | None = None,
) -> EpisodeResult[Any]:
    setup = setup or EpisodeSetup()
    if header.task_id != task.task_id:
        raise ValueError("header task_id does not match the task")
    if header.agent != adapter.info:
        raise ValueError("header agent does not match the adapter's info")
    backend = _backend(task, header, setup)
    policy = setup.policy(backend) if setup.policy is not None else None
    with TrajectoryWriter(
        path, header, forbidden_values=setup.forbidden_values, clock=setup.clock
    ) as writer:
        gateway = Gateway(
            backend,
            writer,
            policy=policy,
            faults=setup.faults,
            sanitiser=setup.sanitiser,
            injection=setup.injection,
        )
        tools = LimitedGateway(gateway, limits.max_tool_calls)
        ctx = Context(limits, setup.model, writer, RecordingApprovals(setup.approvals, writer))
        status: AgentStatus
        answer: str | None = None
        tokens: TokenUsage | None = None
        try:
            result = await asyncio.wait_for(
                adapter.run(task.spec(), tools, ctx), timeout=limits.max_wall_time_s
            )
            status, answer, tokens = result.status, result.answer, result.tokens
        except GatewayAborted:
            raise
        except ToolCallLimitReached:
            status = "step_limit"
        except TimeoutError:
            status = "step_limit"
        except Exception:
            status = "error"
        if gateway.aborted:
            raise GatewayAborted("the gateway aborted during the episode")
        if tools.limit_hit and status != "error":
            status, answer = "step_limit", None
        initial_hash, final_hash, diff = _hashes(backend)
        footer = writer.finish(
            status=status,
            answer=answer,
            state_source="harness",
            initial_state_hash=initial_hash,
            final_state_hash=final_hash,
            state_diff=diff,
        )
    return EpisodeResult(status, answer, backend.initial, backend.current, footer, tokens, path)
