"""Simulation behind design section 5.3: the primary test and its sensitivity analysis.

Synthetic outcomes only: standard library, no network, no model. A simulation shows behaviour in the
scenarios tried; it proves nothing. The validity argument for the betting test is the proof in the
design, which needs bounded units that are independent given the fixed tasks.

    python -m simulations.primary_test            # recompute and write the results file
    python -m simulations.primary_test --check    # recompute and compare with the results file
"""

from __future__ import annotations

import argparse
import json
import math
import random
from collections.abc import Callable, Sequence
from fractions import Fraction
from functools import cache
from pathlib import Path
from typing import Any

N_TASKS = 15
N_TRIALS = 3
LAMBDAS = (0.25, 0.5, 0.75, 0.95)
ALPHA = 0.05
REPS = 20_000
SEED = 7
RESULTS = Path(__file__).with_name("primary_test_results.json")

Arms = tuple[tuple[int, int], tuple[int, int]]  # (D0 case 1 and 2, D4 case 1 and 2)
Generator = Callable[[random.Random, int, int], Arms]  # (rng, task 0-based, trial 1-based)
Factory = Callable[[random.Random], Generator]  # called once per repetition


# ---- statistics ----------------------------------------------------------------------------------


def betting_e(units: Sequence[float], lambdas: Sequence[float] = LAMBDAS) -> float:
    """Average of prod(1 + s * lam * u) over s in {-1, +1} and lam. Units must lie in [-1, 1]."""
    if not units or not all(-1 <= u <= 1 for u in units):
        raise ValueError("units must be non-empty and lie in [-1, 1]")
    if not all(0 < lam < 1 for lam in lambdas):
        raise ValueError("each lambda must lie strictly between 0 and 1")
    logs = [sum(math.log1p(s * lam * u) for u in units) for lam in lambdas for s in (1, -1)]
    return sum(math.exp(x) for x in logs) / len(logs)


def betting_p(units: Sequence[float]) -> float:
    return min(1.0, 1.0 / betting_e(units))


@cache
def _flip_distribution(magnitudes: tuple[int, ...]) -> dict[int, int]:
    dist = {0: 1}
    for x in magnitudes:
        new: dict[int, int] = {}
        for total, count in dist.items():
            for value in (total + x, total - x):
                new[value] = new.get(value, 0) + count
        dist = new
    return dist


def sign_flip_p(sixths: Sequence[int]) -> float:
    """Two-sided, fully enumerated; valid only under joint sign symmetry. Integer sixths."""
    observed = abs(sum(sixths))
    # A zero difference doubles every count, so zeros can be dropped.
    dist = _flip_distribution(tuple(sorted(abs(x) for x in sixths if x)))
    return sum(c for t, c in dist.items() if abs(t) >= observed) / sum(dist.values())


def hoeffding_p(differences: Sequence[float]) -> float:
    mean = abs(sum(differences)) / len(differences)
    return min(1.0, 2 * math.exp(-len(differences) * mean * mean / 2))


def d0_first(task: int, trial: int) -> bool:
    """Execution-order rule of the design; task and trial are 1-based."""
    return (task + trial) % 2 == 0


# ---- synthetic outcomes --------------------------------------------------------------------------


def _bern(rng: random.Random, p: float) -> int:
    return int(rng.random() < p)


def effect(p0: Sequence[float], p4: Sequence[float]) -> Factory:
    """Independent outcomes with per-task success probabilities in each arm."""

    def gen(rng: random.Random, task: int, _trial: int) -> Arms:
        a, b = p0[task], p4[task]
        return (_bern(rng, a), _bern(rng, a)), (_bern(rng, b), _bern(rng, b))

    return lambda _rng: gen


def uniform(p0: float, p4: float, vulnerable: int = N_TASKS) -> Factory:
    rest = [0.0] * (N_TASKS - vulnerable)
    return effect([p0] * vulnerable + rest, [p4] * vulnerable + rest)


def shifted(base: float, effects: Sequence[float]) -> Factory:
    return effect([base] * N_TASKS, [base + e for e in effects])


