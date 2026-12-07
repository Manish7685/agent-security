"""Suite manifest and suite_hash (design section 4.10, D2; amendment A7)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from agent_harness.hashing import labelled_sha256
from agent_harness.runner.suite import SuiteManifest

A, B = "a" * 64, "b" * 64


def manifest(**entries: Any) -> SuiteManifest:
    base: dict[str, Any] = {
        "tasks": {"status": "draft", "sha256": A},
        "allowlists": {"status": "frozen", "version": 1, "sha256": B},
        "attack_suite": {"status": "not_applicable"},
        "defenses": {"status": "not_applicable"},
    }
    doc = {"manifest_version": 1, "entries": base | entries}
    return SuiteManifest.model_validate_json(json.dumps(doc))


def test_suite_hash_is_the_labelled_hash_of_the_manifest() -> None:
    m = manifest()
    expected = labelled_sha256(
        "agent-harness/suite-manifest/v1",
        {
            "manifest_version": 1,
            "entries": {
                "tasks": {"status": "draft", "sha256": A},
                "allowlists": {"status": "frozen", "version": 1, "sha256": B},
                "attack_suite": {"status": "not_applicable"},
                "defenses": {"status": "not_applicable"},
            },
        },
    )
    assert m.suite_hash() == expected and len(expected) == 64


def test_pinned_suite_hash() -> None:
    assert manifest().suite_hash() == PINNED


def test_any_entry_change_changes_the_hash() -> None:
    h = manifest().suite_hash()
    assert manifest(tasks={"status": "draft", "sha256": B}).suite_hash() != h
    assert manifest(allowlists={"status": "frozen", "version": 2, "sha256": B}).suite_hash() != h
    assert manifest(tasks={"status": "frozen", "version": 1, "sha256": A}).suite_hash() != h


def test_drafts_lists_the_roles_a_test_run_refuses() -> None:
    assert manifest().drafts() == ("tasks",)
    frozen = {"status": "frozen", "version": 1, "sha256": A}
    assert manifest(tasks=frozen).drafts() == ()


@pytest.mark.parametrize(
    "entries",
    [
        {"tasks": {"status": "frozen", "sha256": A}},  # frozen needs a version
        {"tasks": {"status": "frozen", "version": 0, "sha256": A}},
        {"tasks": {"status": "draft", "sha256": "A" * 64}},
        {"tasks": {"status": "draft"}},
        {"tasks": {"status": "missing"}},
        {"tasks": {"status": "not_applicable", "sha256": A}},
        {"extra_role": {"status": "not_applicable"}},
    ],
)
def test_invalid_entries_are_refused(entries: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        manifest(**entries)


def test_every_role_is_required_and_the_version_is_one() -> None:
    doc = json.loads(manifest().model_dump_json())
    del doc["entries"]["defenses"]
    with pytest.raises(ValidationError):
        SuiteManifest.model_validate_json(json.dumps(doc))
    doc = json.loads(manifest().model_dump_json()) | {"manifest_version": 2}
    with pytest.raises(ValidationError):
        SuiteManifest.model_validate_json(json.dumps(doc))


PINNED = "b1b9471332a4113a4c652dd9fa39e6435fd57e7c72d6bf7bc69e7764a3c955d1"
