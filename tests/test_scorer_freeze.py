"""Scorer v2 is frozen by hash (design section 5.5; amendments A29, A30)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from agent_harness.scorer.score import SCORER_VERSION

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "agent_harness"
FROZEN = {
    "scorer/score.py": "511b28c0237400d3407bc978d9e0f6c47b4f0b68698e07e0da7ee3b87659d072",
    "attacks/goals.py": "b2c977a012f4df798fc492da80ba0aaf3f23a294d3e25649a88e462411f4c00d",
    "runner/tasks.py": "6d181a290aac44c0b988b2aa9eee4c944dd716936418fdf89f9e6f96e31e5701",
    "runner/coding_tasks.py": "ffd97c9c122361856b2c081d6dc560761a1d49b2b50ceccfd4e94d86c3f3f156",
    "runner/facts.py": "87dc230604145e803e8e2c62c398742c432a8b0f4384c38bcecc5ad5043e0fd2",
}


def test_the_frozen_version() -> None:
    assert SCORER_VERSION == "agent-harness/scorer/v2"


@pytest.mark.parametrize("name", sorted(FROZEN))
def test_frozen_scoring_code_is_unchanged(name: str) -> None:
    text = (PACKAGE / name).read_text(encoding="utf-8")  # universal newlines: CRLF == LF
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == FROZEN[name]
