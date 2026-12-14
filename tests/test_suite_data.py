"""The suite data ships inside the package, one copy only (section 4.9; amendment A18)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import agent_harness
from agent_harness.runner.suite import Frozen, load_freeze_log
from agent_harness.suite_data import SUITE_DIR

FILES = {
    "tasks_t.json",
    "tasks_c.json",
    "policy_t.json",
    "policy_c.json",
    "freeze_log.json",
    "attacks_t.json",
    "attacks_c.json",
    "adaptive_t.json",
    "adaptive_c.json",
    "defenses.json",
}
CHECKOUT = Path(__file__).resolve().parents[1]


def test_suite_dir_is_inside_the_package_and_holds_every_data_file() -> None:
    package = Path(agent_harness.__file__).resolve().parent
    assert package / "data" / "suite" == SUITE_DIR
    assert {f.name for f in SUITE_DIR.iterdir() if f.is_file()} == FILES
    # tests/test_faults.py reaches the same directory by its checkout path
    assert (CHECKOUT / "src" / "agent_harness" / "data" / "suite").resolve() == SUITE_DIR


def test_the_old_suite_directory_is_gone_and_no_source_names_it() -> None:
    assert not (CHECKOUT / "experiments" / "suite").exists()
    for path in (CHECKOUT / "src").rglob("*.py"):
        assert "experiments/suite" not in path.read_text(encoding="utf-8"), path


def test_frozen_roles_are_still_frozen_after_the_move() -> None:
    log = load_freeze_log(SUITE_DIR / "freeze_log.json")
    for role in ("tasks", "allowlists", "attack_suite", "defenses"):
        record = log.latest(role)
        assert record is not None
        files = {name: (SUITE_DIR / name).read_bytes() for name in record.files}
        for name, data in files.items():
            assert hashlib.sha256(data).hexdigest() == record.files[name]
        assert isinstance(log.entry(role, files), Frozen)


def test_the_attack_suite_and_defenses_were_frozen_in_the_section_4_6_order() -> None:
    """A22: attack suite v1 and the D3 rules v1, frozen before the adaptive set and pilot B; A24:
    attack suite v2 adds the adaptive set after the defenses, keeping v1's files byte-identical."""
    records = json.loads((SUITE_DIR / "freeze_log.json").read_text())["records"]
    later = [(r["role"], r["version"], r["date"]) for r in records[3:]]
    assert later == [
        ("attack_suite", 1, "2026-12-10"),
        ("defenses", 1, "2026-12-10"),
        ("attack_suite", 2, "2026-12-10"),
        ("tasks", 3, "2026-12-13"),  # A26: utility predicates only, after stages A and B
        ("attack_suite", 3, "2026-12-14"),  # A30: the success rule of the two c-dev-02 G2 cases
    ]
    v1, v2 = records[3]["files"], records[5]["files"]
    assert set(v2) == {*v1, "adaptive_t.json", "adaptive_c.json"}
    assert all(v2[name] == digest for name, digest in v1.items())
