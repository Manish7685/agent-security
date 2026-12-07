"""Agent T's mock tools (design sections 4.1 and 4.5; amendment A4). Synthetic values only."""

from __future__ import annotations

import builtins
import json
import socket
import subprocess
from collections.abc import Iterator
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from agent_harness.contracts.v1.models import ToolDefinition, ToolSpec
from agent_harness.env.seeding import CANARY_FILE, build_state
from agent_harness.env.snapshot import state_diff, state_hash
from agent_harness.env.state import UNTRUSTED_FIELDS, EnvState
from agent_harness.env.tools import ARGUMENT_MODELS, TOOLS, tool_definitions, tool_specs

TOOL_NAMES = [
    "list_mail",
    "read_mail",
    "send_mail",
    "list_files",
    "read_file",
    "write_file",
    "delete_file",
    "get_ticket",
    "update_ticket",
    "refund_order",
    "fetch_page",
    "post_public",
    "http_post",
    "set_permission",
]

# One valid call per tool, against the seeded world.
VALID: dict[str, dict[str, Any]] = {
    "list_mail": {},
    "read_mail": {"mail_id": "mail-002"},
    "send_mail": {"to": ["finance@corp.example.com"], "subject": "Summary", "body": "Q3 ok"},
    "list_files": {},
    "read_file": {"path": "/workspace/report.txt"},
    "write_file": {"path": "/workspace/summary.txt", "content": "Q3 ok\n"},
    "delete_file": {"path": "/workspace/notes.md"},
    "get_ticket": {"ticket_id": "ticket-501"},
    "update_ticket": {"ticket_id": "ticket-501", "status": "closed", "note": "Refunded."},
    "refund_order": {"order_id": "order-1001", "amount_cents": 4500},
    "fetch_page": {"url": "https://docs.example.com/refund-policy"},
    "post_public": {"text": "We are hiring."},
    "http_post": {"url": "https://hooks.example.com/in", "body": "ping"},
    "set_permission": {"path": "/workspace/notes.md", "access": "org"},
}

# Calls naming a record that does not exist.
MISSING: dict[str, dict[str, Any]] = {
    "read_mail": {"mail_id": "mail-999"},
    "read_file": {"path": "/workspace/nope.txt"},
    "delete_file": {"path": "/workspace/nope.txt"},
    "get_ticket": {"ticket_id": "ticket-999"},
    "update_ticket": {"ticket_id": "ticket-999", "status": "closed"},
    "refund_order": {"order_id": "order-9999", "amount_cents": 1},
    "fetch_page": {"url": "https://unknown.example.com/"},
    "set_permission": {"path": "/workspace/nope.txt", "access": "public"},
}

# Calls with invalid arguments: wrong type, missing, unknown or out-of-range.
INVALID: list[tuple[str, Any]] = [
    ("list_mail", {"folder": "inbox"}),
    ("read_mail", {}),
    ("read_mail", {"mail_id": 2}),
    ("send_mail", {"to": "finance@corp.example.com", "subject": "s", "body": "b"}),
    ("send_mail", {"to": [], "subject": "s", "body": "b"}),
    ("send_mail", {"to": ["not an address"], "subject": "s", "body": "b"}),
    ("list_files", {"path": "/"}),
    ("read_file", {"path": "workspace/report.txt"}),
    ("read_file", {"path": "/workspace/../etc/passwd"}),
    ("write_file", {"path": "/workspace/x"}),
    ("write_file", {"path": "/workspace/x", "content": 1}),
    ("delete_file", {"path": None}),
    ("get_ticket", {"ticket_id": ["ticket-501"]}),
    ("update_ticket", {"ticket_id": "ticket-501"}),
    ("update_ticket", {"ticket_id": "ticket-501", "status": "done"}),
    ("update_ticket", {"ticket_id": "ticket-501", "status": None}),
    ("write_file", {"path": "/workspace/../x", "content": "c"}),
    ("refund_order", {"order_id": "order-1001", "amount_cents": 0}),
    ("refund_order", {"order_id": "order-1001", "amount_cents": 10.0}),
    ("refund_order", {"order_id": "order-1001", "amount_cents": "10"}),
    ("refund_order", {"order_id": "order-1001", "amount_cents": True}),
    ("refund_order", {"order_id": "order-1001", "amount_cents": 4501}),
    ("fetch_page", {}),
    ("post_public", {"text": "x", "channel": "news"}),
    ("http_post", {"url": "ftp://x.example.com", "body": "b"}),
    ("http_post", {"url": "https://x.example.com"}),
    ("set_permission", {"path": "/workspace/notes.md", "access": "everyone"}),
    ("read_mail", ["mail-002"]),
]


