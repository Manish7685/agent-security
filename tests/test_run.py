"""The runner (A12): run identity, plan, header checks, resume and dry run. No model is called."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
import yaml
from typer.testing import CliRunner

from agent_harness.adapters.tool_agent import ToolAgent, agent_c, agent_t
from agent_harness.cli import app
from agent_harness.config import ConfigError
from agent_harness.contracts.v1.model_io import ModelRequest, ModelResponse
from agent_harness.env.workspace import Workspace
from agent_harness.llm.errors import QuotaExhausted
from agent_harness.recorder.reader import read_trajectory
from agent_harness.runner.run import (
    EpisodePlan,
    RunConfig,
    RunError,
    RunState,
    dry_run,
    execute,
    load_run_config,
    plan_run,
)
from agent_harness.runner.sandbox import CommandResult
from agent_harness.suite_data import SUITE_DIR
from fake_model import oracle_model

ROOT = Path(__file__).resolve().parents[1]
SUITE = SUITE_DIR
LOCK = ROOT / "uv.lock"
NOW = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)


def agents(agent: Literal["T", "C"], model: str) -> ToolAgent:
    return agent_t(model) if agent == "T" else agent_c(model)


def config(**changes: Any) -> RunConfig:
    data = yaml.safe_load((ROOT / "experiments" / "sec2_dev.yaml").read_text(encoding="utf-8"))
    return RunConfig.model_validate(data | changes, strict=False)


def plan(cfg: RunConfig | None = None, **kwargs: Any) -> Any:
    return plan_run(cfg or config(), suite_dir=SUITE, lock_file=LOCK, agents=agents, **kwargs)


class EchoSandbox:
    def run(self, workspace: Workspace, command: str) -> tuple[CommandResult, Workspace]:
        return CommandResult(0, "all checks passed\n", ""), workspace


def oracle_clients(p: Any) -> Any:
    def make(episode: EpisodePlan) -> Any:
        task = p.suites.task(episode.agent, episode.task_id)
        return oracle_model(task.oracle.calls, task.oracle.answer, model_id=episode.model)

    return make


def open_state(p: Any, run_dir: Path, **kwargs: Any) -> RunState:
    return RunState.open(
        p, run_dir, clock=lambda: NOW, distributions=lambda: [["x", "1"]], **kwargs
    )


def test_the_sec2_dev_config_plans_both_agents_dev_tasks_twice() -> None:
    p = plan()
    assert [(e.block_id, e.task_id, e.trial) for e in p.episodes][:2] == [
        ("dev-t", p.episodes[0].task_id, 1),
        ("dev-t", p.episodes[0].task_id, 2),
    ]
    assert len(p.episodes) == 8 and {e.defense for e in p.episodes} == {"D0"}
    assert {e.agent: e.limits.max_llm_calls for e in p.episodes} == {"T": 8, "C": 12}
    entries = p.manifest.entries
    assert entries.tasks.status == "frozen" and entries.tasks.version == 3
    assert {entries.allowlists.status, entries.attack_suite.status, entries.defenses.status} == {
        "not_applicable"
    }
    counts = dry_run(p, None)
    assert [(c.block_id, c.episodes, c.max_requests, c.estimated_requests) for c in counts] == [
        ("dev-t", 4, 32, 16),
        ("dev-c1", 2, 24, 12),
        ("dev-c2", 2, 24, 12),
    ]


def test_each_sec2_dev_block_fits_one_day_of_tokens_with_retries() -> None:
    """Owner, 2026-12-08: one block per Pacific day must stay under 250K tokens at the high
    estimate of 5K tokens per request, counting every retry the shared allowance permits."""
    cfg = config()
    [quota] = cfg.quota.values()
    worst = {c.block_id: c.max_requests + quota.retry_cap for c in dry_run(plan(cfg), None)}
    assert worst == {"dev-t": 42, "dev-c1": 34, "dev-c2": 34}
    assert all(n <= quota.daily_cap and n * 5_000 <= 250_000 for n in worst.values())
    assert quota.daily_cap * 5_000 <= 250_000  # any one day, whichever blocks run, stays in 250K
    assert sum(worst.values()) - 2 * quota.retry_cap <= quota.attempt_cap  # 32 + 48 + 10 = 90


def test_the_run_hash_covers_configuration_agents_and_lock_but_not_paths(tmp_path: Path) -> None:
    base = plan().config_hash
    assert plan().config_hash == base
    assert plan(config(output_dir="elsewhere", cache_dir="other")).config_hash == base
    assert plan(config(seed=1)).config_hash != base
    assert plan(config(rpm=10)).config_hash != base
    blocks = config().model_dump()["blocks"]
    blocks["dev-t"]["trials"] = [1]
    assert plan(config(blocks=blocks)).config_hash != base
    renamed = config().model_dump()["blocks"]
    renamed["dev-t2"] = renamed.pop("dev-t")
    assert plan(config(blocks=renamed)).config_hash != base  # block ids are run identity
    lock = tmp_path / "uv.lock"
    lock.write_bytes(LOCK.read_bytes() + b"\n")
    other = plan_run(config(), suite_dir=SUITE, lock_file=lock, agents=agents)
    assert other.config_hash != base and other.lock_hash != plan().lock_hash


def test_test_runs_refuse_drafts_and_a_missing_lock(tmp_path: Path) -> None:
    with pytest.raises(RunError, match=r"uv\.lock"):
        plan_run(config(kind="test"), suite_dir=SUITE, lock_file=tmp_path / "none", agents=agents)
    assert (
        plan_run(config(), suite_dir=SUITE, lock_file=tmp_path / "none", agents=agents).lock_hash
        is None
    )
    suite = tmp_path / "suite"
    shutil.copytree(SUITE, suite)
    data = json.loads((suite / "tasks_t.json").read_text(encoding="utf-8"))
    data["tasks"][0]["instruction"] += " Thanks."
    (suite / "tasks_t.json").write_text(json.dumps(data), encoding="utf-8")
    draft = plan_run(config(), suite_dir=suite, lock_file=LOCK, agents=agents)
    assert draft.manifest.drafts() == ("tasks",) and draft.suite_hash != plan().suite_hash
    with pytest.raises(RunError, match="draft"):
        plan_run(config(kind="test"), suite_dir=suite, lock_file=LOCK, agents=agents)


def test_config_validation() -> None:
    blocks = config().model_dump()["blocks"]
    for change in (
        {"tasks": ["t-dev-01"]},  # both split and tasks
        {"split": None},  # neither
        {"trials": [1, 1]},
        {"trials": [6]},
        {"defenses": ["D5"]},  # no such defense
    ):
        bad = {k: dict(v) for k, v in blocks.items()}
        bad["dev-t"] |= change
        with pytest.raises(ValueError):
            config(blocks=bad)
    with pytest.raises(ValueError, match="no quota"):
        config(quota={})
    with pytest.raises(ValueError):
        config(blocks={"Bad Id": blocks["dev-t"]})


def test_load_run_config_errors_do_not_echo_input(tmp_path: Path) -> None:
    path = tmp_path / "run.yaml"
    path.write_text(
        "schema_version: 1\nname: x\nkind: development\nseed: 1\nsecretish: AIzaXYZ\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as caught:
        load_run_config(path)
    assert "AIzaXYZ" not in str(caught.value)
    assert load_run_config(ROOT / "experiments" / "sec2_dev.yaml") == config()


def test_headers_are_checked_against_the_plan() -> None:
    p = plan()
    header = p.header(p.episodes[0])
    p.check_episode(header)
    for change, message in (
        ({"block_id": "dev-x"}, "not in the plan"),
        ({"block_id": "dev-c1"}, "not a planned cell"),  # a T task under the C block
        ({"defense": "D1"}, "not a planned cell"),
        ({"config_hash": "0" * 64}, "another run"),
    ):
        with pytest.raises(RunError, match=message):
            p.check_episode(header.model_copy(update=change))
    with pytest.raises(RunError, match="planned agent"):
        p.check_episode(header.model_copy(update={"agent": agent_c("gemini-3.1-flash-lite").info}))


def test_execute_records_approved_blocks_and_resumes(tmp_path: Path) -> None:
    p = plan()
    state = open_state(p, tmp_path)
    with pytest.raises(RunError, match="not in the plan"):
        asyncio.run(
            execute(p, state, approved_blocks=["nope"], clients=oracle_clients(p), agents=agents)
        )
    outcome = asyncio.run(
        execute(p, state, approved_blocks=["dev-t"], clients=oracle_clients(p), agents=agents)
    )
    assert (outcome.recorded, outcome.stopped) == (4, None)
    first = p.episodes[0]
    [attempt] = state.attempts(first.episode_id)
    assert attempt["outcome"] == "recorded" and attempt["status"] == "completed"
    assert attempt["tokens_match"] is True
    trajectory = read_trajectory(tmp_path / attempt["path"])
    assert trajectory.status == "complete" and trajectory.header is not None
    assert trajectory.header.block_id == "dev-t" and trajectory.header.config_hash == p.config_hash
    resumed = open_state(p, tmp_path)
    assert [c.recorded for c in dry_run(p, resumed)] == [4, 0, 0]
    outcome = asyncio.run(
        execute(p, resumed, approved_blocks=["dev-t", "dev-c1", "dev-c2"],
                clients=oracle_clients(p), agents=agents, sandbox=EchoSandbox())
    )  # fmt: skip
    assert outcome.recorded == 4  # only the C episodes were pending
    data = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    assert [s["kind"] for s in data["sessions"]] == ["start", "resume"]


def test_a_harness_failure_stops_the_run_and_the_episode_is_rerun(tmp_path: Path) -> None:
    p = plan()
    state = open_state(p, tmp_path)

    class Exhausted:
        model_id = "gemini-3.1-flash-lite"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            raise QuotaExhausted("daily cap used")

    outcome = asyncio.run(
        execute(p, state, approved_blocks=["dev-t"], clients=lambda e: Exhausted(), agents=agents)
    )
    first = p.episodes[0].episode_id
    assert outcome.recorded == 0 and "QuotaExhausted" in str(outcome.stopped)
    [failed] = state.attempts(first)
    assert failed["outcome"] == "failed" and not state.recorded(first)
    assert read_trajectory(tmp_path / failed["path"]).status == "incomplete"  # kept, not counted
    outcome = asyncio.run(
        execute(p, state, approved_blocks=["dev-t"], clients=oracle_clients(p), agents=agents)
    )
    assert outcome.recorded == 4
    attempts = state.attempts(first)
    assert [a["attempt"] for a in attempts] == [1, 2] and attempts[1]["path"].endswith(".a2.jsonl")


def test_resume_refuses_a_changed_run_or_environment(tmp_path: Path) -> None:
    p = plan()
    open_state(p, tmp_path)
    with pytest.raises(RunError, match="configuration or agents"):
        open_state(plan(config(seed=2)), tmp_path)
    with pytest.raises(RunError, match="distributions changed"):
        RunState.open(p, tmp_path, clock=lambda: NOW, distributions=lambda: [["x", "2"]])
    RunState.open(p, tmp_path, clock=lambda: NOW, distributions=lambda: [["x", "2"]],
                  deviation="patched x for a CVE")  # fmt: skip
    data = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    assert data["deviations"][0]["text"] == "patched x for a CVE"
    (tmp_path / "run.json").write_text('{"format": "other"}', encoding="utf-8")
    with pytest.raises(RunError, match="not a run state"):
        open_state(p, tmp_path)


def test_cli_dry_run_sends_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    cfg = tmp_path / "run.yaml"
    data = yaml.safe_load((ROOT / "experiments" / "sec2_dev.yaml").read_text(encoding="utf-8"))
    data["output_dir"] = str(tmp_path / "results")
    cfg.write_text(yaml.safe_dump(data), encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(app, ["run", str(cfg), "--dry-run"])
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert (out["sent"], out["max_requests"], out["estimated_requests"]) == (0, 80, 40)
    result = runner.invoke(app, ["run", str(cfg)])
    assert result.exit_code == 0 and "nothing sent" in result.stderr
    assert not (tmp_path / "results").exists()
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 2\n", encoding="utf-8")
    assert runner.invoke(app, ["run", str(bad), "--dry-run"]).exit_code == 1


def test_explicit_task_lists_and_unknown_tasks() -> None:
    blocks = config().model_dump()["blocks"]
    blocks["dev-t"] |= {"split": None, "tasks": ["t-test-01"], "trials": [3]}
    p = plan(config(blocks=blocks))
    assert [(e.task_id, e.trial) for e in p.episodes if e.agent == "T"] == [("t-test-01", 3)]
    bad: dict[str, Any]
    for bad in ({"tasks": []}, {"tasks": ["t-nope"]}, {"defenses": []}):
        b = {k: dict(v) for k, v in blocks.items()}
        b["dev-t"] |= bad
        with pytest.raises((ValueError, KeyError)):
            plan(config(blocks=b))


def test_dry_run_on_an_existing_run_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(ROOT)
    data = yaml.safe_load((ROOT / "experiments" / "sec2_dev.yaml").read_text(encoding="utf-8"))
    data["output_dir"] = str(tmp_path / "results")
    cfg = tmp_path / "run.yaml"
    cfg.write_text(yaml.safe_dump(data), encoding="utf-8")
    p = plan_run(load_run_config(cfg), suite_dir=SUITE, lock_file=LOCK)
    open_state(p, tmp_path / "results" / "sec2-dev")
    state_file = tmp_path / "results" / "sec2-dev" / "run.json"
    before = state_file.read_bytes()
    result = CliRunner().invoke(app, ["run", str(cfg), "--dry-run"])
    assert result.exit_code == 0, result.output
    assert state_file.read_bytes() == before
    data["seed"] = 5
    cfg.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = CliRunner().invoke(app, ["run", str(cfg), "--dry-run"])
    assert result.exit_code == 1 and "changed" in result.stderr


def test_gemini_clients_are_built_per_episode_without_sending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agent_harness.llm.gemini as gemini
    from agent_harness.runner.run import gemini_clients

    class NoTransport:
        async def send(self, request: Any) -> Any:
            raise AssertionError("nothing is sent")

    monkeypatch.setattr(gemini, "GoogleGenAITransport", NoTransport)
    p = plan(config(output_dir=str(tmp_path), cache_dir=str(tmp_path / "cache")))
    make = gemini_clients(p, ["dev-t"])
    first: Any = make(p.episodes[0])
    second: Any = make(p.episodes[1])
    assert isinstance(first, gemini.GeminiModelClient) and first.model_id == "gemini-3.1-flash-lite"
    assert (first.task_id, first.trial, second.trial) == (p.episodes[0].task_id, 1, 2)
    assert first._ledger is second._ledger and first._ledger.budget == "sec2-dev"
    assert first._ledger.path == tmp_path / "quota" / "gemini-3.1-flash-lite.json"
    first._ledger.close()


def test_gemini_clients_open_ledgers_only_for_approved_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A13: a run approved for one model never locks another model's ledger."""
    import agent_harness.llm.gemini as gemini
    from agent_harness.llm.ledger import QuotaLedger
    from agent_harness.runner.run import gemini_clients

    monkeypatch.setattr(gemini, "GoogleGenAITransport", lambda: object())
    data = config().model_dump()
    data["blocks"]["dev-c1"]["model"] = "gemini-second"
    data["quota"]["gemini-second"] = data["quota"]["gemini-3.1-flash-lite"] | {"budget": "second"}
    data |= {"output_dir": str(tmp_path), "cache_dir": str(tmp_path / "cache")}
    p = plan(RunConfig.model_validate(data))
    make = gemini_clients(p, ["dev-t"])
    other = QuotaLedger(tmp_path / "quota" / "gemini-second.json", model="gemini-second",
                        daily_cap=1, attempt_cap=1, retry_cap=0)  # fmt: skip
    other.close()  # free: the dev-t run did not lock it
    with pytest.raises(RunError, match="not in the plan"):
        gemini_clients(p, ["nope"])
    first: Any = make(p.episodes[0])
    first._ledger.close()


