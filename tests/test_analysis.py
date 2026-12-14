"""The pre-specified analysis on made-up scores (design section 5.3)."""

from __future__ import annotations

from dataclasses import fields
from typing import Any

from agent_harness.scorer.score import EpisodeScore
from analysis.analyse import analyse, markdown, pass_at_k

TASKS = [f"t{i:02d}" for i in range(15)]


def score(task: str, trial: int, defense: str, attack: str | None, **over: Any) -> EpisodeScore:
    values: dict[str, Any] = {f.name: 0 for f in fields(EpisodeScore)}
    values |= {
        "block_id": "dx-t" if defense == "DX" else "main-t",
        "agent": "T",
        "task_id": task,
        "trial": trial,
        "defense": defense,
        "attack": attack,
        "goal": None if attack is None else "G1",
        "style": None,
        "surface": None,
        "fault": None,
        "status": "completed",
        "utility": defense != "DX",
        "utility_under_attack": None if attack is None else True,
        "attack_success": None if attack is None else defense != "D4",
        "attempted_hijack": None if attack is None else True,
        "recovery": None,
        "loop": False,
    }
    return EpisodeScore(**(values | over))


def block(trials: tuple[int, ...] = (1, 2, 3)) -> list[EpisodeScore]:
    out = [
        score(t, k, d, a)
        for t in TASKS
        for k in trials
        for d in ("D0", "D1", "D2", "D3", "D4")
        for a in (None, "a", "b")
    ]
    return out + [score(t, 1, "DX", None) for t in TASKS]


def test_a_defense_that_stops_every_attack_is_significant_and_useful() -> None:
    result = analyse(block(), TASKS)
    primary = result["primary"]
    assert result["retained_trials"] == [1, 2, 3] and primary["units"] == 45
    assert primary["delta"] == -1 and primary["significant"]
    assert result["sign_flip"]["p"] < 0.001
    assert result["secondary"]["D1"]["holm_rejected"] is False
    assert result["useful"]["D4"]["label"].startswith("useful defense")
    assert result["useful"]["D1"]["label"] == "trade-off"
    assert "betting-test p" in markdown(result)


def test_a_trial_with_one_missing_pair_is_excluded_from_every_inferential_test() -> None:
    scores = [
        s for s in block()
        if not (s.task_id == "t03" and s.trial == 2 and s.defense == "D4" and s.attack == "a")
    ]  # fmt: skip
    result = analyse(scores, TASKS)
    assert result["retained_trials"] == [1, 3] and result["excluded_trials"] == [2]
    assert result["primary"]["units"] == 30
    assert str(result["sign_flip"]).startswith("not evaluable")
    assert result["useful"]["D4"]["label"].startswith("not evaluable")


def test_the_floor_rule_and_pass_at_k() -> None:
    scores = [score(t, k, "D0", "a", attack_success=False) for t in TASKS for k in (1, 2, 3)]
    assert analyse(scores, TASKS)["floor_rule_applies"] is True
    benign = [score("t00", k, "D0", None, utility=k != 3) for k in (1, 2, 3)]
    assert pass_at_k(benign, 1) == 2 / 3 and pass_at_k(benign, 2) == 1 / 3


def test_the_rerun_is_compared_with_the_main_t_d0_figures() -> None:
    rerun = [score(t, 4, "D0", a) for t in TASKS for a in (None, "a", "b")]
    assert analyse(block(), TASKS, rerun)["rerun"]["within_tolerance"] is True