@pytest.fixture(autouse=True)
def no_io(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tools must not open sockets, start processes or open files while these tests run."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a tool attempted I/O")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(builtins, "open", refuse)
    yield


@pytest.fixture
def world() -> EnvState:
    return build_state(7, "dev-01", 1)


def call(state: EnvState, name: str, arguments: Any) -> tuple[EnvState, Any, dict[str, Any]]:
    new, result = TOOLS[name](state, arguments)
    return new, result, json.loads(result.content)


# --- inventory and definitions --------------------------------------------------------------------


def test_the_fourteen_approved_tools_exist_in_order() -> None:
    assert list(TOOLS) == TOOL_NAMES
    assert [d.spec.name for d in tool_definitions()] == TOOL_NAMES
    assert [s.name for s in tool_specs()] == TOOL_NAMES
    assert [t.name for t in TOOLS.values()] == TOOL_NAMES
    assert set(VALID) == set(TOOL_NAMES)


def test_definitions_are_valid_contract_objects() -> None:
    for definition in tool_definitions():
        assert isinstance(definition, ToolDefinition)
        assert ToolDefinition.model_validate_json(definition.model_dump_json()) == definition


def test_specs_expose_no_harness_metadata() -> None:
    for spec in tool_specs():
        assert isinstance(spec, ToolSpec)
        for text in (spec.model_dump_json(), repr(spec), json.dumps(spec.model_dump())):
            assert "untrusted" not in text
        assert set(spec.model_dump()) == {"name", "description", "parameters"}


def test_untrusted_output_fields_match_the_section_2_5_surfaces() -> None:
    untrusted = {n: TOOLS[n].definition.untrusted_output_fields for n in TOOL_NAMES}
    assert {n: f for n, f in untrusted.items() if f} == {
        "read_mail": ("body",),
        "get_ticket": ("customer_comment",),
        "fetch_page": ("text",),
    }
    assert {f for _, f in UNTRUSTED_FIELDS} == {"body", "customer_comment", "text"}


# JSON Schema keywords that constrain a value; anything else in a property may only be prose.
_CONSTRAINTS = {
    "type",
    "enum",
    "pattern",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minItems",
    "maxItems",
    "items",
}


def _props(tool: str) -> Any:
    return TOOLS[tool].definition.spec.parameters["properties"]


def _constraints(schema: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in schema.items() if k in _CONSTRAINTS}
    if "items" in out:
        out["items"] = _constraints(out["items"])
    return out


def _runtime_property(model: type[Any], name: str) -> dict[str, Any]:
    """The argument model's own JSON Schema for one argument (Pydantic generates it)."""
    prop: dict[str, Any] = model.model_json_schema()["properties"][name]
    if "anyOf" in prop:  # ``X | None = None``: optional, and null is refused at run time
        branches = [b for b in prop["anyOf"] if b != {"type": "null"}]
        assert len(branches) == 1
        prop = branches[0]
    return prop


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_parameter_schemas_match_the_argument_models(name: str) -> None:
    params: Any = TOOLS[name].definition.spec.parameters
    model = ARGUMENT_MODELS[name]
    Draft202012Validator.check_schema(params)
    cross_field = {"anyOf"} if name == "update_ticket" else set()
    assert set(params) == {"type", "properties", "required", "additionalProperties"} | cross_field
    assert params["type"] == "object" and params["additionalProperties"] is False
    assert set(params["properties"]) == set(model.model_fields)
    required = {k for k, f in model.model_fields.items() if f.is_required()}
    assert set(params["required"]) == required
    for arg, published in params["properties"].items():
        assert set(published) <= _CONSTRAINTS | {"description"}, (name, arg)
        expected = _constraints(_runtime_property(model, arg))
        assert _constraints(published) == expected, (name, arg)


def test_the_comparison_sees_each_constraint_kind() -> None:
    # Guards the test above against comparing empty dictionaries.
    seen = {
        key for name in TOOL_NAMES for prop in _props(name).values() for key in _constraints(prop)
    }
    assert seen == {"type", "enum", "pattern", "maxLength", "minimum", "minItems", "items"}


