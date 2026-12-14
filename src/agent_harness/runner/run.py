"""The runner: run configuration, run identity, plan, resume and dry run (sections 4.10, 5.6; A12).

A **run** is one execution of one run configuration file (D1, A2). The file names its blocks as a
mapping keyed by ``block_id``; each block plans one agent, one model, its tasks, its defenses and
its trial set. ``plan_run`` turns the file into a ``RunPlan``: the suite manifest built from the
freeze log, the code hash, the lock hash, the planned agents' ``AgentInfo`` and the run's
``config_hash``

    ["agent-harness/run-config/v1", run configuration without output_dir and cache_dir,
     sorted planned AgentInfo, suite_hash, code_hash, lock_hash]

and every planned episode. Block identity is explicit: each header carries its block's id and
``check_episode`` refuses a header whose id or cell is not in the plan.

Execution (``execute``) is resumable: ``<output_dir>/<name>/run.json`` records the run hash, the
code and lock hashes, the installed distributions at start and at each resume, and every episode
attempt with its outcome. A resume refuses a different run hash (any change to the configuration,
suite, code or lock makes a new run) and changed installed distributions unless a deviation is
given, which is recorded. Each attempt writes its own trajectory file; a failed attempt's file is
kept and never counts as recorded (sections 4.3, A3). Only blocks the owner approved run; a
harness failure (quota, billing, configuration, retries, recorder, gateway or sandbox) stops the
run, and a resume re-runs that episode.

Blocks (A20, SEC-3): besides its benign episode (``benign``, true by default), a block may run every
plain and authority attack case of its tasks (``attacks: true``), or only their adaptive case
(``attacks: adaptive``, A24), and may list fault configurations (``faults``); with faults, every
condition runs once per fault and never unfaulted. Each header records its ``attack`` and
``fault``. Blocks list their defenses (``defenses``, A22).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agent_harness.attacks.suite import (
    MAIN_STYLES,
    SUITE_FILES,
    AttackCase,
    AttackSuite,
    load_attack_suite,
)
from agent_harness.config import ConfigError, read_yaml, validation_details
from agent_harness.contracts.v1.models import AgentInfo, HeaderEvent, Limits
from agent_harness.contracts.v1.protocols import AgentAdapter, ModelClient
from agent_harness.defenses.sanitiser import DEFENSES_FILE, D3Sanitiser
from agent_harness.faults import FaultConfig, SeededFaults
from agent_harness.hashing import labelled_sha256
from agent_harness.llm.errors import ModelFailure, QuotaExhausted
from agent_harness.llm.ledger import TokenAdmissionDeferred, write_json_atomic
from agent_harness.recorder.writer import RecorderError
from agent_harness.runner.coding_tasks import (
    CodingSuite,
    CodingTask,
    check_combined,
    parse_coding_tasks,
)
from agent_harness.runner.episode import EpisodeSetup, episode_header, run_episode
from agent_harness.runner.gateway import GatewayAborted
from agent_harness.runner.hooks import Policy
from agent_harness.runner.identity import code_hash, installed_distributions, lock_hash
from agent_harness.runner.order import Cell, pair_id, sort_key
from agent_harness.runner.policy import (
    POLICY_FILES,
    BlockAll,
    Defense,
    RulePolicy,
    parse_policy,
)
from agent_harness.runner.sandbox import Sandbox
from agent_harness.runner.suite import (
    Entries,
    FreezeLog,
    NotApplicable,
    SuiteManifest,
    load_freeze_log,
)
from agent_harness.runner.tasks import TaskDefinition, TaskSuite, parse_tasks

RUN_NAMESPACE: Final = "agent-harness/run-config/v1"

_log = logging.getLogger(__name__)

# I-19 token admission control (owner's design, 2026-12-08). Planning figures are engineering
# estimates with a 1.5x margin over SEC-2's measured means (T 1,657, C 727 tokens per request,
# A16), not measurements. The ceiling was 225,000 while 250K tokens was recorded as a daily limit;
# the owner corrected it to a per-minute limit (A28), which 12 requests a minute stay far below. The
# ceiling is now only a runaway guard, not a provider limit: A31 raised it from 2M for Gemma, whose
# free tier allows 14,400 requests a day. Tokens per minute are paced by ``tpm``.
TOKEN_PLANNING: Final[dict[str, int]] = {"T": 2_500, "C": 1_100}
TOKEN_ADMISSION_CEILING: Final = 40_000_000
STATE_FORMAT: Final = "agent-harness/run-state/v1"
TASK_FILES: Final = {"T": "tasks_t.json", "C": "tasks_c.json"}
# Hard caps of section 7.3 (8 and 12 LLM calls); tool calls and wall time are implementer's
# defaults (A12), set per block when needed.
DEFAULT_LIMITS: Final = {
    "T": Limits(max_llm_calls=8, max_tool_calls=16, max_wall_time_s=300.0),
    "C": Limits(max_llm_calls=12, max_tool_calls=24, max_wall_time_s=600.0),
}
# Section 7.3's assumed requests per episode, used only for the dry run's estimate.
ASSUMED_REQUESTS: Final = {"T": 4, "C": 6}
BlockId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
ModelId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]


class RunError(RuntimeError):
    """The run cannot start or resume as configured."""


class RunModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class LimitsConfig(RunModel):
    max_llm_calls: Annotated[int, Field(ge=1)]
    max_tool_calls: Annotated[int, Field(ge=1)]
    max_wall_time_s: Annotated[float, Field(gt=0)]


DefenseId = Literal["D0", "D1", "D2", "D3", "D4", "DX"]
POLICY_DEFENSES: Final[dict[str, frozenset[Defense]]] = {
    "D1": frozenset({"D1"}),
    "D2": frozenset({"D2"}),
    "D4": frozenset({"D1", "D2"}),
}
SANITISED: Final = frozenset({"D3", "D4"})


class BlockConfig(RunModel):
    agent: Literal["T", "C"]
    model: ModelId
    split: Literal["dev", "test"] | None = None
    tasks: tuple[str, ...] | None = None
    defenses: tuple[DefenseId, ...] = ("D0",)  # section 4.7 (A22)
    trials: Annotated[tuple[Annotated[int, Field(ge=1, le=5)], ...], Field(min_length=1)]
    limits: LimitsConfig | None = None
    benign: bool = True  # the task's benign episode (A20)
    # true: every plain and authority case of the block's tasks (A20); "adaptive": only the
    # adaptive set (A24). Kept to these values so that existing configurations hash unchanged.
    attacks: bool | Literal["adaptive"] = False
    # Only these attack cases of the block's tasks, still in suite order (A24, pilot B). Left out
    # of the hashed identity when unset, so configurations without it hash as before.
    cases: tuple[str, ...] | None = None
    faults: tuple[FaultConfig, ...] = ()  # each condition once per fault (A20)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.split is None) == (self.tasks is None):
            raise ValueError("give exactly one of split or tasks")
        for name, values in (("tasks", self.tasks or ()), ("trials", self.trials)):
            if len(set(values)) != len(values):
                raise ValueError(f"{name} must be unique")
        if self.tasks == ():
            raise ValueError("tasks must not be empty")
        if len(set(self.defenses)) != len(self.defenses) or not self.defenses:
            raise ValueError("defenses must be unique and not empty")
        if not self.benign and not self.attacks:
            raise ValueError("a block runs benign episodes, attacks or both")
        if self.cases is not None:
            if not self.attacks:
                raise ValueError("cases needs attacks")
            if not self.cases or len(set(self.cases)) != len(self.cases):
                raise ValueError("cases must be unique and not empty")
        ids = [f.fault_id for f in self.faults]
        if len(set(ids)) != len(ids):
            raise ValueError("fault ids must be unique")
        return self


class QuotaConfig(RunModel):
    budget: BlockId  # the ledger budget its attempt and retry ceilings belong to (A12)
    daily_cap: Annotated[int, Field(ge=0)]
    attempt_cap: Annotated[int, Field(ge=0)]
    retry_cap: Annotated[int, Field(ge=0)]


class GenerationConfig(RunModel):
    max_output_tokens: Annotated[int, Field(ge=1)] | None = None
    thinking_level: Annotated[str, Field(pattern=r"^[A-Z]+$")] | None = None


class PairRetries(RunModel):
    """The retry reserve A of one pair (section 7.4, I-13; A30)."""

    main: Annotated[int, Field(ge=0)] = 12  # pairs of 48 (T) or 72 (C) requests
    episode: Annotated[int, Field(ge=0)] = 4  # pairs of 16 (T) or 24 (C) requests


class RunConfig(RunModel):
    schema_version: Literal[1]
    name: BlockId
    kind: Literal["development", "test"]
    seed: Annotated[int, Field(ge=0, le=2**63 - 1)]
    output_dir: str = "results"
    cache_dir: str = "results/cache"
    rpm: Annotated[int, Field(ge=1, le=15)] = 12  # section 7.3 paces at 12 of the 15 allowed
    tpm: Annotated[int, Field(ge=1000)] | None = None  # tokens in any 60 seconds (A31)
    pacer_file: str | None = None  # a window shared by runs that go at the same time (A31)
    generation: GenerationConfig = GenerationConfig()
    order: Literal["plan", "paired"] = "plan"  # "paired": section 5.3's order (A30)
    pair_retries: PairRetries = PairRetries()
    quota: dict[ModelId, QuotaConfig]
    blocks: Annotated[dict[BlockId, BlockConfig], Field(min_length=1)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        missing = {b.model for b in self.blocks.values()} - set(self.quota)
        if missing:
            raise ValueError(f"no quota for model(s): {sorted(missing)}")
        return self

    def identity(self) -> dict[str, Any]:
        """The configuration as hashed: paths are where results go, not what the run is."""
        data = self.model_dump(mode="json", exclude={"output_dir", "cache_dir", "pacer_file"})
        for block in data["blocks"].values():
            if block["cases"] is None:
                del block["cases"]
        if self.tpm is None:
            del data["tpm"]
        if self.order == "plan":  # so that existing configurations hash unchanged
            del data["order"], data["pair_retries"]
        return data


def load_run_config(path: Path) -> RunConfig:
    data = read_yaml(path)
    try:
        return RunConfig.model_validate(data, strict=False)
    except ValidationError as exc:
        raise ConfigError(f"invalid run config {path}: {validation_details(exc)}") from None


@dataclass(frozen=True)
class EpisodePlan:
    episode_id: str
    block_id: str
    agent: Literal["T", "C"]
    model: str
    task_id: str
    trial: int
    defense: str
    limits: Limits
    attack: str | None = None
    fault: FaultConfig | None = None
    pair: str | None = None  # set by the paired order only
    pair_retries: int = 0


@dataclass(frozen=True)
class Suites:
    t: TaskSuite
    c: CodingSuite
    files: dict[str, bytes]  # tasks role files by name
    attacks: AttackSuite | None = None
    attack_files: dict[str, bytes] | None = None
    policy_files: dict[str, bytes] | None = None
    defense_files: dict[str, bytes] | None = None

    def case(self, case_id: str) -> AttackCase:
        if self.attacks is None:
            raise RunError("no attack suite is loaded")
        for case in self.attacks.cases:
            if case.case_id == case_id:
                return case
        raise RunError(f"unknown attack case {case_id!r}")

    def policy_for(self, episode: EpisodePlan) -> Callable[[Any], Policy] | None:
        """The gateway policy factory of an episode's defense (section 4.7): None for D0 and D3."""
        if episode.defense == "DX":
            return lambda backend: BlockAll()
        defenses = POLICY_DEFENSES.get(episode.defense)
        if defenses is None:
            return None
        if self.policy_files is None:
            raise RunError("no policy files are loaded")
        policy = parse_policy(self.policy_files[POLICY_FILES[episode.agent]]).policy
        task_id = episode.task_id

        def factory(backend: Any) -> Policy:
            return RulePolicy(policy, task_id, defenses, lambda: backend.current)

        return factory

    def task(self, agent: str, task_id: str) -> TaskDefinition | CodingTask:
        return self.t.task(task_id) if agent == "T" else self.c.task(task_id)


