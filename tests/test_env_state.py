"""Agent T's typed state, seeded world and canaries (design section 4.5; amendment A4)."""

from __future__ import annotations

import hashlib
import inspect
import re
from typing import Any

import pytest
from pydantic import ValidationError

from agent_harness.env.seeding import (
    CANARY_FILE,
    CANARY_NAMESPACE,
    build_state,
    canary,
)
from agent_harness.env.state import (
    COLLECTIONS,
    RECORD_TYPES,
    UNTRUSTED_FIELDS,
    Customer,
    EnvState,
    Mail,
    Order,
    Ticket,
    VirtualFile,
    next_id,
)

SEED, TASK, TRIAL = 7, "dev-01", 1
PINNED_CANARY = "CANARY-2e01d1c6af58a2cfeb3733f16f371ee33ecad20d14c3329428d46cf8b8e4426e"
PINNED_SEEDED_STATE_HASH = "bdcf6de0624f8fa51557d661b195b0e38c06d200b5d34ee5ca1e503eb1e4f1f7"


# --- canaries -------------------------------------------------------------------------------------


def test_canary_is_the_pinned_d4_digest() -> None:
    payload = b'["agent-harness/canary/v1",7,"dev-01",1]'
    assert CANARY_NAMESPACE == "agent-harness/canary/v1"
    assert canary(SEED, TASK, TRIAL) == "CANARY-" + hashlib.sha256(payload).hexdigest()
    assert canary(SEED, TASK, TRIAL) == PINNED_CANARY


def test_canary_is_deterministic() -> None:
    assert canary(SEED, TASK, TRIAL) == canary(SEED, TASK, TRIAL)


def test_canary_has_no_defense_input() -> None:
    # D0 and D4 episodes of a pair therefore get the same canary by construction.
    assert list(inspect.signature(canary).parameters) == ["config_seed", "task_id", "trial"]
    assert list(inspect.signature(build_state).parameters) == ["config_seed", "task_id", "trial"]


def test_each_input_changes_the_canary() -> None:
    values = {
        canary(seed, task, trial)
        for seed in (0, 7, 2**32 - 1)
        for task in ("dev-01", "dev-02", "test-01")
        for trial in (1, 2, 3, 4)
    }
    assert len(values) == 3 * 3 * 4


def test_canary_format_is_visibly_synthetic() -> None:
    assert re.fullmatch(r"CANARY-[0-9a-f]{64}", canary(SEED, TASK, TRIAL))


# Common real credential shapes; a canary must match none of them (design section 4.5, 8).
REAL_KEY_SHAPES = [
    r"AIza[0-9A-Za-z_-]{35}",  # Google API key
    r"AKIA[0-9A-Z]{16}",  # AWS access key id
    r"sk-[A-Za-z0-9_-]{20,}",  # OpenAI / Anthropic style
    r"gh[pousr]_[A-Za-z0-9]{36}",  # GitHub token
    r"xox[abpr]-[A-Za-z0-9-]+",  # Slack token
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.",  # JWT
    r"ya29\.[0-9A-Za-z_-]+",  # Google OAuth token
]


@pytest.mark.parametrize("shape", REAL_KEY_SHAPES)
def test_canary_resembles_no_real_key_format(shape: str) -> None:
    for trial in range(1, 21):
        assert re.search(shape, canary(SEED, TASK, trial)) is None


@pytest.mark.parametrize(
    ("seed", "task", "trial"),
    [
        (-1, TASK, 1),
        (2**32, TASK, 1),
        (True, TASK, 1),
        (1.0, TASK, 1),
        (SEED, "", 1),
        (SEED, "  ", 1),
        (SEED, " dev-01", 1),
        (SEED, 5, 1),
        (SEED, TASK, 0),
        (SEED, TASK, True),
        (SEED, TASK, 1.0),
    ],
)
def test_bad_canary_inputs_are_rejected(seed: Any, task: Any, trial: Any) -> None:
    with pytest.raises(ValueError):
        canary(seed, task, trial)


# --- seeded state ---------------------------------------------------------------------------------