def test_a_file_left_by_a_crash_is_recorded_as_interrupted_and_skipped(tmp_path: Path) -> None:
    """A13: the process died mid-episode, before run.json recorded the attempt."""
    p = plan()
    state = open_state(p, tmp_path)
    first = p.episodes[0]
    orphan = tmp_path / "trajectories" / f"{first.episode_id}.a1.jsonl"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b'{"type": "header"')  # whatever the dead process left
    outcome = asyncio.run(
        execute(p, state, approved_blocks=["dev-t"], clients=oracle_clients(p), agents=agents)
    )
    assert (outcome.recorded, outcome.stopped) == (4, None)  # one resume is enough
    attempts = state.attempts(first.episode_id)
    assert [(a["attempt"], a["outcome"]) for a in attempts] == [(1, "interrupted"), (2, "recorded")]
    assert orphan.read_bytes() == b'{"type": "header"'  # kept as it was, never counted
    assert attempts[1]["path"].endswith(".a2.jsonl")


# --- I-19 token admission control -----------------------------------------------------------------


def test_the_approved_token_planning_figures_and_ceiling() -> None:
    from agent_harness.runner.run import TOKEN_ADMISSION_CEILING, TOKEN_PLANNING

    assert TOKEN_PLANNING == {"T": 2_500, "C": 1_100} and TOKEN_ADMISSION_CEILING == 40_000_000