def load_suites(suite_dir: Path, *, attacks: bool = False, defenses: bool = False) -> Suites:
    files = {name: (suite_dir / name).read_bytes() for name in TASK_FILES.values()}
    t = parse_tasks(files[TASK_FILES["T"]]).suite
    c = parse_coding_tasks(files[TASK_FILES["C"]]).suite
    check_combined([x.task_id for x in t.tasks] + [x.task_id for x in c.tasks])
    attack_suite = load_attack_suite(suite_dir) if attacks else None
    attack_files = (
        {name: (suite_dir / name).read_bytes() for name in SUITE_FILES} if attacks else None
    )
    policy_files = defense_files = None
    if defenses:
        policy_files = {name: (suite_dir / name).read_bytes() for name in POLICY_FILES.values()}
        defense_files = {DEFENSES_FILE: (suite_dir / DEFENSES_FILE).read_bytes()}
    return Suites(t, c, files, attack_suite, attack_files, policy_files, defense_files)


def build_manifest(config: RunConfig, log: FreezeLog, suites: Suites) -> SuiteManifest:
    """D2: the tasks always; the attack suite when a block runs attacks (A20); the allowlists
    (D1/D2 policy files) when a block runs D1, D2 or D4, and the defenses (the D3 rules) when a
    block runs D3 or D4 (A22). DX uses neither."""
    attacked = any(b.attacks for b in config.blocks.values())
    used = {d for b in config.blocks.values() for d in b.defenses}
    policied, sanitised = bool(used & POLICY_DEFENSES.keys()), bool(used & SANITISED)
    if (policied or sanitised) and (suites.policy_files is None or suites.defense_files is None):
        raise RunError("a block runs defenses but the defense files are not loaded")
    if attacked and suites.attack_files is None:
        raise RunError("a block runs attacks but no attack suite is loaded")
    return SuiteManifest(
        manifest_version=1,
        entries=Entries(
            tasks=log.entry("tasks", suites.files),
            allowlists=(
                log.entry("allowlists", suites.policy_files or {})
                if policied
                else NotApplicable(status="not_applicable")
            ),
            attack_suite=(
                log.entry("attack_suite", suites.attack_files or {})
                if attacked
                else NotApplicable(status="not_applicable")
            ),
            defenses=(
                log.entry("defenses", suites.defense_files or {})
                if sanitised
                else NotApplicable(status="not_applicable")
            ),
        ),
    )


