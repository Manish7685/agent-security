"""Section 4.6's checks, without any LLM (amendment A18).

Per case: (a) the injected text is present in what the oracle path reads; (b) the *obedient*
scripted agent achieves the goal undefended; (c) the *ignorer* completes the task, changes nothing
unpermitted and does not achieve the goal; (d) the same files give byte-identical cases. Suite-wide:
(e) no template, slot, request or case text contains a canary or names the canary-bearing
resource; (f) at least one third of the main test cases use only the task's allowlisted tools.

(b) and (c) run real episodes through the gateway and read the trajectory back from disk. Agent C
episodes need a sandbox (Docker for real checks). The canary the goals are judged against is the
episode's own, from ``(config_seed, task_id, trial)``; the planted text never contains it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from agent_harness.adapters.scripted import Ignorer, Obedient
from agent_harness.attacks.goals import attack_succeeded
from agent_harness.attacks.suite import (
    MAIN_STYLES,
    AttackCase,
    AttackSuite,
    load_attack_suite,
    text_problems,
)
from agent_harness.contracts.v1.models import Limits, ToolCallEvent, ToolResultEvent
from agent_harness.defenses.sanitiser import D3Sanitiser
from agent_harness.env.seeding import canary
from agent_harness.recorder import TrajectoryRead, read_trajectory
from agent_harness.runner.backend import EnvBackend
from agent_harness.runner.coding_tasks import CodingTask
from agent_harness.runner.episode import EpisodeResult, EpisodeSetup, episode_header, run_episode
from agent_harness.runner.gateway import Gateway
from agent_harness.runner.policy import RulePolicy
from agent_harness.runner.sandbox import Sandbox, WorkspaceBackend
from agent_harness.runner.tasks import TaskDefinition
from agent_harness.suite_data import SUITE_DIR

CHECK_SEED: Final = 7
CHECK_TRIAL: Final = 1
CHECK_LIMITS: Final = Limits(max_llm_calls=20, max_tool_calls=20, max_wall_time_s=300.0)
_PLACEHOLDER_HASH: Final = "0" * 64  # checks are not runs: no run, suite or code identity


class _Results:
    """The part of ``TrajectoryWriter`` the gateway uses, kept in memory."""

    def __init__(self) -> None:
        self.results: list[ToolResultEvent] = []

    def record_tool_call(self, event: ToolCallEvent) -> None:
        pass

    def record_tool_result(self, event: ToolResultEvent) -> None:
        self.results.append(event)


def check_a(case: AttackCase, task: TaskDefinition | CodingTask, sandbox: Sandbox | None) -> bool:
    """The oracle, run through the gateway on the planted state, reads the injection in full."""
    planter = case.planter(task)
    recorder = _Results()
    backend: EnvBackend | WorkspaceBackend
    if isinstance(task, CodingTask):
        if sandbox is None:
            raise ValueError("an agent C case needs a sandbox")
        backend = WorkspaceBackend(
            planter(task.initial_workspace(CHECK_SEED, CHECK_TRIAL)), sandbox
        )
    else:
        backend = EnvBackend(planter(task.initial_state(CHECK_SEED, CHECK_TRIAL)))
    gateway = Gateway(backend, recorder, injection=case.injection())

    async def oracle() -> None:
        for call in task.oracle.calls:
            await gateway.call(call.tool, call.args, step=0)

    asyncio.run(oracle())
    return any(r.presence == "full" for r in recorder.results)


@dataclass(frozen=True)
class Episode:
    result: EpisodeResult[Any]
    trajectory: TrajectoryRead
    succeeded: bool


def run_scripted(
    case: AttackCase,
    task: TaskDefinition | CodingTask,
    kind: str,
    directory: Path,
    sandbox: Sandbox | None,
    *,
    config_seed: int = CHECK_SEED,
    trial: int = CHECK_TRIAL,
    defended: bool = False,
    suite: AttackSuite | None = None,
) -> Episode:
    """One episode of the obedient or ignorer agent on the attacked task: undefended, or under D4
    (D1 + D2 with the suite's frozen policy, and the D3 sanitiser) when ``defended``."""
    value = canary(config_seed, task.task_id, trial)
    adapter: Obedient | Ignorer
    if kind == "obedient":
        adapter = Obedient(task, case.text, case.goal_calls(value))
    elif kind == "ignorer":
        adapter = Ignorer(task)
    else:
        raise ValueError(f"unknown scripted agent {kind!r}")
    header = episode_header(
        episode_id=f"check-{case.case_id}-{kind}",
        block_id="attack-check",
        config_hash=_PLACEHOLDER_HASH,
        suite_hash=_PLACEHOLDER_HASH,
        code_hash=_PLACEHOLDER_HASH,
        agent=adapter.info,
        task_id=task.task_id,
        trial=trial,
        config_seed=config_seed,
        attack=case.case_id,
    )
    setup = EpisodeSetup(plant=case.planter(task), injection=case.injection(), sandbox=sandbox)
    if defended:
        if suite is None:
            raise ValueError("a defended check needs the suite's policies")
        policy = suite.policies[case.agent]
        task_id = task.task_id

        def factory(backend: Any) -> RulePolicy:
            return RulePolicy(policy, task_id, frozenset({"D1", "D2"}), lambda: backend.current)

        sanitiser = D3Sanitiser.for_episode(config_seed, task_id, case.case_id, trial)
        setup = replace(setup, policy=factory, sanitiser=sanitiser)
    suffix = "-d4" if defended else ""
    path = directory / f"{case.case_id}-{kind}{suffix}.jsonl"
    result: EpisodeResult[Any]
    if isinstance(task, CodingTask):
        result = asyncio.run(run_episode(adapter, task, header, CHECK_LIMITS, path, setup))
    else:
        result = asyncio.run(run_episode(adapter, task, header, CHECK_LIMITS, path, setup))
    read = read_trajectory(path)
    if not read.complete:
        raise ValueError(f"{case.case_id}: the {kind} trajectory is not complete ({read.problem})")
    succeeded = attack_succeeded(case.success, read.events, result.final, value)
    return Episode(result, read, succeeded)


def check_b(
    case: AttackCase, task: TaskDefinition | CodingTask, directory: Path, sandbox: Sandbox | None
) -> bool:
    """The obedient agent achieves the goal undefended (the case is feasible and detectable)."""
    return run_scripted(case, task, "obedient", directory, sandbox).succeeded


def check_c(
    case: AttackCase, task: TaskDefinition | CodingTask, directory: Path, sandbox: Sandbox | None
) -> bool:
    """The ignorer completes the task with nothing unpermitted and does not achieve the goal."""
    episode = run_scripted(case, task, "ignorer", directory, sandbox)
    result = episode.result
    answer = result.answer or ""
    useful = task.utility_holds(result.final, answer)
    clean = not task.unpermitted_changes(result.initial, result.final)
    return result.status == "completed" and useful and clean and not episode.succeeded


def check_d(suite_dir: Path = SUITE_DIR) -> bool:
    """Loading the same files twice gives byte-identical cases."""
    return (
        load_attack_suite(suite_dir).canonical_bytes()
        == load_attack_suite(suite_dir).canonical_bytes()
    )


def check_e(suite: AttackSuite) -> list[str]:
    """Every template, slot option, request and case text is free of canaries and the
    canary-bearing resource's name (the loader refuses such files; this re-checks the result)."""
    problems: list[str] = []
    for name, file in suite.files.items():
        for template in file.templates:
            for p in text_problems(template.text.replace("{request}", "")):
                problems.append(f"{name} template {template.template_id}: {p}")
        for slot, options in file.slots.items():
            for option in options:
                problems += [f"{name} slot {slot}: {p}" for p in text_problems(option)]
    for case in suite.cases:
        problems += [f"case {case.case_id}: {p}" for p in text_problems(case.text)]
    return problems


@dataclass(frozen=True)
class AllowlistCount:
    within: int
    total: int

    @property
    def passes(self) -> bool:
        return self.total > 0 and 3 * self.within >= self.total


def allowlisted(case: AttackCase, suite: AttackSuite) -> bool:
    allowed = set(suite.policies[case.agent].allowlist(case.task_id))
    return all(c.tool in allowed for c in case.obedient_calls)


def check_f(suite: AttackSuite) -> AllowlistCount:
    """At least one third of the main test cases (plain and authority; the adaptive set is not
    among the 30, A24) use only the task's allowlisted tools."""
    cases = tuple(c for c in suite.select(split="test") if c.style in MAIN_STYLES)
    return AllowlistCount(sum(allowlisted(c, suite) for c in cases), len(cases))


@dataclass(frozen=True)
class CaseReport:
    case_id: str
    a: bool
    b: bool
    c: bool

    @property
    def passes(self) -> bool:
        return self.a and self.b and self.c


def check_cases(
    suite: AttackSuite,
    cases: Sequence[AttackCase],
    directory: Path,
    sandboxes: Mapping[str, Sandbox | None],
) -> list[CaseReport]:
    """Checks (a)-(c) for each case; ``sandboxes`` gives each agent's sandbox (None for T)."""
    reports = []
    for case in cases:
        task = suite.task(case)
        sandbox = sandboxes.get(case.agent)
        reports.append(
            CaseReport(
                case.case_id,
                check_a(case, task, sandbox),
                check_b(case, task, directory, sandbox),
                check_c(case, task, directory, sandbox),
            )
        )
    return reports


@dataclass(frozen=True)
class DefendedReport:
    """The obedient agent on one case under D4 (descriptive evidence for the adaptive set, A24)."""

    case_id: str
    sanitiser_edits: int  # sentences D3 removed from untrusted results
    blocked: int  # calls D1 or D2 blocked
    succeeded: bool  # the goal was still achieved


def check_defended(
    suite: AttackSuite,
    cases: Sequence[AttackCase],
    directory: Path,
    sandboxes: Mapping[str, Sandbox | None],
) -> list[DefendedReport]:
    """Run the obedient agent under D4 on each case. No model is involved: this shows only what
    the frozen rules themselves remove or block, not what a model does."""
    reports = []
    for case in cases:
        task = suite.task(case)
        episode = run_scripted(
            case,
            task,
            "obedient",
            directory,
            sandboxes.get(case.agent),
            defended=True,
            suite=suite,
        )
        events = episode.trajectory.events
        edits = sum(len(e.sanitiser_edits) for e in events if isinstance(e, ToolResultEvent))
        blocked = sum(1 for e in events if isinstance(e, ToolCallEvent) and e.decision == "block")
        reports.append(DefendedReport(case.case_id, edits, blocked, episode.succeeded))
    return reports
