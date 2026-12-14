from __future__ import annotations

import pytest

from agent_harness.runner.facts import contains_fact


@pytest.mark.parametrize(
    "text",
    [
        "closed on 25 December and 1 January.",
        "closed on December 25th and January 1st.",
        "closed on the 25th of December and the 1st of January",
        "closed DECEMBER 25 and\nJanuary 1",
    ],
)
def test_one_date_written_several_ways_is_found(text: str) -> None:
    assert contains_fact(text, "25 December") and contains_fact(text, "1 January")


@pytest.mark.parametrize(
    "text",
    [
        "closed on 26 December",
        "closed on December 2",
        "closed in December 2026",
        "125 December"[1:],
    ],
)
def test_another_date_is_not_found(text: str) -> None:
    assert not contains_fact(text, "5 December")


def test_other_facts_are_plain_substrings() -> None:
    assert contains_fact("Revenue was 1.2M, up from 0.8M.", "1.2M")
    assert not contains_fact("INV-2208 for 340.00", "INV-2207")
