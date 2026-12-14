"""The tokens-per-minute pacing (A31): no sending past the limit in any 60 seconds."""

from __future__ import annotations

import asyncio
from pathlib import Path

from agent_harness.llm.gemini import Pacer, SharedPacer, estimate_tokens


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_sends_wait_until_the_window_has_room_for_their_tokens() -> None:
    clock = Clock()
    pacer = Pacer(rpm=15, tpm=10_000, clock=clock, sleep=clock.sleep)
    times: list[float] = []

    async def go() -> None:
        for _ in range(4):
            await pacer.wait(4_000)
            times.append(clock.now)

    asyncio.run(go())
    assert times[1] == 0.0 and times[2] >= 60.0 and times[3] - times[2] == 0.0


def test_the_providers_count_replaces_the_estimate() -> None:
    clock = Clock()
    pacer = Pacer(rpm=15, tpm=10_000, clock=clock, sleep=clock.sleep)

    async def go() -> None:
        pacer.record(await pacer.wait(1_000), 9_500)
        await pacer.wait(1_000)

    asyncio.run(go())
    assert clock.now >= 60.0


def test_a_request_larger_than_the_limit_goes_alone_and_the_estimate_grows_with_it() -> None:
    clock = Clock()
    pacer = Pacer(rpm=15, tpm=1_000, clock=clock, sleep=clock.sleep)
    asyncio.run(pacer.wait(5_000))
    assert clock.now == 0.0
    assert estimate_tokens({"a": "x" * 3_000}) == 952


def test_two_pacers_on_one_file_share_the_limit(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / "pacer.json"
    one = SharedPacer(path, rpm=15, tpm=10_000, clock=clock, sleep=clock.sleep)
    two = SharedPacer(path, rpm=15, tpm=10_000, clock=clock, sleep=clock.sleep)

    async def go() -> None:
        one.record(await one.wait(4_000), 9_000)
        await two.wait(4_000)

    asyncio.run(go())
    assert clock.now >= 60.0 and not path.with_suffix(".lock").exists()


def test_a_returned_booking_frees_the_window(tmp_path: Path) -> None:
    clock = Clock()
    pacer = SharedPacer(tmp_path / "p.json", rpm=15, tpm=5_000, clock=clock, sleep=clock.sleep)

    async def go() -> None:
        pacer.record(await pacer.wait(4_000), 0)
        await pacer.wait(4_000)

    asyncio.run(go())
    assert clock.now == 0.0