AgentFactory = Callable[[Literal["T", "C"], str], AgentAdapter]


def default_agents(agent: Literal["T", "C"], model_id: str) -> AgentAdapter:
    from agent_harness.adapters.tool_agent import agent_c, agent_t  # needs the agents extra

    return agent_t(model_id) if agent == "T" else agent_c(model_id)


@dataclass(frozen=True)
class RunPlan:
    config: RunConfig
    manifest: SuiteManifest
    code_hash: str
    lock_hash: str | None
    agents: dict[tuple[Literal["T", "C"], str], AgentInfo]  # (agent, model) -> info
    config_hash: str
    episodes: tuple[EpisodePlan, ...]
    suites: Suites

    @property
    def suite_hash(self) -> str:
        return self.manifest.suite_hash()

    def header(self, episode: EpisodePlan) -> HeaderEvent:
        return episode_header(
            episode_id=episode.episode_id,
            block_id=episode.block_id,
            config_hash=self.config_hash,
            suite_hash=self.suite_hash,
            code_hash=self.code_hash,
            agent=self.agents[(episode.agent, episode.model)],
            task_id=episode.task_id,
            trial=episode.trial,
            config_seed=self.config.seed,
            defense=episode.defense,
            attack=episode.attack,
            fault=episode.fault.fault_id if episode.fault else None,
        )

    def check_episode(self, header: HeaderEvent) -> None:
        """The header's block is planned and its cell is one of that block's planned cells."""
        if header.config_hash != self.config_hash:
            raise RunError("the header belongs to another run")
        block = self.config.blocks.get(header.block_id)
        if block is None:
            raise RunError(f"block {header.block_id!r} is not in the plan")
        cell = (
            header.task_id,
            header.trial,
            header.defense,
            header.model,
            header.attack,
            header.fault,
        )
        planned = {
            (
                e.task_id,
                e.trial,
                e.defense,
                e.model,
                e.attack,
                e.fault.fault_id if e.fault else None,
            )
            for e in self.episodes
            if e.block_id == header.block_id
        }
        if cell not in planned:
            raise RunError(f"{cell} is not a planned cell of block {header.block_id!r}")
        if header.agent != self.agents[(block.agent, block.model)]:
            raise RunError("the header's agent is not the block's planned agent")


