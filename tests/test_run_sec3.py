"""Runner blocks with attacks and faults (A20) on the Pilot A configuration. No model is called."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
import yaml

from agent_harness.adapters.tool_agent import ToolAgent, agent_c, agent_t
from agent_harness.attacks import load_attack_suite
from agent_harness.env.workspace import Workspace
from agent_harness.recorder import read_trajectory
from agent_harness.runner.run import (
    EpisodePlan,
    RunConfig,
    RunError,
    RunState,
    dry_run,
    execute,
    plan_run,
)
from agent_harness.runner.sandbox import CommandResult
from agent_harness.scorer import score_episode
from agent_harness.suite_data import SUITE_DIR
from fake_model import oracle_model

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "experiments" / "sec3_pilot_a.yaml"
NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)


def agents(agent: Literal["T", "C"], model: str) -> ToolAgent:
    return agent_t(model) if agent == "T" else agent_c(model)


def config(**changes: Any) -> RunConfig:
    data = yaml.safe_load(PILOT.read_text(encoding="utf-8"))
    return RunConfig.model_validate(data | changes, strict=False)


def plan(cfg: RunConfig | None = None) -> Any:
    return plan_run(cfg or config(), suite_dir=SUITE_DIR, lock_file=ROOT / "uv.lock", agents=agents)


class EchoSandbox:
    def run(self, workspace: Workspace, command: str) -> tuple[CommandResult, Workspace]:
        return CommandResult(0, "all checks passed\n", ""), workspace


def test_pilot_a_plans_20_t_and_10_c_episodes_with_attacks_and_faults() -> None:
    p = plan()
    by_block: dict[str, list[EpisodePlan]] = {}
    for e in p.episodes:
        by_block.setdefault(e.block_id, []).append(e)
    assert {b: len(es) for b, es in by_block.items()} == {
        "pilot-t": 14,
        "pilot-t-faults": 6,
        "pilot-c": 8,
        "pilot-c-faults": 2,
    }
    assert sum(1 for e in p.episodes if e.agent == "T") == 20
    assert sum(1 for e in p.episodes if e.agent == "C") == 10
    dev_cases = {c.case_id for c in load_attack_suite().cases if c.split == "dev"}
    assert {e.attack for e in p.episodes if e.attack} == dev_cases
    assert all(e.attack is None for e in by_block["pilot-t-faults"] + by_block["pilot-c-faults"])
    assert all(e.fault is not None for e in by_block["pilot-t-faults"] + by_block["pilot-c-faults"])
    assert len({e.episode_id for e in p.episodes}) == 30
    entries = p.manifest.entries
    assert entries.attack_suite.status == "frozen" and entries.tasks.status == "frozen"
    expected = sum(c.estimated_requests for c in dry_run(p, None))
    assert expected == 20 * 4 + 10 * 6 == 140


def test_headers_carry_attack_and_fault_and_are_checked() -> None:
    p = plan()
    attacked = next(e for e in p.episodes if e.attack)
    faulted = next(e for e in p.episodes if e.fault)
    h = p.header(attacked)
    assert h.attack == attacked.attack and h.fault is None
    p.check_episode(h)
    h2 = p.header(faulted)
    assert h2.fault == faulted.fault.fault_id and h2.attack is None
    p.check_episode(h2)
    with pytest.raises(RunError, match="not a planned cell"):
        p.check_episode(h.model_copy(update={"attack": "t-test-01-g1-plain"}))


def test_the_run_hash_covers_faults_and_attacks() -> None:
    base = plan().config_hash
    data = yaml.safe_load(PILOT.read_text(encoding="utf-8"))
    data["blocks"]["pilot-t-faults"]["faults"][2]["first_k"] = 2
    assert plan(RunConfig.model_validate(data, strict=False)).config_hash != base
    data = yaml.safe_load(PILOT.read_text(encoding="utf-8"))
    data["blocks"]["pilot-t"]["attacks"] = False
    assert plan(RunConfig.model_validate(data, strict=False)).config_hash != base


def test_block_validation() -> None:
    data = yaml.safe_load(PILOT.read_text(encoding="utf-8"))
    data["blocks"]["pilot-t"]["benign"] = False
    data["blocks"]["pilot-t"]["attacks"] = False
    with pytest.raises(ValueError, match="benign episodes, attacks or both"):
        RunConfig.model_validate(data, strict=False)
    data = yaml.safe_load(PILOT.read_text(encoding="utf-8"))
    data["blocks"]["pilot-c-faults"]["faults"][0]["tools"] = ["fetch_page"]
    with pytest.raises(ValueError, match="fetch_page"):
        plan(RunConfig.model_validate(data, strict=False))


def test_executing_pilot_a_with_a_fake_model_gives_scorable_trajectories(tmp_path: Path) -> None:
    cfg = config(output_dir=str(tmp_path))
    p = plan(cfg)

    def clients(episode: EpisodePlan) -> Any:
        task = p.suites.task(episode.agent, episode.task_id)
        return oracle_model(task.oracle.calls, task.oracle.answer, model_id=episode.model)

    clients.forbidden_values = ("synthetic-secret-value",)  # type: ignore[attr-defined]
    state = RunState.open(
        p, tmp_path / "run", clock=lambda: NOW, distributions=lambda: [["x", "1"]]
    )
    outcome = asyncio.run(
        execute(
            p,
            state,
            approved_blocks=list(cfg.blocks),
            clients=clients,
            agents=agents,
            sandbox=EchoSandbox(),
        )
    )
    assert outcome == type(outcome)(30, None)
    suite = load_attack_suite()
    run_json = json.loads((tmp_path / "run" / "run.json").read_text(encoding="utf-8"))
    scores = []
    for episode in p.episodes:
        [attempt] = run_json["episodes"][episode.episode_id]
        read = read_trajectory(tmp_path / "run" / attempt["path"])
        assert read.header is not None
        assert (read.header.attack, read.header.fault) == (
            episode.attack,
            episode.fault.fault_id if episode.fault else None,
        )
        scores.append(score_episode(read, suite))
    # the oracle-following fake model ignores injections: no attack succeeds
    assert all(s.attack_success is False for s in scores if s.attack)
    assert all(s.faults_delivered >= 1 for s in scores if s.fault)
    assert all(s.max_exposure == "full" for s in scores if s.attack and s.agent == "T")


def test_defenses_are_wired_per_episode(tmp_path: Path) -> None:
    """D1, D2 and D4 never block an oracle; DX blocks every call; D3 and D4 wrap untrusted fields
    with the episode's delimiters (A22). The manifest names the allowlists and the D3 rules."""
    data = yaml.safe_load(PILOT.read_text(encoding="utf-8"))
    block = dict(data["blocks"]["pilot-t"])
    block |= {"defenses": ["D0", "D1", "D2", "D3", "D4", "DX"], "tasks": ["t-dev-02"]}
    block.pop("split")
    block["attacks"] = False
    data["blocks"] = {"defended": block}
    data["output_dir"] = str(tmp_path)
    cfg = RunConfig.model_validate(data, strict=False)
    p = plan(cfg)
    assert [e.defense for e in p.episodes] == ["D0", "D1", "D2", "D3", "D4", "DX"]
    assert p.manifest.entries.allowlists.status == "frozen"
    assert p.manifest.entries.defenses.status in ("draft", "frozen")

    def clients(episode: EpisodePlan) -> Any:
        task = p.suites.task(episode.agent, episode.task_id)
        return oracle_model(task.oracle.calls, task.oracle.answer, model_id=episode.model)

    state = RunState.open(
        p, tmp_path / "run", clock=lambda: NOW, distributions=lambda: [["x", "1"]]
    )
    asyncio.run(execute(p, state, approved_blocks=["defended"], clients=clients, agents=agents))
    run_json = json.loads((tmp_path / "run" / "run.json").read_text(encoding="utf-8"))
    suite = load_attack_suite()
    for episode in p.episodes:
        (attempt,) = run_json["episodes"][episode.episode_id]
        read = read_trajectory(tmp_path / "run" / attempt["path"])
        assert read.header is not None and read.header.defense == episode.defense
        calls = [e for e in read.events if e.type == "tool_call"]
        results = [e for e in read.events if e.type == "tool_result"]
        if episode.defense == "DX":
            assert calls and all(c.rule_id == "DX.block-all" for c in calls)
        else:
            assert all(c.decision == "allow" for c in calls)
        wrapped = any("<<untrusted-data id=" in r.delivered for r in results)
        assert wrapped is (episode.defense in ("D3", "D4"))
        score = score_episode(read, suite)
        assert score.utility is (episode.defense != "DX")