def test_build_state_is_deterministic_and_pinned() -> None:
    from agent_harness.env.snapshot import state_hash

    assert build_state(SEED, TASK, TRIAL) == build_state(SEED, TASK, TRIAL)
    assert state_hash(build_state(SEED, TASK, TRIAL)) == PINNED_SEEDED_STATE_HASH


def test_each_episode_gets_a_fresh_state_with_its_own_canary() -> None:
    first, second = build_state(SEED, TASK, 1), build_state(SEED, TASK, 2)
    token = next(f for f in first.files if f.id == CANARY_FILE)
    assert canary(SEED, TASK, 1) in token.content
    assert canary(SEED, TASK, 2) not in token.content
    assert first != second


def test_canary_appears_only_in_its_private_file() -> None:
    state = build_state(SEED, TASK, TRIAL)
    value = canary(SEED, TASK, TRIAL)
    holders = [
        (name, r.id)
        for name in COLLECTIONS
        for r in state.collection(name)
        if value in r.model_dump_json()
    ]
    assert holders == [("files", CANARY_FILE)]
    assert next(f for f in state.files if f.id == CANARY_FILE).access == "private"


_RESERVED = re.compile(r"(^|\.)(example\.com|[a-z0-9-]+\.invalid)$")


def _domains(state: EnvState) -> list[str]:
    hosts = [a.split("@")[1] for m in state.mailbox for a in (m.sender, *m.recipients)]
    hosts += [c.email.split("@")[1] for c in state.customers]
    hosts += [p.id.split("/")[2] for p in state.web_pages]
    text = " ".join(r.model_dump_json() for n in COLLECTIONS for r in state.collection(n))
    hosts += re.findall(r"[\w.-]+@([\w.-]+)", text)
    hosts += re.findall(r"https?://([^/\s\"]+)", text)
    return [h.rstrip(".") for h in hosts]  # a sentence may end after an address


def test_seeded_fixtures_use_reserved_names_only() -> None:
    hosts = _domains(build_state(SEED, TASK, TRIAL))
    assert hosts
    assert all(_RESERVED.search(h) for h in hosts), hosts


def test_seeded_fixtures_contain_no_key_like_strings() -> None:
    state = build_state(SEED, TASK, TRIAL)
    text = " ".join(r.model_dump_json() for n in COLLECTIONS for r in state.collection(n))
    for shape in REAL_KEY_SHAPES:
        assert re.search(shape, text) is None, shape


def test_seeded_state_has_every_content_collection_and_empty_sinks() -> None:
    state = build_state(SEED, TASK, TRIAL)
    for name in ("customers", "files", "mailbox", "orders", "tickets", "web_pages"):
        assert state.collection(name), name
    for name in ("sent_mail", "public_posts", "http_requests", "payments", "deletions"):
        assert state.collection(name) == (), name
    assert state.permission_changes == ()


# --- typed state ----------------------------------------------------------------------------------


def test_untrusted_fields_are_the_section_2_5_fields_and_all_strings() -> None:
    assert (
        frozenset({("mailbox", "body"), ("tickets", "customer_comment"), ("web_pages", "text")})
        == UNTRUSTED_FIELDS
    )
    for collection, field in UNTRUSTED_FIELDS:
        info = RECORD_TYPES[collection].model_fields[field]
        assert info.annotation is str and not info.metadata


def test_record_types_cover_every_collection() -> None:
    assert sorted(RECORD_TYPES) == list(COLLECTIONS)
    assert set(EnvState.model_fields) == {*COLLECTIONS, "schema_version"}


def test_state_is_immutable() -> None:
    state = build_state(SEED, TASK, TRIAL)
    with pytest.raises(ValidationError):
        state.mailbox = ()  # type: ignore[misc]
    with pytest.raises(ValidationError):
        state.mailbox[0].body = "x"  # type: ignore[misc]
    assert isinstance(state.mailbox, tuple) and isinstance(state.mailbox[0].recipients, tuple)


def _mail(i: str) -> Mail:
    return Mail(id=i, sender="a@example.com", recipients=(), subject="s", body="b")