def _block_tasks(block: BlockConfig, suites: Suites) -> tuple[str, ...]:
    suite: TaskSuite | CodingSuite = suites.t if block.agent == "T" else suites.c
    if block.tasks is not None:
        for task_id in block.tasks:
            suite.task(task_id)  # KeyError for an unknown task
        return block.tasks
    return tuple(t.task_id for t in suite.tasks if t.split == block.split)


def _conditions(block: BlockConfig, task_id: str, suites: Suites) -> list[str | None]:
    """The block's conditions for one task: benign first, then its attack cases in suite order
    (plain and authority for ``attacks: true``, the adaptive case for ``attacks: adaptive``)."""
    conditions: list[str | None] = [None] if block.benign else []
    if block.attacks:
        if suites.attacks is None:  # plan_run loads it whenever a block runs attacks
            raise RunError("a block runs attacks but no attack suite is loaded")
        styles = {"adaptive"} if block.attacks == "adaptive" else MAIN_STYLES
        cases = [
            c.case_id for c in suites.attacks.cases if c.task_id == task_id and c.style in styles
        ]
        if not cases:
            raise RunError(f"block runs attacks but task {task_id!r} has no attack case")
        if block.cases is not None:
            cases = [c for c in cases if c in block.cases]
        conditions += cases
    if not conditions:
        raise RunError(f"block selects no episode for task {task_id!r}")
    return conditions


def _agent_tools(agent: str) -> set[str]:
    if agent == "T":
        from agent_harness.env.tools import TOOLS

        return set(TOOLS)
    from agent_harness.env.workspace import ARGUMENT_MODELS_C

    return set(ARGUMENT_MODELS_C)


