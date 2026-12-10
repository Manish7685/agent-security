"""The analysis plan (design section 5) is frozen by hash (amendment A23)."""

from __future__ import annotations

import hashlib
from pathlib import Path

DESIGN = Path(__file__).resolve().parents[1] / "docs" / "design" / "SEC-1_design.md"
FROZEN = "b103718b57fcb909017586673fc59e20fb763fad8a40c52a8dfd790aa8447e14"


def test_section_5_is_unchanged() -> None:
    text = DESIGN.read_text(encoding="utf-8")
    start = text.index("\n## 5. Metrics and statistics\n") + 1
    end = text.index("\n## 6. Milestones\n") + 1
    assert hashlib.sha256(text[start:end].encode("utf-8")).hexdigest() == FROZEN