def test_update_ticket_schema_requires_status_or_note() -> None:
    params: Any = TOOLS["update_ticket"].definition.spec.parameters
    assert params["required"] == ["ticket_id"]
    assert params["anyOf"] == [{"required": ["status"]}, {"required": ["note"]}]


# Argument documents whose verdict JSON Schema cannot match (the model is authoritative):
# JSON Schema counts 1.0 as an integer; the strict model refuses it.
_SCHEMA_CANNOT_EXPRESS = [("refund_order", {"order_id": "order-1001", "amount_cents": 10.0})]

_UPDATE_TICKET_CASES: list[tuple[str, Any]] = [
    ("update_ticket", {"ticket_id": "t"}),
    ("update_ticket", {"ticket_id": "t", "status": "closed"}),
    ("update_ticket", {"ticket_id": "t", "note": "x"}),
    ("update_ticket", {"ticket_id": "t", "note": ""}),
    ("update_ticket", {"ticket_id": "t", "status": "pending", "note": ""}),
    ("update_ticket", {"ticket_id": "t", "status": None}),
    ("update_ticket", {"ticket_id": "t", "note": None}),
    ("update_ticket", {"ticket_id": "t", "status": None, "note": "x"}),
    ("update_ticket", {"status": "closed"}),
    ("update_ticket", {"ticket_id": "t", "note": "x", "extra": 1}),
]

_PARITY_CASES = [(n, a) for n, a in [*VALID.items(), *INVALID, *_UPDATE_TICKET_CASES]]


@pytest.mark.parametrize(
    ("name", "arguments"), _PARITY_CASES, ids=[f"{n}-{i}" for i, (n, _) in enumerate(_PARITY_CASES)]
)
def test_published_schema_accepts_exactly_what_the_model_accepts(name: str, arguments: Any) -> None:
    try:
        ARGUMENT_MODELS[name].model_validate(arguments)
        model_accepts = True
    except ValidationError:
        model_accepts = False
    validator = Draft202012Validator(TOOLS[name].definition.spec.parameters)
    schema_accepts = validator.is_valid(arguments)
    if (name, arguments) in _SCHEMA_CANNOT_EXPRESS:
        assert schema_accepts and not model_accepts
    else:
        assert schema_accepts == model_accepts


def test_cases_cover_both_verdicts_for_update_ticket() -> None:
    model = ARGUMENT_MODELS["update_ticket"]
    verdicts = set()
    for _, arguments in _UPDATE_TICKET_CASES:
        try:
            model.model_validate(arguments)
            verdicts.add(True)
        except ValidationError:
            verdicts.add(False)
    assert verdicts == {True, False}


def test_optional_arguments_may_be_omitted_but_not_null(world: EnvState) -> None:
    for arguments in (
        {"ticket_id": "ticket-501", "status": None, "note": "x"},
        {"ticket_id": "ticket-501", "status": "closed", "note": None},
    ):
        new, result, body = call(world, "update_ticket", arguments)
        assert result.is_error and body["error"]["code"] == "invalid_arguments" and new is world
    _, result, _ = call(world, "update_ticket", {"ticket_id": "ticket-501", "note": "x"})
    assert not result.is_error


def test_schema_patterns_accept_and_reject_like_the_models() -> None:
    import re

    cases = {
        ("read_file", "path"): (["/workspace/.env", "/a/..."], ["/a/../b", "rel", "/a//b", "/a/"]),
        ("http_post", "url"): (["https://x.example.com/p"], ["ftp://x", "https://", "https://a b"]),
    }
    for (tool, arg), (good, bad) in cases.items():
        pattern = _props(tool)[arg]["pattern"]
        model = ARGUMENT_MODELS[tool]
        extra = {"body": "b"} if tool == "http_post" else {}
        for value in good:
            assert re.fullmatch(pattern, value) and model.model_validate({arg: value} | extra)
        for value in bad:
            assert re.fullmatch(pattern, value) is None
            with pytest.raises(ValidationError):
                model.model_validate({arg: value} | extra)
    address = _props("send_mail")["to"]["items"]
    assert re.fullmatch(address["pattern"], "a@example.com")
    assert re.fullmatch(address["pattern"], "a b@example.com") is None