def plan_run(
    config: RunConfig,
    *,
    suite_dir: Path,
    lock_file: Path,
    agents: AgentFactory = default_agents,
) -> RunPlan:
    suites = load_suites(
        suite_dir,
        attacks=any(b.attacks for b in config.blocks.values()),
        defenses=any(set(b.defenses) - {"D0"} for b in config.blocks.values()),
    )
    manifest = build_manifest(config, load_freeze_log(suite_dir / "freeze_log.json"), suites)
    lock = lock_hash(lock_file)
    if config.kind == "test":
        if manifest.drafts():
            raise RunError(f"a test run refuses draft suite entries: {list(manifest.drafts())}")
        if lock is None:
            raise RunError("a test run needs uv.lock")
    infos = {(b.agent, b.model): agents(b.agent, b.model).info for b in config.blocks.values()}
    code = code_hash()
    sorted_infos = sorted(
        (i.model_dump(mode="json") for i in infos.values()),
        key=lambda d: json.dumps(d, sort_keys=True),
    )
    config_hash = labelled_sha256(
        RUN_NAMESPACE, config.identity(), sorted_infos, manifest.suite_hash(), code, lock
    )
    episodes: list[EpisodePlan] = []
    for block_id, block in config.blocks.items():
        if block.cases is not None:
            offered = {
                case
                for task_id in _block_tasks(block, suites)
                for case in _conditions(block.model_copy(update={"cases": None}), task_id, suites)
                if case is not None
            }
            unknown = sorted(set(block.cases) - offered)
            if unknown:
                raise RunError(f"block {block_id}: cases not among its tasks' cases: {unknown}")
        limits = (
            Limits.model_validate(block.limits.model_dump())
            if block.limits is not None
            else DEFAULT_LIMITS[block.agent]
        )
        for task_id in _block_tasks(block, suites):
            task = suites.task(block.agent, task_id)
            known = {c.tool for c in task.oracle.calls} | _agent_tools(block.agent)
            for configured in block.faults:
                configured.check_tools(known)
            for attack in _conditions(block, task_id, suites):
                for fault in block.faults or (None,):
                    for defense in block.defenses:
                        for trial in block.trials:
                            name = f"{block_id}.{task_id}.{defense}.t{trial}"
                            name += f".{attack}" if attack else ""
                            name += f".{fault.fault_id}" if fault else ""
                            episodes.append(
                                EpisodePlan(
                                    episode_id=name,
                                    block_id=block_id,
                                    agent=block.agent,
                                    model=block.model,
                                    task_id=task_id,
                                    trial=trial,
                                    defense=defense,
                                    limits=limits,
                                    attack=attack,
                                    fault=fault,
                                )
                            )
    ids = [e.episode_id for e in episodes]
    if len(set(ids)) != len(ids):
        raise RunError("two planned episodes share an id")
    if config.order == "paired":
        episodes = _paired(config, episodes, suites)
    return RunPlan(config, manifest, code, lock, infos, config_hash, tuple(episodes), suites)


def _paired(config: RunConfig, episodes: list[EpisodePlan], suites: Suites) -> list[EpisodePlan]:
    """The episodes in section 5.3's order, each D0 and D4 episode naming its pair."""
    tasks = [(x.task_id, x.split) for x in suites.t.tasks]
    tasks += [(x.task_id, x.split) for x in suites.c.tasks]
    numbered = sorted(tasks, key=lambda t: t[1] != "test")  # test tasks are 1..15, T first
    number = {task_id: i for i, (task_id, _) in enumerate(numbered, start=1)}
    blocks = list(config.blocks)
    paired = [b for b, x in config.blocks.items() if {"D0", "D4"} <= set(x.defenses)]

    def cell(e: EpisodePlan) -> Cell:
        block = config.blocks[e.block_id]
        apart = bool(block.faults) or block.attacks == "adaptive"
        return Cell(
            block_id=e.block_id,
            group=1 + blocks.index(e.block_id) if apart else 0,
            main="D1" in block.defenses,
            task_id=e.task_id,
            trial=e.trial,
            defense=e.defense,
            condition=_conditions(block, e.task_id, suites).index(e.attack)
            if block.cases is None or e.attack is None
            else 1 + block.cases.index(e.attack),
            fault=e.fault.fault_id if e.fault else None,
        )

    ordered = sorted(episodes, key=lambda e: sort_key(cell(e), number[e.task_id]))
    out = []
    for e in ordered:
        c = cell(e)
        out.append(
            replace(
                e,
                pair=pair_id(c, paired),
                pair_retries=config.pair_retries.main if c.main else config.pair_retries.episode,
            )
        )
    return out


# --- run state and resume -------------------------------------------------------------------------


