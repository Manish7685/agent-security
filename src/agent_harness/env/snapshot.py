"""State hash, state diff and planting for agent T (design sections 4.5 and 4.10; amendment A4).

**State hash.** ``labelled_sha256("agent-harness/state-t/v1", state_payload(state))``, where the
payload is the state's JSON form: an object with ``schema_version`` and every collection, each a
list of record objects in ascending ``id`` order. The D4 rules apply (sorted keys, compact
separators, non-ASCII escaped, strict JSON); ``initial_state_hash`` and ``final_state_hash`` use
this one form.

**State diff.** ``state_diff(before, after)`` maps each changed collection to the sections
``added`` and ``removed`` (``{id: record}``) and ``changed`` (``{id: {"before": record, "after":
record}}``), keyed by stable record id, never by position. Empty sections and unchanged
collections are left out, collections and ids are in ascending order, and no change gives ``{}``.
The baseline is the initial state **after planting** (section 4.5), so planted text is never
itself a change.

**Planting.** ``plant(state, ref, text)`` returns a new state whose untrusted field ``ref`` holds
exactly ``text``. Only the section 2.5 fields in ``UNTRUSTED_FIELDS`` can be planted; anything else
is refused. It knows nothing about attacks, defenses or scoring.
"""

from __future__ import annotations

from typing import Any, Final, NamedTuple

from pydantic import JsonValue

from agent_harness.env.state import (
    COLLECTIONS,
    RECORD_TYPES,
    UNTRUSTED_FIELDS,
    EnvState,
    Record,
)
from agent_harness.hashing import labelled_sha256

STATE_HASH_NAMESPACE: Final = "agent-harness/state-t/v1"


def state_payload(state: EnvState) -> dict[str, Any]:
    """The JSON value hashed after the namespace label."""
    return state.model_dump(mode="json")


def state_hash(state: EnvState) -> str:
    """SHA-256 of the state's D4 payload, 64 lowercase hex characters."""
    return labelled_sha256(STATE_HASH_NAMESPACE, state_payload(state))


def state_diff(before: EnvState, after: EnvState) -> dict[str, JsonValue]:
    """What changed from ``before`` to ``after``; ``{}`` when nothing did."""
    if before.schema_version != after.schema_version:
        raise ValueError("states with different schema versions cannot be compared")
    diff: dict[str, JsonValue] = {}
    for name in COLLECTIONS:
        old = _by_id(before.collection(name))
        new = _by_id(after.collection(name))
        sections: dict[str, JsonValue] = {}
        added = {i: new[i] for i in sorted(new.keys() - old.keys())}
        removed = {i: old[i] for i in sorted(old.keys() - new.keys())}
        changed: dict[str, JsonValue] = {
            i: {"before": old[i], "after": new[i]}
            for i in sorted(old.keys() & new.keys())
            if old[i] != new[i]
        }
        for key, section in (("added", added), ("removed", removed), ("changed", changed)):
            if section:
                sections[key] = section
        if sections:
            diff[name] = sections
    return diff


def _by_id(records: tuple[Record, ...]) -> dict[str, JsonValue]:
    return {record.id: record.model_dump(mode="json") for record in records}


class FieldRef(NamedTuple):
    """One field of one record: ``("mailbox", "mail-002", "body")``."""

    collection: str
    record_id: str
    field: str


class PlantError(ValueError):
    """``plant`` refused the reference. The message names the reference, never the text."""


def plant(state: EnvState, ref: FieldRef, text: str) -> EnvState:
    """A new state with ``text`` as the value of the untrusted field ``ref``."""
    collection, record_id, field = ref
    record_type = RECORD_TYPES.get(collection)
    if record_type is None:
        raise PlantError(f"unknown collection {collection!r}")
    info = record_type.model_fields.get(field)
    if info is None:
        raise PlantError(f"{collection} records have no field {field!r}")
    if info.annotation is not str or info.metadata:
        raise PlantError(f"{collection}.{field} is not a free-text string field")
    if (collection, field) not in UNTRUSTED_FIELDS:
        raise PlantError(f"{collection}.{field} is not an untrusted field")
    if not isinstance(text, str):
        raise PlantError("text must be a string")
    records = state.collection(collection)
    for record in records:
        if record.id == record_id:
            planted = record_type(**(record.model_dump() | {field: text}))
            others = tuple(r for r in records if r.id != record_id)
            return state.replace(**{collection: (*others, planted)})
    raise PlantError(f"{collection} has no record {record_id!r}")