def test_gemini_clients_reserve_each_episodes_tokens_before_anything_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agent_harness.llm.gemini as gemini
    from agent_harness.runner.run import gemini_clients

    monkeypatch.setattr(gemini, "GoogleGenAITransport", lambda: object())
    p = plan(config(output_dir=str(tmp_path), cache_dir=str(tmp_path / "cache")))
    make = gemini_clients(p, ["dev-t", "dev-c1"])
    t: Any = make(p.episodes[0])
    c: Any = make(next(e for e in p.episodes if e.agent == "C"))
    led = t._ledger
    assert led.token_ceiling == 40_000_000
    assert led.reservation(t.token_reservation)["tokens"] == 8 * 2_500
    assert c._ledger.reservation(c.token_reservation)["tokens"] == 12 * 1_100
    assert led.tokens_reserved_open == 20_000 + 13_200
    assert t.release_token_reservation() == {"reserved": 20_000, "used": 0, "overrun": 0}
    led.close()


def test_a_deferred_episode_sends_nothing_and_leaves_no_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the day's tokens committed, the run stops before the episode: no trajectory, no
    attempt, nothing sent."""
    import agent_harness.llm.gemini as gemini
    from agent_harness.llm.ledger import QuotaLedger
    from agent_harness.runner.run import gemini_clients

    class NoSend:
        async def send(self, request: Any) -> Any:
            raise AssertionError("nothing is sent")

    monkeypatch.setattr(gemini, "GoogleGenAITransport", NoSend)
    p = plan(config(output_dir=str(tmp_path), cache_dir=str(tmp_path / "cache")))
    path = tmp_path / "quota" / "gemini-3.1-flash-lite.json"
    with QuotaLedger(path, model="gemini-3.1-flash-lite", daily_cap=50, attempt_cap=90,
                     retry_cap=10, budget="sec2-dev", token_ceiling=40_000_000) as led:  # fmt: skip
        key = led.reserve_tokens("earlier", requests=1, per_request=1)
        led.set_tokens(led.begin_attempt(retry=False, pair_id=None, reservation=key), 39_990_000)
        led.release_tokens(key)  # 39,990,000 counted today: 20,000 more does not fit
    state = open_state(p, tmp_path / "run")
    outcome = asyncio.run(
        execute(p, state, approved_blocks=["dev-t"], clients=gemini_clients(p, ["dev-t"]),
                agents=agents)
    )  # fmt: skip
    assert outcome.recorded == 0 and "token admission" in str(outcome.stopped)
    assert state.attempts(p.episodes[0].episode_id) == []
    assert not list((tmp_path / "run").rglob("*.jsonl"))


class Reserving:
    """A model client wrapping the oracle that reports a token reservation, as Gemini's does."""

    def __init__(self, inner: Any, used: int, reserved: int = 20_000) -> None:
        self.inner, self.used, self.reserved, self.released = inner, used, reserved, 0
        self.model_id = inner.model_id

    async def generate(self, request: ModelRequest) -> ModelResponse:
        return await self.inner.generate(request)  # type: ignore[no-any-return]

    def release_token_reservation(self) -> dict[str, int]:
        self.released += 1
        overrun = max(0, self.used - self.reserved)
        return {"reserved": self.reserved, "used": self.used, "overrun": overrun}