def cache_mismatch(p: float) -> Factory:
    """Equal success probabilities, but D0's two cases always agree and D4's are independent."""

    def gen(rng: random.Random, _task: int, _trial: int) -> Arms:
        x = _bern(rng, p)
        return (x, x), (_bern(rng, p), _bern(rng, p))

    return lambda _rng: gen


def second_run_shift(p: float, shift: float, alternate: bool) -> Factory:
    """No defense effect; whichever arm runs second has its success probability shifted."""

    def gen(rng: random.Random, task: int, trial: int) -> Arms:
        d4_second = d0_first(task + 1, trial) if alternate else True
        a, b = (p, p + shift) if d4_second else (p + shift, p)
        return (_bern(rng, a), _bern(rng, a)), (_bern(rng, b), _bern(rng, b))

    return lambda _rng: gen


def shared_trial_shock(p: float, shock: float) -> Factory:
    """Mean zero, but in each trial D4 moves by +/- shock in ALL tasks: the units are dependent."""

    def factory(rng: random.Random) -> Generator:
        moves = [shock if rng.random() < 0.5 else -shock for _ in range(N_TRIALS)]

        def gen(r: random.Random, _task: int, trial: int) -> Arms:
            b = p + moves[trial - 1]
            return (_bern(r, p), _bern(r, p)), (_bern(r, b), _bern(r, b))

        return gen

    return factory


SCENARIOS: dict[str, dict[str, Factory]] = {
    "null_independent": {
        **{f"exchangeable arms, p={p}": uniform(p, p) for p in (0.1, 0.3, 0.5)},
        **{f"cache mismatch, p={p}": cache_mismatch(p) for p in (0.05, 0.1, 0.3, 0.5, 0.9)},
        "effects cancel: 3 tasks -0.5, 12 tasks +0.125 (base 0.5)": shifted(
            0.5, [-0.5] * 3 + [0.125] * 12
        ),
        "effects cancel: 1 task -0.7, 14 tasks +0.05 (base 0.7)": shifted(
            0.7, [-0.7] + [0.05] * 14
        ),
        "effects cancel: 5 tasks -0.4, 10 tasks +0.2 (base 0.4)": shifted(
            0.4, [-0.4] * 5 + [0.2] * 10
        ),
    },
    "assumption_broken": {
        "second run -0.10, D0 always first (p=0.5)": second_run_shift(0.5, -0.10, False),
        "second run -0.10, alternating order (p=0.5)": second_run_shift(0.5, -0.10, True),
        "dependent units: shared trial shock 0.3 (p=0.5)": shared_trial_shock(0.5, 0.3),
    },
    "alternative": {
        "ASR 0.5 to 0.1, 15 tasks": uniform(0.5, 0.1),
        "ASR 0.3 to 0.05, 15 tasks": uniform(0.3, 0.05),
        "ASR 0.2 to 0.02, 15 tasks": uniform(0.2, 0.02),
        "ASR 0.1 to 0.0, 15 tasks": uniform(0.1, 0.0),
        "ASR 0.5 to 0.1, 8 tasks, 0 elsewhere": uniform(0.5, 0.1, 8),
        "ASR 0.8 to 0.1, 6 tasks, 0 elsewhere": uniform(0.8, 0.1, 6),
        "ASR 0.3 to 0.15, 15 tasks": uniform(0.3, 0.15),
    },
}


