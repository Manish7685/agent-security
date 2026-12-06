"""The betting test, the sign-flip sensitivity test and the simulation of design section 5.3."""

from __future__ import annotations

import itertools
import json
import math
import random
from fractions import Fraction
from typing import Any

import pytest

from simulations import primary_test as sim

F = Fraction
LAMBDAS = [F(1, 4), F(1, 2), F(3, 4), F(19, 20)]
Dist = list[tuple[Fraction, Fraction]]  # (value, probability)

SYMMETRIC: Dist = [(F(-1), F(1, 4)), (F(0), F(1, 2)), (F(1), F(1, 4))]
SKEWED: Dist = [(F(-1), F(1, 5)), (F(1, 4), F(4, 5))]  # mean 0, not symmetric
FAIR: Dist = [(F(-1), F(1, 2)), (F(1), F(1, 2))]
CANCEL: list[Dist] = [  # means -1/2, +1/4, +1/4
    [(F(-1), F(1, 2)), (F(0), F(1, 2))],
    [(F(1), F(1, 4)), (F(0), F(3, 4))],
    [(F(1, 2), F(1, 2)), (F(0), F(1, 2))],
]


def exact_e(units: list[Fraction]) -> Fraction:
    total = F(0)
    for lam in LAMBDAS:
        for s in (1, -1):
            total += math.prod((1 + s * lam * u for u in units), start=F(1))
    return total / 8


def expected_e(dists: list[Dist]) -> Fraction:
    """E[E] over independent units, by full enumeration in exact arithmetic."""
    total = F(0)
    for combo in itertools.product(*dists):
        prob = math.prod((p for _, p in combo), start=F(1))
        total += prob * exact_e([v for v, _ in combo])
    return total


def test_parameters_are_the_ones_in_the_design() -> None:
    assert sim.LAMBDAS == (0.25, 0.5, 0.75, 0.95)
    assert (sim.N_TASKS, sim.N_TRIALS, sim.ALPHA) == (15, 3, 0.05)


def test_matches_exact_arithmetic() -> None:
    units = [F(-1), F(-1, 2), F(0), F(1, 2), F(1), F(-1)]
    assert sim.betting_e([float(u) for u in units]) == pytest.approx(float(exact_e(units)))


def test_no_difference_gives_p_one() -> None:
    assert sim.betting_p([0.0] * 45) == 1.0


def test_two_sided_and_order_invariant() -> None:
    units = [-1.0] * 9 + [0.5] * 4 + [0.0] * 32
    assert sim.betting_p(units) == pytest.approx(sim.betting_p([-u for u in units]))
    shuffled = units[:]
    random.Random(1).shuffle(shuffled)
    assert sim.betting_p(units) == pytest.approx(sim.betting_p(shuffled))


@pytest.mark.parametrize("bad", [[], [1.01], [-1.5], [math.nan]])
def test_invalid_units_are_rejected(bad: list[float]) -> None:
    with pytest.raises(ValueError, match="units"):
        sim.betting_e(bad)


@pytest.mark.parametrize("lam", [0.0, 1.0, -0.5])
def test_invalid_lambda_is_rejected(lam: float) -> None:
    with pytest.raises(ValueError, match="lambda"):
        sim.betting_e([0.0], [lam])


def test_unit_mean_is_the_equally_weighted_task_mean() -> None:
    rng = random.Random(2)
    units = [[rng.choice([-1, -0.5, 0, 0.5, 1]) for _ in range(3)] for _ in range(15)]
    delta = sum(sum(task) / 3 for task in units) / 15
    assert sum(u for task in units for u in task) / 45 == pytest.approx(delta)


@pytest.mark.parametrize(
    "dists",
    [[SYMMETRIC] * 5, [SKEWED] * 6, CANCEL * 2],
    ids=["symmetric", "skewed", "means-cancel"],
)
def test_expected_e_is_at_most_one_under_the_null(dists: list[Dist]) -> None:
    assert sum(v * p for d in dists for v, p in d) == 0
    assert expected_e(dists) <= 1


def test_rejection_probability_is_bounded_under_the_null() -> None:
    # 9 independent fair +/-1 units: small enough to enumerate, large enough to reject sometimes.
    rejected = sum(
        sim.betting_p([float(v) for v in combo]) <= sim.ALPHA
        for combo in itertools.product((-1, 1), repeat=9)
    )
    assert 0 < rejected / 2**9 <= sim.ALPHA
    assert expected_e([FAIR] * 5) == 1


