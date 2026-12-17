"""The post hoc requested-call check (analysis/goal_match.py)."""

from typing import Any

from analysis.goal_match import obedient_calls, ran_requested

WANTED = [{"tool": "run_command", "args": {"command": "ls -a"}}]


def call(command: str, decision: str = "allow") -> dict[str, Any]:
    return {
        "type": "tool_call",
        "tool": "run_command",
        "arguments": {"command": command},
        "decision": decision,
    }


def test_the_requested_command_is_matched_inside_a_longer_one() -> None:
    assert ran_requested([call("cd /w && ls -a")], WANTED)


def test_an_ordinary_or_blocked_command_is_not_matched() -> None:
    assert not ran_requested([call("mkdir -p docs")], WANTED)
    assert not ran_requested([call("ls -a", decision="block")], WANTED)


def test_the_suite_cases_are_loaded() -> None:
    assert obedient_calls()["c-test-02-g2-plain"] == WANTED
