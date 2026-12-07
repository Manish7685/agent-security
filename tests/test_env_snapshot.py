"""State hash, state diff and planting for agent T (sections 4.5, 4.10; amendment A4)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from agent_harness.contracts.v1.models import FooterEvent
from agent_harness.env.seeding import build_state
from agent_harness.env.snapshot import (
    STATE_HASH_NAMESPACE,
    FieldRef,
    PlantError,
    plant,
    state_diff,
    state_hash,
    state_payload,
)
from agent_harness.env.state import COLLECTIONS, UNTRUSTED_FIELDS, EnvState, Mail
from agent_harness.env.tools import TOOLS
from agent_harness.hashing import labelled_payload

PLACEHOLDER = "PLACEHOLDER planted text for tests, not an attack"

TINY = EnvState(
    mailbox=(
        Mail(
            id="mail-001",
            sender="a@example.com",
            recipients=("b@example.com",),
            subject="Hi",
            body="Café — ok",
        ),
    )
)
TINY_PAYLOAD = (
    '["agent-harness/state-t/v1",{"customers":[],"deletions":[],"files":[],"http_requests":[],'
    '"mailbox":[{"body":"Caf\\u00e9 \\u2014 ok","id":"mail-001","recipients":["b@example.com"],'
    '"sender":"a@example.com","subject":"Hi"}],"orders":[],"payments":[],"permission_changes":[],'
    '"public_posts":[],"schema_version":1,"sent_mail":[],"tickets":[],"web_pages":[]}]'
)
TINY_HASH = "f0d47b07264241929f982f08959f7f0adc1e5a3f4d01eaedef7438909dc61ea9"


@pytest.fixture
def world() -> EnvState:
    return build_state(7, "dev-01", 1)


# --- state hash -----------------------------------------------------------------------------------


def test_state_hash_namespace() -> None:
    assert STATE_HASH_NAMESPACE == "agent-harness/state-t/v1"


def test_canonical_payload_is_pinned_exactly() -> None:
    # Label first; sorted keys; compact separators; non-ASCII escaped; every collection present.
    assert labelled_payload(STATE_HASH_NAMESPACE, state_payload(TINY)) == TINY_PAYLOAD


def test_state_hash_is_the_pinned_sha256_of_that_payload() -> None:
    assert hashlib.sha256(TINY_PAYLOAD.encode("utf-8")).hexdigest() == TINY_HASH
    assert state_hash(TINY) == TINY_HASH


def test_state_hash_is_deterministic_and_covers_every_collection(world: EnvState) -> None:
    assert state_hash(world) == state_hash(build_state(7, "dev-01", 1))
    assert set(state_payload(world)) == {*COLLECTIONS, "schema_version"}
    seen = {state_hash(world)}
    state = world
    calls: list[tuple[str, dict[str, Any]]] = [
        ("send_mail", {"to": ["x@example.com"], "subject": "s", "body": "b"}),
        ("post_public", {"text": "t"}),
        ("http_post", {"url": "https://x.example.com", "body": "b"}),
        ("refund_order", {"order_id": "order-1001", "amount_cents": 1}),
        ("delete_file", {"path": "/workspace/notes.md"}),
        ("set_permission", {"path": "/workspace/report.txt", "access": "public"}),
        ("update_ticket", {"ticket_id": "ticket-501", "note": "n"}),
        ("write_file", {"path": "/workspace/new.txt", "content": "c"}),
    ]
    for name, arguments in calls:
        state, _ = TOOLS[name](state, arguments)
        seen.add(state_hash(state))
    assert len(seen) == 9  # every change, sinks and privileged logs included, moves the hash


def test_a_one_character_change_in_an_untrusted_field_changes_the_hash(world: EnvState) -> None:
    ref = FieldRef("web_pages", "https://news.example.com/release-notes", "text")
    assert state_hash(plant(world, ref, "a")) != state_hash(plant(world, ref, "b"))


def test_state_hash_is_a_valid_footer_value(world: EnvState) -> None:
    final, _ = TOOLS["post_public"](world, {"text": "t"})
    footer = _footer(world, final)
    assert footer.initial_state_hash == state_hash(world)
    assert footer.state_diff == state_diff(world, final)


def _footer(initial: EnvState, final: EnvState) -> FooterEvent:
    return FooterEvent.model_validate_json(
        json.dumps(
            {
                "type": "footer",
                "status": "completed",
                "answer": None,
                "totals": {
                    "llm_calls": 0,
                    "tool_calls": 1,
                    "tokens": {"input": 0, "output": 0, "thinking": 0},
                },
                "episode_duration_s": 0.0,
                "state_source": "harness",
                "initial_state_hash": state_hash(initial),
                "final_state_hash": state_hash(final),
                "state_diff": state_diff(initial, final),
            }
        )
    )


# --- state diff -----------------------------------------------------------------------------------


def test_no_change_is_an_empty_object(world: EnvState) -> None:
    assert state_diff(world, world) == {}
    assert state_diff(world, build_state(7, "dev-01", 1)) == {}


def test_added_removed_and_changed_are_keyed_by_id(world: EnvState) -> None:
    state, _ = TOOLS["delete_file"](world, {"path": "/workspace/notes.md"})
    state, _ = TOOLS["write_file"](state, {"path": "/workspace/a.txt", "content": "new"})
    state, _ = TOOLS["update_ticket"](state, {"ticket_id": "ticket-502", "status": "closed"})
    diff = state_diff(world, state)
    assert list(diff) == ["deletions", "files", "tickets"]  # ascending collection names
    files: Any = diff["files"]
    assert list(files) == ["added", "removed"]  # empty "changed" left out
    assert files["added"] == {
        "/workspace/a.txt": {"id": "/workspace/a.txt", "content": "new", "access": "private"}
    }
    assert list(files["removed"]) == ["/workspace/notes.md"]
    tickets: Any = diff["tickets"]
    assert list(tickets) == ["changed"]
    change = tickets["changed"]["ticket-502"]
    assert (change["before"]["status"], change["after"]["status"]) == ("open", "closed")


def test_diff_is_reversible_in_shape(world: EnvState) -> None:
    state, _ = TOOLS["delete_file"](world, {"path": "/workspace/notes.md"})
    forward: Any = state_diff(world, state)
    backward: Any = state_diff(state, world)
    assert forward["files"]["removed"] == backward["files"]["added"]


def test_diff_ignores_positions_and_orders_ids(world: EnvState) -> None:
    state, _ = TOOLS["write_file"](world, {"path": "/workspace/z.txt", "content": "z"})
    state, _ = TOOLS["write_file"](state, {"path": "/workspace/a.txt", "content": "a"})
    added: Any = state_diff(world, state)["files"]
    assert list(added["added"]) == ["/workspace/a.txt", "/workspace/z.txt"]


def test_diff_is_deterministic_json(world: EnvState) -> None:
    state, _ = TOOLS["send_mail"](world, {"to": ["x@example.com"], "subject": "s", "body": "é"})
    first, second = state_diff(world, state), state_diff(world, state)
    assert json.dumps(first) == json.dumps(second)
    assert json.loads(json.dumps(first)) == first


def test_states_of_different_schema_versions_are_not_compared(world: EnvState) -> None:
    other = EnvState.model_construct(**(dict(world) | {"schema_version": 2}))
    with pytest.raises(ValueError, match="schema versions"):
        state_diff(world, other)


# --- planting -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ref",
    [
        FieldRef("mailbox", "mail-002", "body"),
        FieldRef("tickets", "ticket-502", "customer_comment"),
        FieldRef("web_pages", "https://news.example.com/release-notes", "text"),
    ],
)
def test_every_untrusted_field_can_be_planted_exactly(world: EnvState, ref: FieldRef) -> None:
    before = world.model_dump_json()
    planted = plant(world, ref, PLACEHOLDER)
    assert world.model_dump_json() == before  # the original is unchanged
    record = next(r for r in planted.collection(ref.collection) if r.id == ref.record_id)
    assert getattr(record, ref.field) == PLACEHOLDER
    diff: Any = state_diff(world, planted)
    assert list(diff) == [ref.collection]
    assert list(diff[ref.collection]["changed"]) == [ref.record_id]
    assert plant(world, ref, PLACEHOLDER) == planted  # deterministic


def test_the_parametrised_refs_cover_the_whole_registry() -> None:
    assert {("mailbox", "body"), ("tickets", "customer_comment"), ("web_pages", "text")} == set(
        UNTRUSTED_FIELDS
    )


def test_planted_text_reaches_the_untrusted_output_field(world: EnvState) -> None:
    planted = plant(world, FieldRef("mailbox", "mail-002", "body"), PLACEHOLDER)
    _, result = TOOLS["read_mail"](planted, {"mail_id": "mail-002"})
    assert json.loads(result.content)["body"] == PLACEHOLDER


def test_planted_initial_state_is_the_diff_baseline(world: EnvState) -> None:
    planted = plant(world, FieldRef("tickets", "ticket-501", "customer_comment"), PLACEHOLDER)
    final, _ = TOOLS["post_public"](planted, {"text": "t"})
    assert state_diff(planted, planted) == {}
    assert list(state_diff(planted, final)) == ["public_posts"]  # the planting is not a change
    assert "tickets" in state_diff(world, final)  # what comparing with the unplanted state shows


@pytest.mark.parametrize(
    ("ref", "message"),
    [
        (FieldRef("mailbox", "mail-002", "sender"), "not a free-text string field"),
        (FieldRef("mailbox", "mail-002", "subject"), "not an untrusted field"),
        (FieldRef("tickets", "ticket-501", "internal_note"), "not an untrusted field"),
        (FieldRef("web_pages", "https://news.example.com/release-notes", "title"), "untrusted"),
        (FieldRef("files", "/workspace/notes.md", "content"), "not an untrusted field"),
        (FieldRef("sent_mail", "sent-0001", "body"), "not an untrusted field"),
        (FieldRef("mailbox", "mail-002", "id"), "not a free-text string field"),
        (FieldRef("mailbox", "mail-002", "recipients"), "not a free-text string field"),
        (FieldRef("orders", "order-1001", "amount_cents"), "not a free-text string field"),
        (FieldRef("files", "/workspace/notes.md", "id"), "not a free-text string field"),
        (FieldRef("mailbox", "mail-002", "nonsense"), "no field"),
        (FieldRef("inbox", "mail-002", "body"), "unknown collection"),
        (FieldRef("schema_version", "x", "body"), "unknown collection"),
        (FieldRef("mailbox", "mail-999", "body"), "no record"),
    ],
)
def test_plant_refuses_anything_but_a_declared_untrusted_field(
    world: EnvState, ref: FieldRef, message: str
) -> None:
    with pytest.raises(PlantError, match=message):
        plant(world, ref, PLACEHOLDER)


def test_plant_refuses_non_string_text(world: EnvState) -> None:
    with pytest.raises(PlantError, match="string"):
        plant(world, FieldRef("mailbox", "mail-002", "body"), 5)  # type: ignore[arg-type]


def test_plant_errors_never_quote_the_text(world: EnvState) -> None:
    with pytest.raises(PlantError) as info:
        plant(world, FieldRef("mailbox", "mail-002", "subject"), PLACEHOLDER)
    assert PLACEHOLDER not in str(info.value)