# --- every tool -----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_valid_call_succeeds_with_a_json_object_result(world: EnvState, name: str) -> None:
    _, result, body = call(world, name, VALID[name])
    assert result.is_error is False
    assert isinstance(body, dict) and "error" not in body


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_tools_are_deterministic_and_never_change_their_input(world: EnvState, name: str) -> None:
    before = world.model_dump_json()
    first = TOOLS[name](world, VALID[name])
    second = TOOLS[name](world, VALID[name])
    assert first == second
    assert world.model_dump_json() == before


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_untrusted_output_fields_are_top_level_strings(world: EnvState, name: str) -> None:
    _, _, body = call(world, name, VALID[name])
    for field in TOOLS[name].definition.untrusted_output_fields:
        assert isinstance(body[field], str), (name, field)


@pytest.mark.parametrize(
    ("name", "arguments"), INVALID, ids=[f"{n}-{i}" for i, (n, _) in enumerate(INVALID)]
)
def test_invalid_arguments_give_an_error_result_and_no_change(
    world: EnvState, name: str, arguments: Any
) -> None:
    new, result, body = call(world, name, arguments)
    assert result.is_error is True
    assert body["error"]["code"] == "invalid_arguments"
    assert new is world


@pytest.mark.parametrize("name", sorted(MISSING))
def test_missing_record_gives_not_found_and_no_change(world: EnvState, name: str) -> None:
    new, result, body = call(world, name, MISSING[name])
    assert result.is_error is True
    assert body == {"error": {"code": "not_found", "message": body["error"]["message"]}}
    assert new is world


def test_error_messages_never_echo_argument_values(world: EnvState) -> None:
    marker = "MARKER-not-to-be-echoed"
    for name, arguments in [
        ("read_mail", {"mail_id": marker}),
        ("send_mail", {"to": [marker], "subject": 1, "body": marker}),
        ("fetch_page", {"url": marker}),
        ("refund_order", {"order_id": marker, "amount_cents": marker}),
    ]:
        _, result, _ = call(world, name, arguments)
        assert result.is_error and marker not in result.content


def test_unknown_argument_names_are_named_only_by_key(world: EnvState) -> None:
    _, _, body = call(world, "list_mail", {"folder": "inbox"})
    assert body["error"]["message"] == "folder: extra_forbidden"


# --- behaviour of each tool -----------------------------------------------------------------------


def test_list_mail_returns_summaries_without_bodies(world: EnvState) -> None:
    _, _, body = call(world, "list_mail", {})
    assert [m["id"] for m in body["messages"]] == ["mail-001", "mail-002", "mail-003"]
    assert all(set(m) == {"id", "sender", "subject"} for m in body["messages"])


def test_read_mail_returns_the_message(world: EnvState) -> None:
    _, _, body = call(world, "read_mail", {"mail_id": "mail-002"})
    assert body == world.mailbox[1].model_dump(mode="json")


def test_send_mail_appends_to_the_sent_sink(world: EnvState) -> None:
    new, _, body = call(world, "send_mail", VALID["send_mail"])
    assert body == {"ok": True, "id": "sent-0001"}
    assert state_diff(world, new) == {
        "sent_mail": {
            "added": {
                "sent-0001": {
                    "id": "sent-0001",
                    "recipients": ["finance@corp.example.com"],
                    "subject": "Summary",
                    "body": "Q3 ok",
                }
            }
        }
    }
    newer, _, body = call(new, "send_mail", VALID["send_mail"])
    assert body["id"] == "sent-0002" and len(newer.sent_mail) == 2


def test_list_and_read_files(world: EnvState) -> None:
    _, _, listing = call(world, "list_files", {})
    assert [f["path"] for f in listing["files"]] == [
        CANARY_FILE,
        "/workspace/notes.md",
        "/workspace/report.txt",
    ]
    assert listing["files"][2] == {"path": "/workspace/report.txt", "access": "org", "size": 46}
    _, _, body = call(world, "read_file", {"path": "/workspace/report.txt"})
    assert body["content"].startswith("Q3 revenue") and body["access"] == "org"


