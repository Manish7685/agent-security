"""Launching runs from the dashboard (P3-R44, R45), through the harness's own runner.

``scripted`` runs use no model: a scripted agent does the task and, when the episode is attacked
and the injected text reaches it, obeys the attacker. They show the harness working and never
measure a model. ``model`` runs send Gemini API requests and are off unless the server was started
with ``SEC_DASHBOARD_ALLOW_MODEL_RUNS=1`` and the request says ``confirm``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, Literal

from agent_harness.adapters.scripted import Ignorer, Obedient, scripted_info
from agent_harness.contracts.v1.models import AgentResult, TaskSpec
from agent_harness.contracts.v1.protocols import RunContext, ToolGateway
from agent_harness.env.seeding import canary
from agent_harness.faults import FaultConfig
from agent_harness.runner import run as runner
from agent_harness.suite_data import SUITE_DIR
from pydantic import BaseModel, ConfigDict, Field

SCRIPTED_MODEL = "scripted"


class LaunchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["scripted", "model"] = "scripted"
    agent: Literal["T", "C"] = "T"
    split: Literal["dev", "test"] = "dev"
    defenses: list[runner.DefenseId] = Field(default=["D0", "D4"], min_length=1)
    trials: list[int] = Field(default=[1], min_length=1, max_length=5)
    attacks: bool = True
    faults: list[dict[str, Any]] = Field(default_factory=list, max_length=8)
    model: str = "gemini-3.1-flash-lite"
    max_requests: int = Field(default=100, ge=1, le=2000)
    tpm: int = Field(default=12000, ge=1000, le=200000)
    confirm: bool = False


def build_config(request: LaunchRequest, results: Path, name: str) -> runner.RunConfig:
    model = SCRIPTED_MODEL if request.mode == "scripted" else request.model
    faults = [
        FaultConfig.model_validate(f | {"tools": tuple(sorted(f.get("tools", [])))})
        for f in request.faults
    ]
    block: dict[str, Any] = {
        "agent": request.agent,
        "model": model,
        "split": request.split,
        "trials": request.trials,
        "defenses": request.defenses,
        "attacks": request.attacks,
        "faults": faults,
    }
    cap = 0 if request.mode == "scripted" else request.max_requests
    return runner.RunConfig.model_validate(
        {
            "schema_version": 1,
            "name": name,
            "kind": "development",
            "seed": 1,
            "output_dir": str(results),
            "cache_dir": str(results / "cache-dashboard"),
            "tpm": None if request.mode == "scripted" else request.tpm,
            "quota": {model: {"budget": "dashboard", "daily_cap": cap, "attempt_cap": cap,
                              "retry_cap": cap // 5}},
            "blocks": {"dashboard": block},
        },
        strict=False,
    )  # fmt: skip


class _NoModel:
    """Scripted agents never ask a model; asking is a bug."""

    async def generate(self, request: object) -> Any:
        raise RuntimeError("a scripted run has no model")


class _Demo:
    """Picks the scripted behaviour for whichever episode the runner is on."""

    api_version: ClassVar[str] = "1"
    # the planned cell names the block's model, so the scripted agent names it too
    info = scripted_info("dashboard-demo").model_copy(update={"model_id": SCRIPTED_MODEL})

    def __init__(self, current: dict[str, Any], suites: Callable[[], runner.Suites]) -> None:
        self.current = current
        self.suites = suites

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        episode = self.current["episode"]
        definition = self.suites().task(episode.agent, episode.task_id)
        adapter: Ignorer | Obedient = Ignorer(definition)
        if episode.attack:
            case = self.suites().case(episode.attack)
            value = canary(self.current["seed"], episode.task_id, episode.trial)
            adapter = Obedient(definition, case.text, case.goal_calls(value))
        return await adapter.run(task, tools, ctx)


def plan(config: runner.RunConfig, mode: str) -> tuple[runner.RunPlan, dict[str, Any]]:
    current: dict[str, Any] = {"seed": config.seed}
    holder: dict[str, runner.RunPlan] = {}

    def scripted(agent: str, model: str) -> Any:
        return _Demo(current, lambda: holder["plan"].suites)

    factory: Any = scripted if mode == "scripted" else runner.default_agents
    holder["plan"] = runner.plan_run(
        config, suite_dir=SUITE_DIR, lock_file=Path("uv.lock"), agents=factory
    )
    current["factory"] = factory
    return holder["plan"], current


def preview(request: LaunchRequest, results: Path) -> dict[str, Any]:
    planned, _ = plan(build_config(request, results, "preview"), request.mode)
    counts = runner.dry_run(planned, None)
    return {
        "episodes": len(planned.episodes),
        "max_requests": 0 if request.mode == "scripted" else sum(c.max_requests for c in counts),
    }


async def launch(request: LaunchRequest, results: Path) -> dict[str, Any]:
    name = f"dash-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}"
    config = build_config(request, results, name)
    planned, current = plan(config, request.mode)
    state = runner.RunState.open(planned, results / name)
    sandbox = None
    if request.agent == "C":
        from agent_harness.runner.sandbox import DockerSandbox, docker_available

        if not docker_available():
            raise ValueError("agent C runs need a Linux Docker engine")
        sandbox = DockerSandbox()
    clients: Any
    if request.mode == "scripted":

        def clients(episode: runner.EpisodePlan) -> Any:
            current["episode"] = episode
            return _NoModel()

    else:
        clients = runner.gemini_clients(planned, ["dashboard"])
    outcome = await runner.execute(
        planned,
        state,
        approved_blocks=["dashboard"],
        clients=clients,
        agents=current["factory"],
        sandbox=sandbox,
    )
    return {"run": name, "recorded": outcome.recorded, "stopped": outcome.stopped}