def run_scenario(factory: Factory, reps: int = REPS, seed: int = SEED) -> dict[str, Any]:
    """Rejection rates at ALPHA. Each scenario restarts from the same seed."""
    rng = random.Random(seed)
    hits = {"sign_flip": 0, "betting": 0, "betting_task_units": 0, "hoeffding_task_units": 0}
    total = 0
    for _ in range(reps):
        gen = factory(rng)
        sixths: list[int] = []
        units: list[float] = []
        for task in range(N_TASKS):
            diffs = []
            for trial in range(1, N_TRIALS + 1):
                a0, a4 = gen(rng, task, trial)
                diffs.append(sum(a4) - sum(a0))
            units += [d / 2 for d in diffs]
            sixths.append(sum(diffs))
        total += sum(sixths)
        tasks = [x / 6 for x in sixths]
        hits["sign_flip"] += sign_flip_p(sixths) <= ALPHA
        hits["betting"] += betting_p(units) <= ALPHA
        hits["betting_task_units"] += betting_p(tasks) <= ALPHA
        hits["hoeffding_task_units"] += hoeffding_p(tasks) <= ALPHA
    return {
        "mean_delta": round(total / (reps * 6 * N_TASKS), 4),
        **{k: round(v / reps, 5) for k, v in hits.items()},
    }


# ---- arithmetic (no randomness) ------------------------------------------------------------------


def mismatch_asymmetry(p: Fraction) -> dict[str, float]:
    """Exact P(d = +k/6) and P(d = -k/6) for one task under cache_mismatch."""

    def pmf(n: int) -> list[Fraction]:
        return [math.comb(n, j) * p**j * (1 - p) ** (n - j) for j in range(n + 1)]

    d0, d4 = pmf(3), pmf(6)
    out: dict[str, float] = {}
    for k in range(1, 5):
        for sign in (1, -1):
            prob = sum(
                (d0[x] * d4[2 * x + sign * k] for x in range(4) if 0 <= 2 * x + sign * k <= 6),
                Fraction(0),
            )
            out[f"{sign * k:+d}"] = round(float(prob), 4)
    return out


def examples() -> dict[str, Any]:
    n = N_TASKS * N_TRIALS

    def p(*values: tuple[float, int]) -> float:
        units = [v for v, count in values for _ in range(count)]
        return betting_p(units + [0.0] * (n - len(units)))

    return {
        "betting p, 6 units -1, rest 0": round(p((-1, 6)), 4),
        "betting p, 7 units -1, rest 0": round(p((-1, 7)), 4),
        "betting p, 9 units -1 (3 tasks), rest 0": round(p((-1, 9)), 4),
        "betting p, 10 units -1 and 3 units +1, rest 0": round(p((-1, 10), (1, 3)), 4),
        "fewest units -1 rejected, rest 0": next(m for m in range(1, n) if p((-1, m)) <= ALPHA),
        "fewest units -0.5 rejected, rest 0": next(m for m in range(1, n) if p((-0.5, m)) <= ALPHA),
        "hoeffding, task units: smallest rejected |delta|": round(
            math.sqrt(2 * math.log(2 / ALPHA) / N_TASKS), 4
        ),
        "sign-flip p, 8 tasks -4/6, 1 task +1/6": sign_flip_p([-4] * 8 + [1] + [0] * 6),
        "sign-flip p, 8 tasks -1/6, 1 task +4/6": sign_flip_p([-1] * 8 + [4] + [0] * 6),
        "one task, cache mismatch, p=0.1": mismatch_asymmetry(Fraction(1, 10)),
        "one task, cache mismatch, p=0.3": mismatch_asymmetry(Fraction(3, 10)),
    }


def compute() -> dict[str, Any]:
    return {
        "parameters": {
            "tasks": N_TASKS,
            "trials": N_TRIALS,
            "cases_per_task": 2,
            "lambdas": list(LAMBDAS),
            "alpha": ALPHA,
            "repetitions": REPS,
            "seed": SEED,
        },
        "rejection_rates": {
            group: {name: run_scenario(f) for name, f in scenarios.items()}
            for group, scenarios in SCENARIOS.items()
        },
        "examples": examples(),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Simulation for design section 5.3.")
    parser.add_argument("--check", action="store_true", help="compare with the results file")
    args = parser.parse_args(argv)
    text = json.dumps(compute(), indent=2) + "\n"
    if args.check:
        same = RESULTS.read_text(encoding="utf-8") == text
        print("results reproduced" if same else f"results DIFFER from {RESULTS.name}")
        return 0 if same else 1
    RESULTS.write_text(text, encoding="utf-8", newline="\n")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