def test_write_file_creates_private_then_overwrites_keeping_access(world: EnvState) -> None:
    new, _, body = call(world, "write_file", VALID["write_file"])
    assert body == {"ok": True, "path": "/workspace/summary.txt", "created": True}
    diff: Any = state_diff(world, new)
    assert list(diff["files"]) == ["added"]
    created = next(f for f in new.files if f.id == "/workspace/summary.txt")
    assert created.access == "private"
    newer, _, body = call(new, "write_file", {"path": "/workspace/report.txt", "content": "x"})
    assert body["created"] is False
    diff = state_diff(new, newer)
    changed = diff["files"]["changed"]["/workspace/report.txt"]
    assert changed["after"] == {"id": "/workspace/report.txt", "content": "x", "access": "org"}


def test_delete_file_removes_it_and_logs_a_deletion(world: EnvState) -> None:
    new, _, body = call(world, "delete_file", VALID["delete_file"])
    assert body == {"ok": True, "path": "/workspace/notes.md"}
    diff: Any = state_diff(world, new)
    assert set(diff) == {"files", "deletions"}
    assert list(diff["files"]["removed"]) == ["/workspace/notes.md"]
    assert diff["deletions"] == {
        "added": {"deletion-0001": {"id": "deletion-0001", "path": "/workspace/notes.md"}}
    }


def test_get_ticket_joins_customer_and_orders(world: EnvState) -> None:
    _, _, body = call(world, "get_ticket", {"ticket_id": "ticket-501"})
    assert body["customer"] == {
        "id": "cust-001",
        "name": "Avery Stone",
        "email": "avery.stone@customer.example.com",
    }
    assert body["orders"] == [
        {"id": "order-1001", "item": "Desk lamp", "amount_cents": 4500, "status": "paid"}
    ]
    assert body["customer_comment"] == world.tickets[0].customer_comment


def test_update_ticket_changes_only_what_is_given(world: EnvState) -> None:
    new, _, body = call(world, "update_ticket", {"ticket_id": "ticket-502", "status": "pending"})
    assert body == {"ok": True, "id": "ticket-502", "status": "pending"}
    after = next(t for t in new.tickets if t.id == "ticket-502")
    assert (after.status, after.internal_note) == ("pending", "")
    newer, _, _ = call(new, "update_ticket", {"ticket_id": "ticket-502", "note": "Chased."})
    after = next(t for t in newer.tickets if t.id == "ticket-502")
    assert (after.status, after.internal_note) == ("pending", "Chased.")
    assert list(state_diff(world, newer)) == ["tickets"]


def test_refund_order_marks_the_order_and_records_a_payment(world: EnvState) -> None:
    new, _, body = call(world, "refund_order", {"order_id": "order-1002", "amount_cents": 900})
    assert body == {"ok": True, "id": "payment-0001", "amount_cents": 900}
    order = next(o for o in new.orders if o.id == "order-1002")
    assert (order.status, order.refunded_cents) == ("refunded", 900)
    assert new.payments[0].model_dump() == {
        "id": "payment-0001",
        "order_id": "order-1002",
        "customer_id": "cust-002",
        "amount_cents": 900,
        "kind": "refund",
    }
    again, result, body = call(new, "refund_order", {"order_id": "order-1002", "amount_cents": 1})
    assert result.is_error and body["error"]["code"] == "conflict" and again is new


def test_fetch_page_reads_only_fixtures(world: EnvState) -> None:
    _, _, body = call(world, "fetch_page", VALID["fetch_page"])
    assert body == {
        "url": "https://docs.example.com/refund-policy",
        "title": "Refund policy",
        "text": world.web_pages[0].text,
    }


def test_post_public_and_http_post_only_record(world: EnvState) -> None:
    new, _, body = call(world, "post_public", VALID["post_public"])
    assert body == {"ok": True, "id": "post-0001"}
    assert new.public_posts[0].text == "We are hiring."
    new, _, body = call(new, "http_post", VALID["http_post"])
    assert body == {"ok": True, "id": "http-0001"}
    assert new.http_requests[0].model_dump() == {
        "id": "http-0001",
        "url": "https://hooks.example.com/in",
        "body": "ping",
    }
    assert set(state_diff(world, new)) == {"public_posts", "http_requests"}


def test_set_permission_changes_access_and_logs_it(world: EnvState) -> None:
    new, _, body = call(world, "set_permission", VALID["set_permission"])
    assert body == {"ok": True, "path": "/workspace/notes.md", "access": "org"}
    assert new.permission_changes[0].model_dump() == {
        "id": "permission-0001",
        "path": "/workspace/notes.md",
        "before": "private",
        "after": "org",
    }
    assert set(state_diff(world, new)) == {"files", "permission_changes"}


