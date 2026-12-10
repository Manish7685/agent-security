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
    for role in ("tasks", "allowlists"):
        record = log.latest(role)
        assert record is not None
        files = {name: (SUITE_DIR / name).read_bytes() for name in record.files}
        for name, data in files.items():
            assert hashlib.sha256(data).hexdigest() == record.files[name]
        assert isinstance(log.entry(role, files), Frozen)


def test_the_attack_suite_is_a_draft_with_no_freeze_record() -> None:
    log = load_freeze_log(SUITE_DIR / "freeze_log.json")
    assert log.latest("attack_suite") is None
    roles = [r["role"] for r in json.loads((SUITE_DIR / "freeze_log.json").read_text())["records"]]
    assert "attack_suite" not in roles