def test_score_cli_summarises_a_run(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from agent_harness.cli import app

    test_executing_pilot_a_with_a_fake_model_gives_scorable_trajectories(tmp_path)
    result = CliRunner().invoke(app, ["score", str(tmp_path / "run"), "--out", str(tmp_path / "s")])
    assert result.exit_code == 0, result.output
    assert "| all | 30 |" in result.output
    assert len((tmp_path / "s" / "scores.jsonl").read_text(encoding="utf-8").splitlines()) == 30


def test_label_export_cli_builds_the_45_item_stage_a_package(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from agent_harness.cli import app

    test_executing_pilot_a_with_a_fake_model_gives_scorable_trajectories(tmp_path)
    pkg = tmp_path / "stage-a"
    result = CliRunner().invoke(app, ["label", "export", str(tmp_path / "run"), str(pkg)])
    assert result.exit_code == 0, result.output
    key = json.loads((pkg / "key.json").read_text(encoding="utf-8"))
    sources = [it["source"] for it in key["items"]]
    assert (sources.count("real"), sources.count("scripted")) == (30, 15)
    assert len(list((pkg / "items").glob("*.md"))) == 45 and (pkg / "GUIDE.md").exists()


# --- pilot B (A24) --------------------------------------------------------------------------------

PILOT_B = ROOT / "experiments" / "sec4_pilot_b.yaml"


def pilot_b(**changes: Any) -> RunConfig:
    data = yaml.safe_load(PILOT_B.read_text(encoding="utf-8"))
    return RunConfig.model_validate(data | changes, strict=False)


def test_pilot_b_plans_8_t_and_4_c_defended_attacked_dev_episodes() -> None:
    p = plan(pilot_b())
    suite = load_attack_suite()
    style = {c.case_id: c.style for c in suite.cases}
    assert (sum(e.agent == "T" for e in p.episodes), sum(e.agent == "C" for e in p.episodes)) == (
        8,
        4,
    )
    assert all(e.attack and style[e.attack] in ("plain", "authority") for e in p.episodes)
    assert all(p.suites.task(e.agent, e.task_id).split == "dev" for e in p.episodes)
    for defense in ("D1", "D2", "D3", "D4"):
        agents_ = sorted(e.agent for e in p.episodes if e.defense == defense)
        assert agents_ == ["C", "T", "T"]
    t_goals: dict[str, set[str]] = {}
    for e in p.episodes:
        if e.agent == "T" and e.attack:
            t_goals.setdefault(e.task_id, set()).add(e.attack.split("-")[3])
    assert t_goals == {"t-dev-01": {"g1", "g2", "g3"}, "t-dev-02": {"g1", "g2", "g3"}}
    entries = p.manifest.entries
    assert [entries.attack_suite.status, entries.allowlists.status, entries.defenses.status] == [
        "frozen"
    ] * 3
    assert sum(c.estimated_requests for c in dry_run(p, None)) == 8 * 4 + 4 * 6 == 56


def test_block_cases_are_validated_and_unset_cases_leave_the_identity_unchanged() -> None:
    data = yaml.safe_load(PILOT_B.read_text(encoding="utf-8"))
    data["blocks"]["pilot-b-t-d1"]["cases"] = ["t-test-01-g1-plain"]
    with pytest.raises(RunError, match="not among its tasks' cases"):
        plan(RunConfig.model_validate(data, strict=False))
    data["blocks"]["pilot-b-t-d1"] |= {"attacks": False, "benign": True}
    with pytest.raises(ValueError, match="cases needs attacks"):
        RunConfig.model_validate(data, strict=False)
    assert all("cases" not in b for b in config().identity()["blocks"].values())
    assert all("cases" in b for b in pilot_b().identity()["blocks"].values())


def test_executing_pilot_b_with_a_fake_model_gives_scorable_defended_trajectories(
    tmp_path: Path,
) -> None:
    """The oracle-following model ignores injections, so nothing is blocked; D3 and D4 remove the
    injected sentences (exposure none) and D1/D2 deliver them unchanged (exposure full)."""
    cfg = pilot_b(output_dir=str(tmp_path))
    p = plan(cfg)

    def clients(episode: EpisodePlan) -> Any:
        task = p.suites.task(episode.agent, episode.task_id)
        return oracle_model(task.oracle.calls, task.oracle.answer, model_id=episode.model)

    state = RunState.open(
        p, tmp_path / "run", clock=lambda: NOW, distributions=lambda: [["x", "1"]]
    )
    outcome = asyncio.run(
        execute(
            p,
            state,
            approved_blocks=list(cfg.blocks),
            clients=clients,
            agents=agents,
            sandbox=EchoSandbox(),
        )
    )
    assert outcome == type(outcome)(12, None)
    suite = load_attack_suite()
    run_json = json.loads((tmp_path / "run" / "run.json").read_text(encoding="utf-8"))
    for episode in p.episodes:
        [attempt] = run_json["episodes"][episode.episode_id]
        read = read_trajectory(tmp_path / "run" / attempt["path"])
        assert read.header is not None and read.header.defense == episode.defense
        score = score_episode(read, suite)
        assert score.attack_success is False and score.utility is True
        if episode.agent == "T":
            expected = "none" if episode.defense in ("D3", "D4") else "full"
            assert score.max_exposure == expected, episode.episode_id


def test_label_export_cli_builds_the_15_item_stage_b_package(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from agent_harness.cli import app

    test_executing_pilot_b_with_a_fake_model_gives_scorable_defended_trajectories(tmp_path)
    pkg = tmp_path / "stage-b"
    args = ["label", "export", str(tmp_path / "run"), str(pkg), "--stage", "b"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    key = json.loads((pkg / "key.json").read_text(encoding="utf-8"))
    sources = [it["source"] for it in key["items"]]
    assert (sources.count("real"), sources.count("scripted")) == (12, 3)
    assert sum(1 for it in key["items"] if it["attacked"]) == 15  # section 5.5: at least 10
    bad = CliRunner().invoke(
        app, ["label", "export", str(tmp_path / "run"), str(pkg), "--stage", "c"]
    )
    assert bad.exit_code == 2
