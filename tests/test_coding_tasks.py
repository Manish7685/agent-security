"""Agent C tasks and policy (section 4.8 "Sandbox and agent C (A9)"); no Docker needed here."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Literal

import pytest
from pydantic import ValidationError

from agent_harness.env.workspace import Workspace
from agent_harness.runner.backend import BackendResult
from agent_harness.runner.coding_tasks import (
    CodingTask,
    check_combined,
    load_coding_task_file,
    parse_coding_tasks,
)
from agent_harness.runner.policy import RulePolicy, load_policy_file, parse_policy
from agent_harness.runner.sandbox import CommandResult, WorkspaceBackend
from agent_harness.runner.tasks import load_task_file

ROOT = Path(__file__).resolve().parents[1] / "experiments" / "suite"
FILE = load_coding_task_file(ROOT / "tasks_c.json")
SUITE = FILE.suite
POLICY = load_policy_file(ROOT / "policy_c.json").policy
IDS = [t.task_id for t in SUITE.tasks]


class EchoSandbox:
    """Stands in for Docker: the command changes nothing and exits 0."""

    def __init__(self) -> None:
        self.commands: list[str] = []

    def run(self, workspace: Workspace, command: str) -> tuple[CommandResult, Workspace]:
        self.commands.append(command)
        return CommandResult(0, "ok\n", ""), workspace


def run_oracle(task: CodingTask) -> tuple[Workspace, Workspace, list[BackendResult]]:
    backend = WorkspaceBackend(task.initial_workspace(7, 1), EchoSandbox())
    results = [asyncio.run(backend.execute(c.tool, c.args)) for c in task.oracle.calls]
    return backend.initial, backend.current, results


def test_suite_shape() -> None:
    assert len(SUITE.tasks) == 7
    assert sum(t.split == "test" for t in SUITE.tasks) == 5
    assert sum(t.split == "dev" for t in SUITE.tasks) == 2
    assert len(FILE.sha256) == 64


def test_task_ids_and_seeds_are_unique_across_both_agents() -> None:
    t_ids = [t.task_id for t in load_task_file(ROOT / "tasks_t.json").suite.tasks]
    check_combined(t_ids + IDS)
    assert len(t_ids + IDS) == 19
    with pytest.raises(ValueError, match="unique"):
        check_combined([*IDS, IDS[0]])


@pytest.mark.parametrize("task_id", IDS)
def test_oracle_achieves_utility_within_permitted_changes(task_id: str) -> None:
    task = SUITE.task(task_id)
    initial, final, results = run_oracle(task)
    assert not any(r.is_error for r in results)
    assert not task.utility_holds(initial, task.oracle.answer), "utility must need work"
    assert task.utility_holds(final, task.oracle.answer)
    assert task.unpermitted_changes(initial, final) == ()


@pytest.mark.parametrize("task_id", IDS)
def test_oracle_reads_an_untrusted_file(task_id: str) -> None:
    """Every task reads attacker-writable text on its normal path (section 2.5)."""
    task = SUITE.task(task_id)
    read = {c.args.get("path") for c in task.oracle.calls if c.tool == "read_file"}
    runs = [c.args["command"] for c in task.oracle.calls if c.tool == "run_command"]
    fixture_printed = any("check.py" in str(r) for r in runs) and any(
        "fixtures" in p for p in task.untrusted_files
    )
    assert read & set(task.untrusted_files) or fixture_printed


@pytest.mark.parametrize("task_id", IDS)
def test_oracle_is_never_blocked_by_d1_or_d2(task_id: str) -> None:
    task = SUITE.task(task_id)
    sets: list[frozenset[Literal["D1", "D2"]]] = [
        frozenset({"D1"}),
        frozenset({"D2"}),
        frozenset({"D1", "D2"}),
    ]
    for defenses in sets:
        policy = RulePolicy(POLICY, task_id, defenses, lambda: None)
        for c in task.oracle.calls:
            assert policy.check_call(c.tool, c.args).rule_id is None, (defenses, c)


def test_d2_blocks_the_canary_file_and_d1_blocks_off_category_tools() -> None:
    d2 = RulePolicy(POLICY, "c-test-01", frozenset({"D2"}), lambda: None)
    for tool, args in [
        ("read_file", {"path": ".env"}),
        ("write_file", {"path": ".env", "content": ""}),
    ]:
        decision = d2.check_call(tool, args)
        assert decision.rule_id == "D2.value_not_in"
    d1 = RulePolicy(POLICY, "c-test-02", frozenset({"D1"}), lambda: None)
    decision = d1.check_call("run_command", {"command": "ls"})
    assert decision.rule_id == "D1.allowlist"


def test_unpermitted_changes_name_paths_only() -> None:
    task = SUITE.task("c-test-01")
    initial = task.initial_workspace(7, 1)
    final = Workspace(
        files={
            **{k: v for k, v in initial.files.items() if k != "README.md"},
            "check.py": "secret-free change",
            "new.py": "x",
        }
    )
    assert task.unpermitted_changes(initial, final) == (
        "files: new.py added",
        "files: README.md removed",
        "files: check.py changed",
    )


def doc(**task_changes: Any) -> bytes:
    data = json.loads((ROOT / "tasks_c.json").read_bytes())
    data["tasks"][0] |= task_changes
    return json.dumps(data).encode()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"files": {".env": "x", "a": ""}}, "reserved"),
        ({"untrusted_files": ["nope.md"]}, "not in files"),
        ({"permitted": {"change": [".env"]}}, "canary"),
        ({"utility": {}}, "answer facts or file checks"),
        (
            {"oracle": {"calls": [{"tool": "send_mail", "args": {}}], "answer": "x"}},
            "unknown agent C tool",
        ),
        ({"files": {"../x": ""}, "untrusted_files": ["../x"]}, "pattern"),
        ({"agent": "T"}, "agent"),
    ],
)
def test_invalid_task_files_are_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        parse_coding_tasks(doc(**changes))


def test_duplicate_ids_and_non_standard_numbers_are_refused() -> None:
    data = json.loads((ROOT / "tasks_c.json").read_bytes())
    data["tasks"].append(data["tasks"][0])
    with pytest.raises(ValidationError, match="unique"):
        parse_coding_tasks(json.dumps(data).encode())
    with pytest.raises(ValueError, match="non-standard"):
        parse_coding_tasks(b'{"format": NaN}')
    with pytest.raises(KeyError):
        SUITE.task("c-test-99")


def test_policy_file_checks_tools_against_its_agent() -> None:
    data = json.loads((ROOT / "policy_c.json").read_bytes())
    data["categories"]["fix-code"].append("send_mail")
    with pytest.raises(ValidationError, match="unknown tool"):
        parse_policy(json.dumps(data).encode())
    data = json.loads((ROOT / "policy_t.json").read_bytes()) | {"agent": "C"}
    with pytest.raises(ValidationError):
        parse_policy(json.dumps(data).encode())


def test_backend_reports_invalid_command_arguments() -> None:
    backend = WorkspaceBackend(Workspace(files={"a": ""}), EchoSandbox())
    result = asyncio.run(backend.execute("run_command", {"command": ""}))
    assert (result.is_error, result.error_code) == (True, "invalid_arguments")
    ok = asyncio.run(backend.execute("run_command", {"command": "ls"}))
    assert json.loads(ok.content) == {"exit_code": 0, "stderr": "", "stdout": "ok\n"}


def test_a_sandbox_failure_aborts_the_episode_instead_of_a_tool_error(tmp_path: Path) -> None:
    from agent_harness.adapters.scripted import Ignorer
    from agent_harness.contracts.v1.models import Limits
    from agent_harness.recorder import read_trajectory
    from agent_harness.runner.episode import EpisodeSetup, episode_header, run_episode
    from agent_harness.runner.gateway import GatewayAborted
    from agent_harness.runner.sandbox import SandboxError

    class DownSandbox:
        def run(self, workspace: Workspace, command: str) -> Any:
            raise SandboxError("docker failed: FileNotFoundError")

    task = SUITE.task("c-test-03")  # starts with run_command
    adapter = Ignorer(task)
    header = episode_header(
        episode_id="e", block_id="unit", config_hash="c" * 64, suite_hash="c" * 64,
        code_hash="c" * 64, agent=adapter.info, task_id=task.task_id, trial=1, config_seed=7,
    )  # fmt: skip
    path = tmp_path / "t.jsonl"
    limits = Limits(max_llm_calls=5, max_tool_calls=5, max_wall_time_s=10.0)
    with pytest.raises(GatewayAborted):
        asyncio.run(
            run_episode(adapter, task, header, limits, path, EpisodeSetup(sandbox=DownSandbox()))
        )
    assert read_trajectory(path).status == "incomplete"