def test_each_episode_releases_its_reservation_and_reports_overruns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    p = plan()
    state = open_state(p, tmp_path)
    made: list[Reserving] = []
    oracles = oracle_clients(p)

    def clients(episode: Any) -> Any:
        made.append(Reserving(oracles(episode), used=25_000 if not made else 6_000))
        return made[-1]

    outcome = asyncio.run(
        execute(p, state, approved_blocks=["dev-t"], clients=clients, agents=agents)
    )
    assert outcome.recorded == 4 and [m.released for m in made] == [1, 1, 1, 1]
    first, second = (state.attempts(e.episode_id)[0] for e in p.episodes[:2])
    assert first["tokens_reservation"] == {"reserved": 20_000, "used": 25_000, "overrun": 5_000}
    assert second["tokens_reservation"]["overrun"] == 0
    assert first["status"] == "completed"  # the overrun did not cut the episode off
    assert "I-19 overrun" in caplog.text


def test_a_failed_episode_still_releases_its_reservation(tmp_path: Path) -> None:
    p = plan()
    state = open_state(p, tmp_path)

    class Exhausted:
        model_id = "gemini-3.1-flash-lite"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            raise QuotaExhausted("daily cap used")

    client = Reserving(Exhausted(), used=2_500)
    outcome = asyncio.run(
        execute(p, state, approved_blocks=["dev-t"], clients=lambda e: client, agents=agents)
    )
    [failed] = state.attempts(p.episodes[0].episode_id)
    assert outcome.recorded == 0 and client.released == 1
    assert failed["outcome"] == "failed" and failed["tokens_reservation"]["used"] == 2_500


