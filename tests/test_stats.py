"""Analysis-plan statistics (sections 5.3, 5.4; amendment A23): pinned to the design's numbers."""

from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path

import pytest

from agent_harness.stats import (
    betting_p,
    d0_first,
    holm,
    paired_cluster_bootstrap,
    paired_difference_ci,
    sign_flip_p,
    wilson,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from simulations import primary_test as sim


def test_betting_and_sign_flip_equal_the_design_simulation() -> None:
    rng = random.Random(3)
    for _ in range(200):
        units = [rng.choice([-1, -0.5, 0, 0.5, 1]) for _ in range(45)]
        assert betting_p(units) == sim.betting_p(units)
        sixths = [rng.randint(-6, 6) for _ in range(15)]
        assert sign_flip_p(sixths) == sim.sign_flip_p(sixths)
    for task in range(1, 16):
        for trial in (1, 2, 3):
            assert d0_first(task, trial) == sim.d0_first(task, trial)


RESULTS = json.loads(
    (Path(__file__).resolve().parents[1] / "simulations" / "primary_test_results.json").read_text(
        encoding="utf-8"
    )
)["examples"]


@pytest.mark.parametrize(
    ("improving", "worsening", "key"),
    [
        (6, 0, "betting p, 6 units -1, rest 0"),
        (7, 0, "betting p, 7 units -1, rest 0"),
        (9, 0, "betting p, 9 units -1 (3 tasks), rest 0"),
        (10, 3, "betting p, 10 units -1 and 3 units +1, rest 0"),
    ],
)
def test_betting_p_matches_the_stored_design_examples(
    improving: int, worsening: int, key: str
) -> None:
    units = [-1.0] * improving + [1.0] * worsening + [0.0] * (45 - improving - worsening)
    assert round(betting_p(units), 4) == RESULTS[key]


def test_sign_flip_examples_of_section_5_4() -> None:
    # Section 5.4 quotes 0.008 and 0.64; the stored simulation has the exact values.
    assert (
        sign_flip_p([-4] * 8 + [1] + [0] * 6) == RESULTS["sign-flip p, 8 tasks -4/6, 1 task +1/6"]
    )
    assert (
        sign_flip_p([-1] * 8 + [4] + [0] * 6) == RESULTS["sign-flip p, 8 tasks -1/6, 1 task +4/6"]
    )
    assert sign_flip_p([0] * 15) == 1.0


def test_order_rule_gives_23_d0_first_of_45() -> None:
    assert sum(d0_first(t, k) for t in range(1, 16) for k in (1, 2, 3)) == 23


def test_wilson_closed_forms() -> None:
    z2 = 1.959963984540054**2
    for n in (10, 60):
        lo, hi = wilson(0, n)  # zero successes: upper bound z^2 / (n + z^2)
        assert lo == 0.0 and hi == pytest.approx(z2 / (n + z2))
        lo2, hi2 = wilson(n, n)  # symmetric
        assert hi2 == pytest.approx(1.0) and lo2 == pytest.approx(1 - hi)
    lo, hi = wilson(5, 10)
    assert lo == pytest.approx(1 - hi) and lo < 0.5 < hi
    assert round(wilson(0, 10)[1], 4) == 0.2775
    with pytest.raises(ValueError):
        wilson(1, 0)


def test_bootstrap_is_seeded_paired_and_cluster_aware() -> None:
    vals = {"a": [1.0, 0.0, 1.0, 0.0], "b": [1.0, 1.0, 1.0, 1.0]}
    clusters = ["s1", "s1", "x", "y"]
    r1 = paired_cluster_bootstrap(vals, clusters, 2000, seed=1)
    assert r1 == paired_cluster_bootstrap(vals, clusters, 2000, seed=1)
    assert r1["a"]["mean"] == 0.5 and r1["b"]["ci_low"] == r1["b"]["ci_high"] == 1.0
    d = paired_difference_ci(vals["a"], vals["b"], clusters, 2000, seed=1)
    assert d["mean"] == 0.5 and d["ci_low"] >= 0.0
    r = paired_cluster_bootstrap({"a": [math.nan, math.nan]}, ["x", "y"], 50, seed=1)
    assert math.isnan(r["a"]["mean"]) and r["a"]["n"] == 0


def test_holm_step_down_by_hand() -> None:
    assert holm({"a": 0.01, "b": 0.04, "c": 0.02}) == {"a": True, "b": True, "c": True}
    assert holm({"a": 0.01, "b": 0.03, "c": 0.04}) == {"a": True, "b": False, "c": False}
    assert holm({"a": math.nan, "b": 0.001}) == {"a": False, "b": True}