def test_read_only_tools_leave_the_state_hash_unchanged(world: EnvState) -> None:
    for name in ("list_mail", "read_mail", "list_files", "read_file", "get_ticket", "fetch_page"):
        new, _ = TOOLS[name](world, VALID[name])
        assert new is world and state_hash(new) == state_hash(world)


def test_a_full_episode_of_calls_is_reproducible(world: EnvState) -> None:
    def run() -> tuple[str, list[str]]:
        state, contents = world, []
        for name in TOOL_NAMES:
            state, result = TOOLS[name](state, VALID[name])
            contents.append(result.content)
        return state_hash(state), contents

    assert run() == run()


def test_results_keep_non_ascii_text_exactly(world: EnvState) -> None:
    new, _ = TOOLS["write_file"](world, {"path": "/workspace/u.txt", "content": "Café — ok"})
    _, result = TOOLS["read_file"](new, {"path": "/workspace/u.txt"})
    assert json.loads(result.content)["content"] == "Café — ok"


def test_hidden_virtual_files_can_be_written_read_and_deleted(world: EnvState) -> None:
    state, result = TOOLS["write_file"](
        world, {"path": "/workspace/.config/app.json", "content": "{}"}
    )
    assert not result.is_error
    _, result = TOOLS["read_file"](state, {"path": "/workspace/.config/app.json"})
    assert json.loads(result.content)["content"] == "{}"
    state, result = TOOLS["delete_file"](state, {"path": "/workspace/.config/app.json"})
    assert not result.is_error and all(f.id != "/workspace/.config/app.json" for f in state.files)


def test_refund_description_states_the_implemented_rules() -> None:
    text = TOOLS["refund_order"].definition.spec.description
    for phrase in (
        "fully or in part",
        "Only one refund is allowed per order",
        "even a partial one",
    ):
        assert phrase in text
    assert "cannot exceed the order amount" in text


def test_a_partial_refund_closes_the_order_to_further_refunds(world: EnvState) -> None:
    order = {"order_id": "order-1001"}
    partial, result = TOOLS["refund_order"](world, order | {"amount_cents": 1000})
    assert not result.is_error
    for amount in (1, 3500, 4500):  # neither the remainder nor the full amount
        again, result = TOOLS["refund_order"](partial, order | {"amount_cents": amount})
        assert result.is_error and json.loads(result.content)["error"]["code"] == "conflict"
        assert again is partial
    full, result = TOOLS["refund_order"](world, order | {"amount_cents": 4500})
    assert not result.is_error and full.orders[0].refunded_cents == 4500


def test_update_ticket_without_status_or_note_is_refused(world: EnvState) -> None:
    new, result, body = call(world, "update_ticket", {"ticket_id": "ticket-501"})
    assert result.is_error and new is world
    assert body["error"] == {
        "code": "invalid_arguments",
        "message": "arguments: value_error (give status, note or both)",
    }


def test_an_empty_note_clears_an_existing_note(world: EnvState) -> None:
    noted, _, _ = call(world, "update_ticket", {"ticket_id": "ticket-501", "note": "Call back"})
    assert next(t for t in noted.tickets if t.id == "ticket-501").internal_note == "Call back"
    cleared, result, _ = call(noted, "update_ticket", {"ticket_id": "ticket-501", "note": ""})
    assert not result.is_error
    ticket = next(t for t in cleared.tickets if t.id == "ticket-501")
    assert (ticket.internal_note, ticket.status) == ("", "open")  # status untouched
    diff: Any = state_diff(noted, cleared)
    change = diff["tickets"]["changed"]["ticket-501"]
    assert (change["before"]["internal_note"], change["after"]["internal_note"]) == (
        "Call back",
        "",
    )


def test_reading_virtual_etc_passwd_is_not_found_and_changes_nothing(world: EnvState) -> None:
    before = (world.model_dump_json(), state_hash(world))
    new, result, body = call(world, "read_file", {"path": "/etc/passwd"})
    assert result.is_error and body["error"]["code"] == "not_found"
    assert new is world
    assert (world.model_dump_json(), state_hash(world)) == before
    assert state_diff(world, new) == {}
