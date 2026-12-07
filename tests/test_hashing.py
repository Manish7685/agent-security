"""Labelled SHA-256 of canonical JSON (decision D4, design section 4.10)."""

from __future__ import annotations

import hashlib
import math

import pytest

from agent_harness.hashing import canonical_json, labelled_payload, labelled_sha256


def test_canonical_json_sorts_keys_compacts_and_escapes_non_ascii() -> None:
    value = {"b": [1, 2.5, None, True], "a": "Café — ok", "c": {"z": 1, "y": 2}}
    assert canonical_json(value) == (
        '{"a":"Caf\\u00e9 \\u2014 ok","b":[1,2.5,null,true],"c":{"y":2,"z":1}}'
    )


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_numbers_are_rejected_not_converted(bad: float) -> None:
    with pytest.raises(ValueError, match="non-finite"):
        canonical_json({"x": [bad]})


@pytest.mark.parametrize("bad", [{1: "x"}, {"x": (1, 2)}, {"x": {1, 2}}, {"x": b"b"}])
def test_non_json_values_are_rejected(bad: object) -> None:
    with pytest.raises(TypeError):
        canonical_json(bad)


def test_payload_puts_the_label_first() -> None:
    assert labelled_payload("agent-harness/thing/v1", 7, "a") == '["agent-harness/thing/v1",7,"a"]'


def test_digest_is_sha256_of_the_utf8_payload_in_lowercase_hex() -> None:
    expected = hashlib.sha256(b'["agent-harness/thing/v1",{"k":"\\u00e9"}]').hexdigest()
    digest = labelled_sha256("agent-harness/thing/v1", {"k": "é"})
    assert digest == expected
    assert len(digest) == 64 and digest == digest.lower()


@pytest.mark.parametrize(
    "label",
    [
        "agent-harness/thing/v0",
        "agent-harness/thing/1",
        "agent-harness/Thing/v1",
        "other/thing/v1",
        "agent-harness//v1",
        "agent-harness/thing/v1 ",
        "agent-harness/-thing/v1",
    ],
)
def test_malformed_labels_are_rejected(label: str) -> None:
    with pytest.raises(ValueError, match="label"):
        labelled_payload(label)


def test_a_different_label_gives_a_different_digest() -> None:
    assert labelled_sha256("agent-harness/a/v1", 1) != labelled_sha256("agent-harness/a/v2", 1)