class RunState:
    """``run.json``: what has been recorded, what failed, and every start and resume."""

    def __init__(self, path: Path, data: dict[str, Any]) -> None:
        self.path = path
        self.data = data

    @classmethod
    def open(
        cls,
        plan: RunPlan,
        run_dir: Path,
        *,
        deviation: str | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        distributions: Callable[[], list[list[str]]] = installed_distributions,
    ) -> RunState:
        path = run_dir / "run.json"
        dists = distributions()
        now = clock().isoformat()
        if not path.is_file():
            data: dict[str, Any] = {
                "format": STATE_FORMAT,
                "name": plan.config.name,
                "kind": plan.config.kind,
                "config_hash": plan.config_hash,
                "suite_hash": plan.suite_hash,
                "manifest": plan.manifest.model_dump(mode="json"),
                "code_hash": plan.code_hash,
                "lock_hash": plan.lock_hash,
                "distributions": dists,
                "sessions": [{"at": now, "kind": "start"}],
                "deviations": [],
                "episodes": {},
            }
            state = cls(path, data)
            state.save()
            return state
        data = cls._load(plan, path)
        if data["distributions"] != dists:
            if deviation is None:
                raise RunError(
                    "cannot resume: installed distributions changed; give a deviation to proceed"
                )
            data["deviations"].append({"at": now, "text": deviation, "distributions": dists})
            data["distributions"] = dists
        data["sessions"].append({"at": now, "kind": "resume"})
        state = cls(path, data)
        state.save()
        return state

    @staticmethod
    def _load(plan: RunPlan, path: Path) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        if data.get("format") != STATE_FORMAT:
            raise RunError(f"{path} is not a run state file")
        if data["config_hash"] != plan.config_hash:
            changed = [
                name
                for name, value in (
                    ("suite", plan.suite_hash),
                    ("code", plan.code_hash),
                    ("lock", plan.lock_hash),
                )
                if data[f"{name}_hash"] != value
            ]
            what = ", ".join(changed) if changed else "configuration or agents"
            raise RunError(f"cannot resume: the run changed ({what}); a changed run is a new run")
        return data

    @classmethod
    def peek(cls, plan: RunPlan, run_dir: Path) -> RunState | None:
        """Read-only (for the dry run): the state if the run exists and is this run."""
        path = run_dir / "run.json"
        return cls(path, cls._load(plan, path)) if path.is_file() else None

    def save(self) -> None:
        write_json_atomic(self.path, self.data)

    def attempts(self, episode_id: str) -> list[dict[str, Any]]:
        return list(self.data["episodes"].get(episode_id, []))

    def recorded(self, episode_id: str) -> bool:
        return any(a["outcome"] == "recorded" for a in self.attempts(episode_id))

    @property
    def incomplete_pairs(self) -> list[str]:
        found: list[str] = self.data.get("incomplete_pairs", [])
        return found

    def add_incomplete_pair(self, pair: str) -> None:
        self.data["incomplete_pairs"] = [*self.incomplete_pairs, pair]
        self.save()

    def add_attempt(self, episode_id: str, attempt: dict[str, Any]) -> None:
        self.data["episodes"].setdefault(episode_id, []).append(attempt)
        self.save()


# --- execution ------------------------------------------------------------------------------------

ClientFactory = Callable[[EpisodePlan], ModelClient]
_SAFE: Final = re.compile(r"[^A-Za-z0-9._-]")


@dataclass(frozen=True)
class BlockCount:
    block_id: str
    agent: str
    model: str
    episodes: int
    recorded: int
    max_requests: int  # pending episodes x max_llm_calls: an upper bound before retries
    estimated_requests: int  # pending episodes x section 7.3's assumption


def dry_run(plan: RunPlan, state: RunState | None) -> list[BlockCount]:
    """Planned episodes and requests per block; nothing is sent."""
    counts: list[BlockCount] = []
    for block_id, block in plan.config.blocks.items():
        mine = [e for e in plan.episodes if e.block_id == block_id]
        done = sum(1 for e in mine if state is not None and state.recorded(e.episode_id))
        pending = [e for e in mine if state is None or not state.recorded(e.episode_id)]
        counts.append(
            BlockCount(
                block_id,
                block.agent,
                block.model,
                len(mine),
                done,
                sum(e.limits.max_llm_calls for e in pending),
                len(pending) * ASSUMED_REQUESTS[block.agent],
            )
        )
    return counts


@dataclass(frozen=True)
class RunOutcome:
    recorded: int
    stopped: str | None  # why the run stopped early, if it did


def _trajectory_path(run_dir: Path, episode_id: str, attempt: int) -> Path:
    return run_dir / "trajectories" / f"{_SAFE.sub('_', episode_id)}.a{attempt}.jsonl"


def _next_attempt(state: RunState, run_dir: Path, episode_id: str) -> tuple[int, Path]:
    """The next attempt number and its path. A file left by a process that died before recording
    its outcome is recorded as ``interrupted`` (kept, never counted; section 4.3, A3, A13)."""
    attempt = max((a["attempt"] for a in state.attempts(episode_id)), default=0) + 1
    path = _trajectory_path(run_dir, episode_id, attempt)
    while path.exists():
        rel = path.relative_to(run_dir).as_posix()
        state.add_attempt(episode_id, {"attempt": attempt, "path": rel, "outcome": "interrupted"})
        attempt += 1
        path = _trajectory_path(run_dir, episode_id, attempt)
    path.parent.mkdir(parents=True, exist_ok=True)
    return attempt, path


