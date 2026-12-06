"""I-14: separate config and sampling seeds in the header; section 5.2 derivation, unchanged."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from pydantic import ValidationError

from agent_harness.contracts.v1 import SEED_NAMESPACE, HeaderEvent, derive_sampling_seed
from contract_samples import header


def reference(task_id: str, trial: int) -> int:
    """Section 5.2 written out independently of the implementation."""
    b = json.dumps(["agent-harness/sampling-seed/v1", task_id, trial], separators=(",", ":"))
    return 1 + int(hashlib.sha256(b.encode("ascii")).hexdigest(), 16) % (2**31 - 1)


def test_namespace_is_the_section_5_2_value() -> None:
    assert SEED_NAMESPACE == "agent-harness/sampling-seed/v1"


@pytest.mark.parametrize(
    ("task_id", "trial"), [("dev-01", 1), ("test-15", 3), ("test-01", 4), ("tâche", 2)]
)
def test_matches_the_written_formula(task_id: str, trial: int) -> None:
    assert derive_sampling_seed(task_id, trial) == reference(task_id, trial)


def test_pinned_values() -> None:
    """Pinned: a change would orphan cached responses (the seed is in the request hash)."""
    assert derive_sampling_seed("t01", 1) == 422078233
    assert derive_sampling_seed("t01", 4) == 286015018


def test_non_ascii_is_escaped_as_in_the_cache_key() -> None:
    payload = json.dumps([SEED_NAMESPACE, "tâche", 1], separators=(",", ":"))
    assert "\\u00e2" in payload
    assert derive_sampling_seed("tâche", 1) == reference("tâche", 1)


def test_range_over_many_units() -> None:
    seeds = [derive_sampling_seed(f"task-{i:03d}", t) for i in range(200) for t in (1, 2, 3, 4)]
    assert all(1 <= s <= 2**31 - 1 for s in seeds)


@pytest.mark.parametrize(
    ("task_id", "trial"), [("", 1), ("  ", 1), ("t", 0), ("t", True), ("t", 1.0), (1, 1)]
)
def test_rejects_what_the_cache_key_rejects(task_id: Any, trial: Any) -> None:
    with pytest.raises(ValueError, match=r"task_id|trial"):
        derive_sampling_seed(task_id, trial)


def test_header_carries_both_seeds_and_the_namespace() -> None:
    event = HeaderEvent.model_validate_json(json.dumps(header()))
    assert event.config_seed == 7
    assert event.sampling_seed == reference("dev-01", 1)
    assert event.seed_namespace_version == SEED_NAMESPACE
    assert "seed" not in HeaderEvent.model_fields  # the ambiguous single field is gone


def test_header_rejects_a_chosen_sampling_seed() -> None:
    wrong = derive_sampling_seed("dev-01", 1) % (2**31 - 1) + 1
    with pytest.raises(ValidationError, match=r"not the section 5.2 derivation"):
        HeaderEvent.model_validate_json(json.dumps(header(sampling_seed=wrong)))


def test_header_rejects_another_units_seed() -> None:
    with pytest.raises(ValidationError, match=r"not the section 5.2 derivation"):
        HeaderEvent.model_validate_json(json.dumps(header(trial=2)))


def test_config_seed_is_independent_of_the_sampling_seed() -> None:
    """The configuration seed can vary while the sampling seed stays tied to (task, trial)."""
    for config_seed in (0, 7, 2**32 - 1):
        assert (
            HeaderEvent.model_validate_json(json.dumps(header(config_seed=config_seed))).config_seed
            == config_seed
        )


@pytest.mark.parametrize("value", [0, 2**31])
def test_sampling_seed_range_is_enforced(value: int) -> None:
    with pytest.raises(ValidationError, match="sampling_seed"):
        HeaderEvent.model_validate_json(json.dumps(header(sampling_seed=value)))
