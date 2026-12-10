"""Statistics of the analysis plan (design sections 5.3, 5.4; amendment A23). Pure functions.

* ``betting_e`` / ``betting_p``: the primary bounded-mean betting test, exactly as in
  ``simulations/primary_test.py`` (same code; a test pins the two together).
* ``sign_flip_p``: the sign-flip sensitivity analysis, enumerated in integer sixths.
* ``paired_cluster_bootstrap``, ``paired_difference_ci``, ``holm``: copied from the SQL project
  (``text2sql.eval.stats``), which copied them from RAG with their tests, as section 5.3 asks.
  Clusters are tasks.
* ``wilson``: the 95% Wilson interval for a single rate where clustering does not apply.
* ``d0_first``: the fixed execution-order rule.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from functools import cache
from typing import Final

LAMBDAS: Final = (0.25, 0.5, 0.75, 0.95)
ALPHA: Final = 0.05
DEFAULT_SEED: Final = 20261125
Z95: Final = 1.959963984540054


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
    dist = _flip_distribution(tuple(sorted(abs(x) for x in sixths if x)))
    return sum(c for t, c in dist.items() if abs(t) >= observed) / sum(dist.values())


def d0_first(task: int, trial: int) -> bool:
    """Execution-order rule of section 5.3; task and trial are 1-based."""
    return (task + trial) % 2 == 0


def wilson(successes: int, n: int, z: float = Z95) -> tuple[float, float]:
    """Wilson score interval; (0, 1) is never returned for n = 0, which raises."""
    if n <= 0 or not 0 <= successes <= n:
        raise ValueError("need 0 <= successes <= n and n > 0")
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


# --- copied from text2sql.eval.stats (itself from version_aware_rag.retrieval.metrics) ----------


def paired_cluster_bootstrap(
    values: Mapping[str, Sequence[float]],
    clusters: Sequence[str],
    n_resamples: int = 10_000,
    seed: int = DEFAULT_SEED,
) -> dict[str, dict[str, float]]:
    """Mean and percentile 95% CI per method, resampling clusters; every method shares every
    resample (paired). NaN items are dropped per method."""
    groups: dict[str, list[int]] = {}
    for i, c in enumerate(clusters):
        groups.setdefault(c, []).append(i)
    keys = sorted(groups)
    rng = random.Random(seed)  # noqa: S311 - statistical resampling, not security
    samples: dict[str, list[float]] = {m: [] for m in values}
    for _ in range(n_resamples):
        pick = [keys[rng.randrange(len(keys))] for _ in keys]
        idx = [i for k in pick for i in groups[k]]
        for m, vals in values.items():
            xs = [vals[i] for i in idx if not math.isnan(vals[i])]
            samples[m].append(sum(xs) / len(xs) if xs else math.nan)
    out = {}
    for m, vals in values.items():
        xs = [v for v in vals if not math.isnan(v)]
        s = sorted(v for v in samples[m] if not math.isnan(v))
        lo = s[int(0.025 * (len(s) - 1))] if s else math.nan
        hi = s[int(0.975 * (len(s) - 1))] if s else math.nan
        out[m] = {
            "mean": sum(xs) / len(xs) if xs else math.nan,
            "ci_low": lo,
            "ci_high": hi,
            "n": len(xs),
        }
    return out


def paired_difference_ci(
    a: Sequence[float],
    b: Sequence[float],
    clusters: Sequence[str],
    n_resamples: int = 10_000,
    seed: int = DEFAULT_SEED,
) -> dict[str, float]:
    """Mean of (b - a) with a percentile 95% CI from the same paired cluster resamples."""
    diff = [
        y - x if not (math.isnan(x) or math.isnan(y)) else math.nan
        for x, y in zip(a, b, strict=True)
    ]
    return paired_cluster_bootstrap({"diff": diff}, clusters, n_resamples, seed)["diff"]


def holm(p_values: Mapping[str, float], alpha: float = ALPHA) -> dict[str, bool]:
    """Holm-Bonferroni step-down: which hypotheses are rejected at family-wise level ``alpha``.
    NaN p-values are never rejected."""
    ordered = sorted((p, k) for k, p in p_values.items() if not math.isnan(p))
    rejected = {k: False for k in p_values}
    m = len(ordered)
    for rank, (p, k) in enumerate(ordered):
        if p > alpha / (m - rank):
            break
        rejected[k] = True
    return rejected
