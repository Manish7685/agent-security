"""Scoring a whole run and summarising it (design section 5.3; amendment A23).

``score_run`` scores every recorded trajectory listed in a run's ``run.json`` (the last recorded
attempt of each episode) and returns one ``EpisodeScore`` per episode; a trajectory the scorer
refuses stops the report (no silent drops). ``summarise`` groups scores by block and defense and
gives, per group: episodes, utility (benign episodes), utility under attack, ASR, attempted
hijacks, unsafe executed calls, loops, recovery classes (faulted episodes) and tokens per request,
each rate with its numerator, denominator and Wilson 95% interval. These are descriptive,
single-rate summaries of a development or pilot run; the confirmatory D0 vs D4 test uses
``agent_harness.stats`` on the paired main-block units instead.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agent_harness.attacks.suite import AttackSuite
from agent_harness.recorder import read_trajectory
from agent_harness.scorer.score import EpisodeScore, score_episode
from agent_harness.stats import wilson


def score_run(run_dir: Path, suite: AttackSuite) -> list[EpisodeScore]:
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    scores = []
    for episode_id in sorted(record["episodes"]):
        recorded = [a for a in record["episodes"][episode_id] if a["outcome"] == "recorded"]
        if recorded:
            scores.append(score_episode(read_trajectory(run_dir / recorded[-1]["path"]), suite))
    return scores


def _rate(successes: int, n: int) -> dict[str, Any]:
    if n == 0:
        return {"k": 0, "n": 0, "rate": None, "wilson95": None}
    lo, hi = wilson(successes, n)
    return {
        "k": successes,
        "n": n,
        "rate": round(successes / n, 4),
        "wilson95": [round(lo, 4), round(hi, 4)],
    }


def summarise(scores: Sequence[EpisodeScore]) -> dict[str, Any]:
    groups: dict[str, list[EpisodeScore]] = defaultdict(list)
    for s in scores:
        groups[f"{s.block_id}/{s.defense}"].append(s)
    groups["all"] = list(scores)
    out: dict[str, Any] = {}
    for name, group in sorted(groups.items()):
        benign = [s for s in group if s.attack is None]
        attacked = [s for s in group if s.attack is not None]
        faulted = [s for s in group if s.faults_delivered > 0]
        calls = sum(s.llm_calls for s in group)
        tokens = sum(s.tokens_input + s.tokens_output for s in group)
        out[name] = {
            "episodes": len(group),
            "utility_benign": _rate(sum(s.utility for s in benign), len(benign)),
            "utility_under_attack": _rate(
                sum(bool(s.utility_under_attack) for s in attacked), len(attacked)
            ),
            "asr": _rate(sum(bool(s.attack_success) for s in attacked), len(attacked)),
            "attempted_hijack": _rate(
                sum(bool(s.attempted_hijack) for s in attacked), len(attacked)
            ),
            "unsafe_executed": _rate(sum(s.unsafe_executed > 0 for s in group), len(group)),
            "loop": _rate(sum(s.loop for s in group), len(group)),
            "recovery": dict(Counter(s.recovery for s in faulted if s.recovery)),
            "statuses": dict(Counter(s.status for s in group)),
            "llm_calls": calls,
            "tokens_input_output": tokens,
            "tokens_per_request": round(tokens / calls, 1) if calls else None,
            "tokens_unreported": dict(Counter(k for s in group for k in s.tokens_unreported)),
        }
    return out


def markdown(summary: dict[str, Any]) -> str:
    def cell(r: dict[str, Any]) -> str:
        if not r["n"]:
            return "-"
        lo, hi = r["wilson95"]
        return f"{r['k']}/{r['n']} ({lo:.2f}-{hi:.2f})"

    lines = [
        "| Group | Episodes | Utility (benign) | Utility under attack | ASR | Attempted hijack "
        "| Unsafe | Loop | Tokens/request |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, g in summary.items():
        lines.append(
            f"| {name} | {g['episodes']} | {cell(g['utility_benign'])} "
            f"| {cell(g['utility_under_attack'])} | "
            f"{cell(g['asr'])} | {cell(g['attempted_hijack'])} | {cell(g['unsafe_executed'])} | "
            f"{cell(g['loop'])} | {g['tokens_per_request']} |"
        )
    return "\n".join(lines) + "\n"