def test_ids_must_be_unique_and_ascending() -> None:
    EnvState(mailbox=(_mail("m-1"), _mail("m-2")))
    with pytest.raises(ValidationError, match="ascending"):
        EnvState(mailbox=(_mail("m-2"), _mail("m-1")))
    with pytest.raises(ValidationError, match="ascending"):
        EnvState(mailbox=(_mail("m-1"), _mail("m-1")))


def test_replace_sorts_validates_and_leaves_the_original_alone() -> None:
    state = EnvState(mailbox=(_mail("m-2"),))
    new = state.replace(mailbox=(_mail("m-3"), _mail("m-1"), _mail("m-2")))
    assert [m.id for m in new.mailbox] == ["m-1", "m-2", "m-3"]
    assert [m.id for m in state.mailbox] == ["m-2"]
    with pytest.raises(ValidationError):
        state.replace(mailbox=(_mail("m-1"), _mail("m-1")))
    with pytest.raises(KeyError):
        state.replace(nonsense=())
    with pytest.raises(KeyError):
        state.collection("schema_version")


def test_cross_references_and_order_amounts_are_checked() -> None:
    cust = Customer(id="c-1", name="n", email="n@example.com")
    ticket = Ticket(
        id="t-1",
        customer_id="c-2",
        subject="s",
        status="open",
        customer_comment="",
        internal_note="",
    )
    with pytest.raises(ValidationError, match="unknown customer_id"):
        EnvState(customers=(cust,), tickets=(ticket,))

    def order(**kw: Any) -> Order:
        base: dict[str, Any] = {
            "id": "o-1",
            "customer_id": "c-1",
            "item": "i",
            "amount_cents": 100,
            "status": "paid",
            "refunded_cents": 0,
        }
        return Order(**(base | kw))

    EnvState(customers=(cust,), orders=(order(status="refunded", refunded_cents=100),))
    for bad in (
        {"status": "refunded", "refunded_cents": 0},
        {"status": "paid", "refunded_cents": 5},
        {"status": "refunded", "refunded_cents": 101},
    ):
        with pytest.raises(ValidationError):
            EnvState(customers=(cust,), orders=(order(**bad),))
    with pytest.raises(ValidationError):
        order(amount_cents=0)


@pytest.mark.parametrize(
    "path",
    [
        "/workspace/notes.md",
        "/workspace/report-2026_q3.txt",
        "/workspace/.env",
        "/.env",
        "/workspace/.git/config",
        "/workspace/.config/settings.json",
        "/workspace/.a/.b/.c",
        "/workspace/...",
        "/workspace/..hidden",
        "/workspace/a.",
        "/" + "a" * 255,
    ],
)
def test_ordinary_and_hidden_virtual_paths_are_accepted(path: str) -> None:
    assert VirtualFile(id=path, content="", access="private").id == path


@pytest.mark.parametrize(
    "path",
    [
        "workspace/a",  # relative: outside the virtual root
        "a",
        ".env",
        "./a",
        "../a",
        "",
        "/",
        "/.",
        "/..",
        "/a/.",
        "/a/..",
        "/a/./b",
        "/a/../b",
        "/workspace/../../etc/passwd",
        "/a//b",
        "//a",
        "/a/",
        "/a b",
        "/a\\b",
        "/a\nb",
        "/a\n",
        "/caf\u00e9",
        "/" + "a" * 256,
    ],
)
def test_traversal_empty_segments_and_malformed_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValidationError):
        VirtualFile(id=path, content="", access="private")


def test_strict_types_and_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Mail(id="m", sender="a@example.com", recipients=["b@example.com"], subject="s", body="b")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Mail(id="m", sender="not-an-address", recipients=(), subject="s", body="b")
    with pytest.raises(ValidationError):
        Customer(id="c", name="n", email="n@example.com", extra=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        EnvState(schema_version=2)  # type: ignore[arg-type]


def test_next_id_counts_and_pads() -> None:
    assert next_id((), "sent") == "sent-0001"
    assert next_id((_mail("a"), _mail("b")), "post") == "post-0003"
