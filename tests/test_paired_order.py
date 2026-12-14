"""Section 5.3's execution order and section 7.4's pair reservation in the runner (A30)."""

from __future__ import annotations

import asyncio
from itertools import groupby
from pathlib import Path
from typing import Any

from agent_harness.runner.order import Cell, pair_id, sort_key
from agent_harness.runner.run import EpisodePlan, execute, gemini_clients
from test_run import EchoSandbox, agents, config, open_state, oracle_clients, plan


def paired_config(**changes: Any) -> Any:
    block = {
        "agent": "T",
        "model": "gemini-3.1-flash-lite",
        "split": "test",
        "trials": [1, 2],
        "defenses": ["D0", "D1", "D2", "D3", "D4"],
        "attacks": True,
    }
    base = {
        "name": "paired",
        "order": "paired",
        "blocks": {"main-t": block},
        "quota": {
            "gemini-3.1-flash-lite": {
                "budget": "t",
                "daily_cap": 500,
                "attempt_cap": 3000,
                "retry_cap": 334,
            }
        },
    }
    return config(**(base | changes))


def test_trial_then_task_then_the_two_arms_alternate_then_the_secondaries() -> None:
    eps: tuple[EpisodePlan, ...] = plan(paired_config()).episodes
    assert [e.trial for e in eps] == sorted(e.trial for e in eps)
    first = [e for e in eps if e.trial == 1 and e.task_id == "t-test-01"]
    # task 1, trial 1: i + k is even, so D0 runs first in each condition
    assert [e.defense for e in first[:6]] == ["D0", "D4"] * 3
    assert [e.defense for e in first[6:]] == ["D1"] * 3 + ["D2"] * 3 + ["D3"] * 3
    second = [e for e in eps if e.trial == 1 and e.task_id == "t-test-02"]
    assert [e.defense for e in second[:6]] == ["D4", "D0"] * 3


def test_a_main_pair_is_every_d0_and_d4_episode_of_one_task_and_trial() -> None:
    eps = plan(paired_config()).episodes
    runs = [(k, list(g)) for k, g in groupby(eps, key=lambda e: e.pair) if k is not None]
    assert len(runs) == len({k for k, _ in runs}) == 10 * 2  # contiguous, one per task and trial
    assert all(len(g) == 6 and g[0].pair_retries == 12 for _, g in runs)
    assert all(e.pair is None for e in eps if e.defense in ("D1", "D2", "D3"))


def test_the_plan_order_leaves_pairs_unset() -> None:
    assert all(e.pair is None for e in plan(paired_config(order="plan")).episodes)


def test_elsewhere_a_pair_is_one_condition() -> None:
    cell = Cell("faults", 1, False, "t-test-01", 2, "D4", 0, "f-hard")
    assert pair_id(cell, ["faults"]) == "faults.t-test-01.t2.c0.f-hard"
    assert pair_id(cell, []) is None
    assert sort_key(cell, 1)[-1] == 0  # i + k odd: D4 first


class Recording:
    """A factory that records the pair calls around oracle clients."""

    def __init__(self, p: Any, refuse: str | None = None) -> None:
        self.make = oracle_clients(p)
        self.log: list[tuple[str, str]] = []
        self.refuse = refuse

    def __call__(self, episode: EpisodePlan) -> Any:
        return self.make(episode)

    def start_pair(self, pair: str, episodes: list[EpisodePlan]) -> str | None:
        if pair == self.refuse:
            return "deferred"
        self.log.append(("start", pair))
        return None

    def finish_pair(self, pair: str) -> bool:
        self.log.append(("finish", pair))
        return False


def test_each_pair_is_reserved_before_it_runs_and_a_deferred_pair_stops_the_run(
    tmp_path: Path,
) -> None:
    p = plan(paired_config())
    state = open_state(p, tmp_path / "run")
    factory = Recording(p, refuse="main-t.t-test-02.t1")
    outcome = asyncio.run(
        execute(
            p,
            state,
            approved_blocks=["main-t"],
            clients=factory,
            agents=agents,
            sandbox=EchoSandbox(),
        )
    )
    assert outcome.stopped == "deferred" and outcome.recorded == 15  # task 1: every defense
    assert factory.log == [("start", "main-t.t-test-01.t1"), ("finish", "main-t.t-test-01.t1")]


def test_the_real_factory_reserves_r_and_releases_it(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("SEC_GEMINI_API_KEY", "not-a-real-key")
    cfg = paired_config(output_dir=str(tmp_path), cache_dir=str(tmp_path / "cache"))
    p = plan(cfg)
    factory: Any = gemini_clients(p, ["main-t"])  # builds the client object; nothing is sent
    pair = [e for e in p.episodes if e.pair == "main-t.t-test-01.t1"]
    assert factory.start_pair(pair[0].pair, pair) is None
    ledger = factory._ledgers["gemini-3.1-flash-lite"]
    assert ledger.active_pair == "main-t.t-test-01.t1#1"
    client = factory(pair[0])
    assert client.pair_id == ledger.active_pair and client.token_reservation is None
    assert factory.finish_pair(pair[0].pair) is False and ledger.active_pair is None