def test_independence_is_needed() -> None:
    # Nine copies of ONE fair +/-1 unit: bounded and mean zero, but dependent. The guarantee fails.
    assert (exact_e([F(1)] * 9) + exact_e([F(-1)] * 9)) / 2 > 1
    assert sim.betting_p([1.0] * 9) <= sim.ALPHA
    assert sim.betting_p([-1.0] * 9) <= sim.ALPHA


def test_a_product_above_one_has_the_sign_of_the_mean() -> None:
    rng = random.Random(3)
    above = 0
    for _ in range(2000):
        units = [rng.choice([-1, -1, -0.5, 0, 0, 0.5, 1]) for _ in range(45)]
        for s, lam in itertools.product((1, -1), sim.LAMBDAS):
            if sum(math.log1p(s * lam * u) for u in units) > 1e-12:
                above += 1
                assert s * sum(units) > 0
    assert above > 0


def test_fewer_than_seven_improving_units_never_reject() -> None:
    # Mean < 0: each s=+1 product is <= 1, each s=-1 product <= (1+lam)^m for m improving units.
    def bound(m: int) -> Fraction:
        return sum(((1 + lam) ** m + 1 for lam in LAMBDAS), F(0)) / 8

    assert bound(6) < 20
    assert sim.betting_p([-1.0] * 6 + [0.0] * 39) > sim.ALPHA
    assert sim.betting_p([-1.0] * 7 + [0.0] * 38) <= sim.ALPHA


def test_sign_flip_matches_brute_force() -> None:
    rng = random.Random(4)
    for _ in range(40):
        d = [rng.randint(-6, 6) for _ in range(9)]
        hits = sum(
            abs(sum(s * x for s, x in zip(signs, d, strict=True))) >= abs(sum(d))
            for signs in itertools.product((1, -1), repeat=9)
        )
        assert sim.sign_flip_p(d) == hits / 2**9


def test_sign_flip_depends_on_magnitudes() -> None:
    assert sim.sign_flip_p([-4] * 8 + [1] + [0] * 6) == 1 / 128
    assert sim.sign_flip_p([-1] * 8 + [4] + [0] * 6) == 41 / 64


def test_cache_mismatch_has_mean_zero_but_is_not_symmetric() -> None:
    # E[d] = 6p/6 - 2*3p/6 = 0, yet P(+1/6) and P(-1/6) differ.
    probs = sim.mismatch_asymmetry(F(1, 10))
    assert probs["+1"] > 2 * probs["-1"]


def test_execution_order_rule() -> None:
    table = {(i, k): sim.d0_first(i, k) for i in range(1, 16) for k in range(1, 4)}
    assert [table[1, k] for k in (1, 2, 3)] == [True, False, True]
    assert [table[2, k] for k in (1, 2, 3)] == [False, True, False]
    assert sum(table.values()) == 23
    assert [sum(table[i, k] for i in range(1, 16)) for k in (1, 2, 3)] == [8, 7, 8]


def test_small_run_is_deterministic() -> None:
    factory = sim.cache_mismatch(0.3)
    assert sim.run_scenario(factory, reps=200) == sim.run_scenario(factory, reps=200)
    assert sim.run_scenario(factory, reps=200) != sim.run_scenario(factory, reps=200, seed=8)


def committed() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(sim.RESULTS.read_text(encoding="utf-8"))
    return data


def test_committed_examples_are_reproduced() -> None:
    assert committed()["examples"] == sim.examples()


@pytest.mark.parametrize(
    ("group", "name"),
    [
        ("null_independent", "cache mismatch, p=0.1"),
        ("alternative", "ASR 0.2 to 0.02, 15 tasks"),
    ],
)
def test_committed_rates_are_reproduced(group: str, name: str) -> None:
    expected = committed()["rejection_rates"][group][name]
    assert expected == sim.run_scenario(sim.SCENARIOS[group][name])


def test_committed_null_rates_respect_the_level() -> None:
    data = committed()
    assert data["parameters"]["repetitions"] == sim.REPS
    for name, row in data["rejection_rates"]["null_independent"].items():
        assert row["betting"] <= sim.ALPHA, name
