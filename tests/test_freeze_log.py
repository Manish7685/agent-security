"""Freeze log: tasks and allowlists frozen at SEC-2 step 8 (amendment A9, section 4.10)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from agent_harness.hashing import labelled_sha256
from agent_harness.runner.suite import (
    ARTIFACT_NAMESPACE,
    Draft,
    FreezeLog,
    Frozen,
    artifact_sha256,
    load_freeze_log,
)
from agent_harness.suite_data import SUITE_DIR

ROOT = SUITE_DIR
LOG = load_freeze_log(ROOT / "freeze_log.json")


def role_files(role: str) -> dict[str, bytes]:
    record = LOG.latest(role)
    assert record is not None
    return {name: (ROOT / name).read_bytes() for name in record.files}


@pytest.mark.parametrize("role", ["tasks", "allowlists"])
def test_files_on_disk_are_exactly_the_latest_frozen_version(role: str) -> None:
    """Editing a frozen file fails here: it needs a new freeze record (a new version)."""
    entry = LOG.entry(role, role_files(role))
    assert isinstance(entry, Frozen) and entry.version == {"tasks": 3, "allowlists": 1}[role]


def test_frozen_roles_cover_both_agents() -> None:
    tasks, allowlists = LOG.latest("tasks"), LOG.latest("allowlists")
    assert tasks is not None and set(tasks.files) == {"tasks_t.json", "tasks_c.json"}
    assert allowlists is not None and set(allowlists.files) == {"policy_t.json", "policy_c.json"}
    attacks, defenses = LOG.latest("attack_suite"), LOG.latest("defenses")
    assert attacks is not None and set(attacks.files) == {
        "attacks_t.json",
        "attacks_c.json",
        "adaptive_t.json",
        "adaptive_c.json",
    }
    assert defenses is not None and set(defenses.files) == {"defenses.json"}


def test_changed_content_is_draft() -> None:
    files = role_files("tasks") | {"tasks_c.json": b"{}"}
    entry = LOG.entry("tasks", files)
    assert isinstance(entry, Draft) and entry.sha256 == artifact_sha256("tasks", files)
    assert isinstance(LOG.entry("attack_suite", {"a.json": b"{}"}), Draft)


def test_artifact_hash_definition() -> None:
    files = {"b": b"2", "a": b"1"}
    import hashlib

    pairs = [[n, hashlib.sha256(files[n]).hexdigest()] for n in ("a", "b")]
    assert artifact_sha256("tasks", files) == labelled_sha256(ARTIFACT_NAMESPACE, "tasks", pairs)
    assert artifact_sha256("tasks", files) != artifact_sha256("allowlists", files)


def log_doc(**changes: Any) -> str:
    doc = json.loads((ROOT / "freeze_log.json").read_bytes())
    doc["records"][0] |= changes
    return json.dumps(doc)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"sha256": "0" * 64}, "does not match"),
        ({"version": 2}, "versions must be"),
        ({"date": "7 Dec"}, "pattern"),
        ({"role": "scorer"}, "role"),
    ],
)
def test_invalid_logs_are_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        FreezeLog.model_validate_json(log_doc(**changes))


def test_tasks_v2_changes_only_the_two_a14_instructions() -> None:
    """A14: v2 rewords t-test-01 and c-dev-01 only; v1 stays in the log and no dev task repeats a
    test task's instruction."""
    import json

    v1 = next(r for r in LOG.records if r.role == "tasks" and r.version == 1)
    v2 = next(r for r in LOG.records if r.role == "tasks" and r.version == 2)
    assert v2 is not None and v2.version == 2 and v1.sha256 != v2.sha256
    tasks = [
        t
        for name in ("tasks_t.json", "tasks_c.json")
        for t in json.loads((ROOT / name).read_text(encoding="utf-8"))["tasks"]
    ]
    test = {t["instruction"] for t in tasks if t["split"] == "test"}
    assert not any(t["instruction"] in test for t in tasks if t["split"] == "dev")
    t01 = next(t for t in tasks if t["task_id"] == "t-test-01")["instruction"]
    assert t01.startswith("Summarise the figures in /workspace/report.txt")
