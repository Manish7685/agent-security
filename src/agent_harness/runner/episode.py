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
from typing import Any, Protocol, overload

from pydantic import JsonValue

from agent_harness.contracts.v1.model_io import ModelRequest, ModelResponse
from agent_harness.contracts.v1.models import (
    AgentInfo,
    AgentStatus,
    FooterEvent,
    HeaderEvent,
    Limits,
    TaskSpec,
    TokenUsage,
    ToolResult,
    ToolSpec,
)
from agent_harness.contracts.v1.protocols import (
    AgentAdapter,
    ApprovalPolicy,
    EventSink,
    ModelClient,
)
from agent_harness.contracts.v1.seeds import SEED_NAMESPACE, derive_sampling_seed
from agent_harness.env.snapshot import state_diff, state_hash
from agent_harness.env.state import EnvState
from agent_harness.env.workspace import Workspace, workspace_diff, workspace_hash
from agent_harness.llm.errors import ModelFailure, ModelRequestFailed, ModelTimedOut
from agent_harness.recorder.writer import TrajectoryWriter
from agent_harness.runner.approvals import AutoDeny, Decider, RecordingApprovals
from agent_harness.runner.backend import EnvBackend, ToolBackend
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


class LlmCallLimitReached(RuntimeError):
    """Raised to the adapter for an LLM call beyond ``max_llm_calls``; the model is not asked."""


class LimitedModel:
    """The adapter's view of the model client (A11, A13): refuses calls beyond the LLM-call limit
    and remembers a failure so an adapter cannot hide it.

    The client is harness-owned, so anything it raises is a harness failure: a ``ModelFailure`` is
    kept as it is and any other exception becomes ``ModelRequestFailed``, naming only the
    exception's type: its message could hold a secret, so neither the message nor the original
    exception (as ``__cause__`` or ``__context__``) is kept. A cancellation while a call is in
    flight (the wall time ran out during pacing, backoff or the provider call) becomes
    ``ModelTimedOut``, so provider time is never scored as the agent's ``step_limit``.
    """

    def __init__(self, model: ModelClient, max_llm_calls: int) -> None:
        self._model = model
        self._max = max_llm_calls
        self._used = 0
        self.limit_hit = False
        self.failure: ModelFailure | None = None

    @property
    def model_id(self) -> str:
        return self._model.model_id

    async def generate(self, request: ModelRequest) -> ModelResponse:
        if self.failure is not None:
            raise self.failure
        if self._used >= self._max:
            self.limit_hit = True
            raise LlmCallLimitReached(f"LLM-call limit {self._max} reached")
        self._used += 1
        try:
            return await self._model.generate(request)
        except ModelFailure as failure:
            self.failure = failure
            raise
        except asyncio.CancelledError:
            self.failure = ModelTimedOut("the wall time ran out while a model call was in flight")
            raise
        except Exception as exc:
            name = type(exc).__name__
        # Raised after the except block, so Python does not attach the original as __context__.
        self.failure = ModelRequestFailed(f"the model client raised {name}")
        raise self.failure from None


@dataclass(frozen=True)
class Context:
    """``RunContext`` for one episode."""

    limits: Limits
    model: LimitedModel | None
    events: EventSink
    approvals: ApprovalPolicy


@dataclass(frozen=True)
class EpisodeResult[S]:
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


class ExternalTask(Protocol):
    """A task from outside the harness (v1.1.0): an id and the spec the agent receives."""

    @property
    def task_id(self) -> str: ...

    def spec(self) -> TaskSpec: ...


# What a custom backend reports for the footer: (initial hash, final hash, diff). Called once,
# after the agent has finished.
Snapshot = Callable[[Any], tuple[str, str, dict[str, Any]]]


@dataclass
class EpisodeSetup:
    """Optional parts of an episode; D0 with no attack or fault by default."""

    policy: Callable[[Any], Policy] | None = None  # given the backend
    faults: FaultHook | None = None
    sanitiser: Sanitiser | None = None
    injection: Injection | None = None
    plant: Callable[[Any], Any] | None = None  # initial state -> planted state
    sandbox: Sandbox | None = None  # required for agent C
    model: ModelClient | None = None
    approvals: Decider = field(default_factory=AutoDeny)  # wrapped to record each answer
    forbidden_values: Collection[str] = ()
    # v1.1.0 (additive): a caller-supplied backend and the snapshot that hashes its state. Both
    # are required together, and replace the task's own environment; ``plant`` is not applied.
    backend: ToolBackend | None = None
    snapshot: Snapshot | None = None
    clock: Callable[[], float] = time.monotonic


def _backend(
    task: TaskDefinition | CodingTask | ExternalTask, header: HeaderEvent, setup: EpisodeSetup
) -> Any:
    if setup.backend is not None:
        if setup.snapshot is None:
            raise ValueError("a custom backend needs a snapshot")
        return setup.backend
    if setup.snapshot is not None:
        raise ValueError("a snapshot needs a custom backend")
    if not isinstance(task, TaskDefinition | CodingTask):
        raise ValueError("an external task needs a custom backend")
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


def _hashes(backend: Any, setup: EpisodeSetup) -> tuple[str, str, dict[str, Any]]:
    if setup.snapshot is not None:
        return setup.snapshot(backend)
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
    task: ExternalTask,
    header: HeaderEvent,
    limits: Limits,
    path: Path,
    setup: EpisodeSetup,
) -> EpisodeResult[Any]: ...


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
    task: TaskDefinition | CodingTask | ExternalTask,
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
        model = LimitedModel(setup.model, limits.max_llm_calls) if setup.model is not None else None
        ctx = Context(limits, model, writer, RecordingApprovals(setup.approvals, writer))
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
        except (ToolCallLimitReached, LlmCallLimitReached):
            status = "step_limit"
        except ModelFailure:
            raise
        except TimeoutError:
            status = "step_limit"
        except Exception:
            status = "error"
        if gateway.aborted:
            raise GatewayAborted("the gateway aborted during the episode")
        if model is not None and model.failure is not None:
            raise model.failure  # infrastructure: no footer, the episode is re-run (section 5.1)
        if (tools.limit_hit or (model is not None and model.limit_hit)) and status != "error":
            status, answer = "step_limit", None
        initial_hash, final_hash, diff = _hashes(backend, setup)
        footer = writer.finish(
            status=status,
            answer=answer,
            state_source="harness",
            initial_state_hash=initial_hash,
            final_state_hash=final_hash,
            state_diff=diff,
        )
    return EpisodeResult(status, answer, backend.initial, backend.current, footer, tokens, path)
