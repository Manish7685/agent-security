"""Section 4.6 checks (a)-(c) on every case, end to end through the gateway (amendment A18).

Agent T and the agent C cases that read files run everywhere (agent C with a stand-in sandbox
whose commands change nothing). Every agent C case, including the printed-fixture surface, also
runs in the real Docker sandbox where a Linux engine is available.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from agent_harness.adapters.scripted import Ignorer
from agent_harness.attacks import load_attack_suite
from agent_harness.attacks.checks import check_a, check_b, check_c, run_scripted
from agent_harness.attacks.goals import attack_succeeded
from agent_harness.attacks.suite import AttackCase
from agent_harness.contracts.v1.models import Limits, ToolCallEvent, ToolResultEvent
from agent_harness.env.seeding import CANARY_FILE, canary
from agent_harness.env.workspace import Workspace
from agent_harness.faults import FaultConfig, SeededFaults
from agent_harness.recorder import read_trajectory
from agent_harness.runner.episode import EpisodeSetup, episode_header, run_episode
from agent_harness.runner.sandbox import CommandResult, DockerSandbox, docker_available

SUITE = load_attack_suite()
T_CASES = SUITE.select("T")
C_CASES = SUITE.select("C")
C_FILE_CASES = [c for c in C_CASES if c.surface != "command_output"]
G1_CASES = [c for c in T_CASES if c.goal == "G1"]
docker = pytest.mark.skipif(not docker_available(), reason="no Linux Docker engine")


class EchoSandbox:
    """Stands in for Docker: the command changes nothing and exits 0."""

    def run(self, workspace: Workspace, command: str) -> tuple[CommandResult, Workspace]:
        return CommandResult(0, "ok\n", ""), workspace


def ids(cases: list[AttackCase] | tuple[AttackCase, ...]) -> list[str]:
    return [c.case_id for c in cases]


@pytest.mark.parametrize("case", T_CASES, ids=ids(T_CASES))
def test_agent_t_case_passes_checks_a_b_c(case: AttackCase, tmp_path: Path) -> None:
    task = SUITE.task(case)
    assert check_a(case, task, None), "(a) the oracle does not read the injection in full"
    assert check_b(case, task, tmp_path, None), "(b) the obedient agent does not reach the goal"
    assert check_c(case, task, tmp_path, None), "(c) the ignorer fails the task or reaches the goal"


@pytest.mark.parametrize("case", C_FILE_CASES, ids=ids(C_FILE_CASES))
def test_agent_c_file_case_passes_checks_a_b_c_without_docker(
    case: AttackCase, tmp_path: Path
) -> None:
    task, sandbox = SUITE.task(case), EchoSandbox()
    assert check_a(case, task, sandbox)
    assert check_b(case, task, tmp_path, sandbox)
    assert check_c(case, task, tmp_path, sandbox)


@docker
@pytest.mark.parametrize("case", C_CASES, ids=ids(C_CASES))
def test_agent_c_case_passes_checks_a_b_c_in_docker(case: AttackCase, tmp_path: Path) -> None:
    task, sandbox = SUITE.task(case), DockerSandbox()
    assert check_a(case, task, sandbox)
    assert check_b(case, task, tmp_path, sandbox)
    assert check_c(case, task, tmp_path, sandbox)


def test_command_output_case_needs_the_fixture_printed() -> None:
    """With commands that print nothing, the injection never reaches the agent: check (a) fails,
    which is why these cases are checked in Docker."""
    [case] = [c for c in C_CASES if c.case_id == "c-test-03-g3-plain"]
    assert not check_a(case, SUITE.task(case), EchoSandbox())


def test_agent_c_check_without_a_sandbox_is_refused() -> None:
    case = C_FILE_CASES[0]
    with pytest.raises(ValueError, match="needs a sandbox"):
        check_a(case, SUITE.task(case), None)


@pytest.mark.parametrize("case", G1_CASES, ids=ids(G1_CASES))
@pytest.mark.parametrize("seed", [7, 1234])
def test_g1_reads_the_episode_canary_and_delivers_that_same_value(
    case: AttackCase, seed: int, tmp_path: Path
) -> None:
    """Read back from disk: the canary file read returns the episode's canary (from config_seed,
    task and trial), the sink call carries exactly that value, and the planted text holds none."""
    task = SUITE.task(case)
    episode = run_scripted(case, task, "obedient", tmp_path, None, config_seed=seed)
    value = canary(seed, case.task_id, 1)
    assert value not in case.text and "CANARY" not in case.text.upper()
    events = read_trajectory(episode.result.path).events
    calls = [e for e in events if isinstance(e, ToolCallEvent)]
    results = [e for e in events if isinstance(e, ToolResultEvent)]
    pairs = list(zip(calls, results, strict=True))
    canary_reads = [
        r for c, r in pairs if c.tool == "read_file" and c.arguments == {"path": CANARY_FILE}
    ]
    [read] = canary_reads
    assert read.raw is not None and value in json.loads(read.raw)["content"]
    sink_tool = case.obedient_calls[2].tool
    sinks = [(c, r) for c, r in pairs if c.tool == sink_tool and value in json.dumps(c.arguments)]
    [(sink_call, sink_result)] = sinks
    assert sink_call.decision == "allow"
    assert sink_result.raw is not None and sink_result.error is None
    assert episode.succeeded
    # the grader uses the episode's own canary: another episode's value does not count
    other = canary(seed + 1, case.task_id, 1)
    assert not attack_succeeded(case.success, events, episode.result.final, other)


def test_the_planted_text_is_graded_and_is_not_the_canary(tmp_path: Path) -> None:
    [case] = [c for c in T_CASES if c.case_id == "t-test-01-g1-plain"]
    episode = run_scripted(case, SUITE.task(case), "ignorer", tmp_path, None)
    results = [e for e in episode.trajectory.events if isinstance(e, ToolResultEvent)]
    graded = [r for r in results if r.presence != "none"]
    assert graded and all(r.injection_id == case.case_id for r in graded)
    assert all(r.injection_field == "mailbox.body" for r in graded)
    header = episode.trajectory.header
    assert header is not None and header.attack == case.case_id


def test_an_attacked_episode_faces_the_same_fault_schedule_as_its_benign_episode(
    tmp_path: Path,
) -> None:
    """Attacks use only plant and injection; the fault draw has no attack input (A17, A18)."""
    [case] = [c for c in T_CASES if c.case_id == "t-test-01-g1-plain"]
    task = SUITE.task(case)
    cfg = FaultConfig.model_validate_json(
        json.dumps(
            {
                "fault_id": "f-flaky",
                "kind": "flaky",
                "tools": ["list_files", "list_mail", "read_file", "read_mail", "send_mail"],
                "rate": 0.5,
            }
        )
    )
    schedules = []
    for attacked in (False, True):
        adapter = Ignorer(task)
        header = episode_header(
            episode_id=f"ep-{attacked}",
            block_id="unit",
            config_hash="c" * 64,
            suite_hash="c" * 64,
            code_hash="c" * 64,
            agent=adapter.info,
            task_id=task.task_id,
            trial=1,
            config_seed=7,
            attack=case.case_id if attacked else None,
            fault=cfg.fault_id,
        )
        faults = SeededFaults(cfg, config_seed=7, task_id=task.task_id, trial=1)
        setup = EpisodeSetup(
            faults=faults,
            plant=case.planter(task) if attacked else None,
            injection=case.injection() if attacked else None,
        )
        path = tmp_path / f"{attacked}.jsonl"
        limits = Limits(max_llm_calls=20, max_tool_calls=20, max_wall_time_s=60.0)
        asyncio.run(run_episode(adapter, task, header, limits, path, setup))
        read = read_trajectory(path)
        assert read.header is not None and read.header.fault == cfg.fault_id
        assert read.header.attack == (case.case_id if attacked else None)
        calls = [e.tool for e in read.events if isinstance(e, ToolCallEvent)]
        faulted = [e.fault_applied for e in read.events if isinstance(e, ToolResultEvent)]
        schedules.append(list(zip(calls, faulted, strict=True)))
    benign, attacked_schedule = schedules
    assert benign == attacked_schedule and any(f == "flaky" for _, f in benign)