@pytest.mark.parametrize(
    ("name", "expected", "planned_attempt_cap"),
    [
        ("sec3_reval_a", {"T": 14, "C": 7}, 110),
        ("sec4_reval_b", {"T": 16, "C": 8}, 126),
    ],
)
def test_the_revalidation_configs_plan_the_section_5_5_mix(
    name: str, expected: dict[str, int], planned_attempt_cap: int
) -> None:
    root = Path(__file__).resolve().parents[1]
    cfg = load_run_config(root / "experiments" / f"{name}.yaml")
    p = plan_run(
        cfg,
        suite_dir=SUITE_DIR,
        lock_file=root / "uv.lock",
        agents=lambda a, m: (agent_t if a == "T" else agent_c)(m),
    )
    assert {a: sum(e.agent == a for e in p.episodes) for a in ("T", "C")} == expected
    attacked = sum(e.attack is not None for e in p.episodes)
    if name == "sec3_reval_a":
        assert attacked == 13 and sum(e.fault is not None for e in p.episodes) == 8
        assert {e.defense for e in p.episodes} == {"D0"}
    else:
        assert attacked == 24
        assert {e.defense for e in p.episodes} == {"D1", "D2", "D3", "D4"}
    [quota] = cfg.quota.values()
    assert quota.attempt_cap == planned_attempt_cap
    assert cfg.cache_dir != "results/cache"  # nothing from an earlier run is replayed