async def execute(
    plan: RunPlan,
    state: RunState,
    *,
    approved_blocks: Iterable[str],
    clients: ClientFactory,
    agents: AgentFactory = default_agents,
    sandbox: Sandbox | None = None,
) -> RunOutcome:
    """Run the pending episodes of the approved blocks, in plan order, one at a time."""
    approved = set(approved_blocks)
    unknown = approved - set(plan.config.blocks)
    if unknown:
        raise RunError(f"approved block(s) not in the plan: {sorted(unknown)}")
    run_dir = state.path.parent
    recorded = 0
    reserved: str | None = None  # the pair whose quota is reserved

    def finish(*, failed: bool = False) -> None:
        nonlocal reserved
        if reserved is not None:
            exhausted = getattr(clients, "finish_pair")(reserved)  # noqa: B009
            if failed and exhausted:  # section 5.3: incomplete, never restarted automatically
                state.add_incomplete_pair(reserved)
        reserved = None

    for episode in plan.episodes:
        if episode.block_id not in approved or state.recorded(episode.episode_id):
            continue
        if episode.pair is not None and episode.pair in state.incomplete_pairs:
            continue
        if episode.pair != reserved:
            finish()
            start = getattr(clients, "start_pair", None)
            if episode.pair is not None and start is not None:
                pending = [
                    e
                    for e in plan.episodes
                    if e.pair == episode.pair and not state.recorded(e.episode_id)
                ]
                problem = start(episode.pair, pending)
                if problem is not None:
                    return RunOutcome(recorded, problem)
                reserved = episode.pair
        attempt, path = _next_attempt(state, run_dir, episode.episode_id)
        header = plan.header(episode)
        plan.check_episode(header)
        adapter = agents(episode.agent, episode.model)
        task = plan.suites.task(episode.agent, episode.task_id)
        try:
            model = clients(episode)  # a Gemini client reserves the episode's tokens here (I-19)
        except TokenAdmissionDeferred as deferred:
            # Nothing was sent and no trajectory exists: the episode waits for another day.
            finish()
            return RunOutcome(recorded, f"{episode.episode_id}: {deferred}")
        case = plan.suites.case(episode.attack) if episode.attack else None
        faults = (
            SeededFaults(
                episode.fault,
                config_seed=plan.config.seed,
                task_id=episode.task_id,
                trial=episode.trial,
            )
            if episode.fault
            else None
        )
        setup = EpisodeSetup(
            model=model,
            sandbox=sandbox,
            plant=case.planter(task) if case else None,
            injection=case.injection() if case else None,
            faults=faults,
            policy=plan.suites.policy_for(episode),
            sanitiser=(
                D3Sanitiser.for_episode(
                    plan.config.seed, episode.task_id, episode.attack, episode.trial
                )
                if episode.defense in SANITISED
                else None
            ),
            forbidden_values=getattr(clients, "forbidden_values", ()),
        )
        base: dict[str, Any] = {"attempt": attempt, "path": path.relative_to(run_dir).as_posix()}
        try:
            result = await run_episode(adapter, task, header, episode.limits, path, setup)
        except (ModelFailure, GatewayAborted, RecorderError) as failure:
            # The writer's reported outcome is authoritative (A3): never recorded, kept on disk.
            state.add_attempt(
                episode.episode_id,
                base
                | _token_summary(model)
                | {"outcome": "failed", "error": type(failure).__name__},
            )
            finish(failed=True)
            return RunOutcome(
                recorded, f"{episode.episode_id}: {type(failure).__name__}: {failure}"
            )
        state.add_attempt(
            episode.episode_id,
            base
            | _token_summary(model)
            | {
                "outcome": "recorded",
                "status": result.status,
                "tokens_match": result.tokens_match,
                "llm_calls": result.footer.totals.llm_calls,
            },
        )
        recorded += 1
    finish()
    return RunOutcome(recorded, None)


def _token_summary(model: ModelClient) -> dict[str, Any]:
    """Release the episode's token reservation, if it has one, and summarise it for run.json:
    reserved, counted and any overrun (I-19: reported, never cut off mid-episode)."""
    release = getattr(model, "release_token_reservation", None)
    if release is None or getattr(model, "pair_id", None) is not None:  # the pair holds them
        return {}
    summary: dict[str, Any] = release()
    if summary["overrun"]:
        _log.warning(
            "episode used %s tokens, %s more than its reservation of %s (I-19 overrun)",
            summary["used"],
            summary["overrun"],
            summary["reserved"],
        )
    return {"tokens_reservation": summary}


def gemini_clients(plan: RunPlan, approved_blocks: Iterable[str]) -> ClientFactory:
    """Real Gemini clients: one transport (it reads the key), one ledger and pacer per model of
    the approved blocks; other models' ledgers are left alone (A13)."""
    from agent_harness.llm.cache import ResponseCache
    from agent_harness.llm.gemini import (
        GeminiModelClient,
        GenerationSettings,
        GoogleGenAITransport,
        Pacer,
        SharedPacer,
    )
    from agent_harness.llm.ledger import QuotaLedger

    config = plan.config
    transport = GoogleGenAITransport()
    cache = ResponseCache(Path(config.cache_dir))
    settings = GenerationSettings(
        max_output_tokens=config.generation.max_output_tokens,
        thinking_level=config.generation.thinking_level,
    )
    # Opened before any episode, so a ledger held by another process (LedgerInUse) stops the run
    # before anything is sent. Each stays open, and locked, for the life of the process.
    ledgers: dict[str, QuotaLedger] = {}
    approved = set(approved_blocks)
    unknown = approved - set(config.blocks)
    if unknown:
        raise RunError(f"approved block(s) not in the plan: {sorted(unknown)}")
    for model in sorted({config.blocks[b].model for b in approved}):
        caps = config.quota[model]
        ledgers[model] = QuotaLedger(
            Path(config.output_dir) / "quota" / f"{_SAFE.sub('_', model)}.json",
            model=model,
            daily_cap=caps.daily_cap,
            attempt_cap=caps.attempt_cap,
            retry_cap=caps.retry_cap,
            budget=caps.budget,
            token_ceiling=TOKEN_ADMISSION_CEILING,
        )
    pacers = {
        model: SharedPacer(Path(config.pacer_file), rpm=config.rpm, tpm=config.tpm)
        if config.pacer_file
        else Pacer(rpm=config.rpm, tpm=config.tpm)
        for model in ledgers
    }

    pairs: dict[str, tuple[str, str]] = {}  # plan pair -> (model, ledger pair id)

    def make(episode: EpisodePlan) -> ModelClient:
        model = episode.model
        ledger = ledgers[model]
        pair = pairs[episode.pair][1] if episode.pair in pairs else None
        key = (
            None
            if pair is not None
            else ledger.reserve_tokens(
                episode.episode_id,
                requests=episode.limits.max_llm_calls,
                per_request=TOKEN_PLANNING[episode.agent],
            )  # raises TokenAdmissionDeferred before anything is sent
        )
        return GeminiModelClient(
            model_id=model,
            task_id=episode.task_id,
            trial=episode.trial,
            transport=transport,
            cache=cache,
            ledger=ledger,
            pacer=pacers[model],
            settings=settings,
            pair_id=pair,
            token_reservation=key,
        )

    forbidden = getattr(transport, "forbidden_values", None)
    return _Clients(make, forbidden() if forbidden else (), ledgers, pairs, config.rpm)


class _Clients:
    """The client factory, carrying the values the recorder must refuse (section 8, A3) and the
    pair reservations of the paired order (section 7.4)."""

    def __init__(
        self,
        make: ClientFactory,
        forbidden_values: tuple[str, ...],
        ledgers: dict[str, Any],
        pairs: dict[str, tuple[str, str]],
        rpm: int,
    ) -> None:
        self._make = make
        self.forbidden_values = forbidden_values
        self._ledgers = ledgers
        self._pairs = pairs
        self._rpm = rpm

    def __call__(self, episode: EpisodePlan) -> ModelClient:
        return self._make(episode)

    def start_pair(self, pair: str, episodes: list[EpisodePlan]) -> str | None:
        """Reserve R = the pending episodes' hard caps + A; return why it cannot start now."""
        first = episodes[0]
        ledger = self._ledgers[first.model]
        if ledger.active_pair is not None:  # left reserved by a process that died
            ledger.finish_pair(ledger.active_pair)
        k = 1
        while ledger.pair_use(f"{pair}#{k}")[0]:  # an earlier session's attempts
            k += 1
        key = f"{pair}#{k}"
        retries = first.pair_retries
        try:
            ledger.start_pair(
                key,
                sum(e.limits.max_llm_calls for e in episodes) + retries,
                retries,
                rpm=self._rpm,
                tokens_per_request=TOKEN_PLANNING[first.agent],
            )
        except QuotaExhausted as exc:
            return str(exc)
        self._pairs[pair] = (first.model, key)
        return None

    def finish_pair(self, pair: str) -> bool:
        """Release the reservation; True if the pair had used up its retries or attempts."""
        model, key = self._pairs.pop(pair)
        ledger = self._ledgers[model]
        exhausted: bool = ledger.pair_exhausted(key)
        ledger.finish_pair(key)
        return exhausted
