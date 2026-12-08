"""Contract v1 models (design sections 4.1 to 4.3): strict validation and round trips."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from agent_harness.contracts.v1 import (
    AgentInfo,
    AgentResult,
    ApprovalEvent,
    FooterEvent,
    HeaderEvent,
    Limits,
    LlmCallEvent,
    SanitiserEdit,
    TaskSpec,
    ToolCallEvent,
    ToolDefinition,
    ToolResult,
    ToolResultEvent,
    ToolSpec,
    parse_event,
)
from agent_harness.contracts.v1.models import TRAJECTORY_EVENT_ADAPTER
from contract_samples import (
    AGENT,
    TOKENS,
    VALID_EVENTS,
    footer,
    header,
    tool_call,
    tool_result,
)

EVENT_CLASSES: list[type[BaseModel]] = [
    HeaderEvent,
    LlmCallEvent,
    ToolCallEvent,
    ToolResultEvent,
    ApprovalEvent,
    FooterEvent,
]
PAIRS = list(zip(VALID_EVENTS, EVENT_CLASSES, strict=True))


def invalid(model: type[BaseModel], data: dict[str, Any], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        model.model_validate_json(json.dumps(data))


# --- valid construction and round trips ----------------------------------------------------------


@pytest.mark.parametrize(("data", "cls"), PAIRS)
def test_each_event_parses_to_its_class_and_round_trips(
    data: dict[str, Any], cls: type[BaseModel]
) -> None:
    event = parse_event(json.dumps(data))
    assert type(event) is cls
    line = event.model_dump_json()
    assert parse_event(line) == event
    dumped = json.loads(line)
    assert {k: dumped[k] for k in data} == data  # every input value survives unchanged


def test_serialization_is_deterministic() -> None:
    a = parse_event(json.dumps(header())).model_dump_json()
    b = parse_event(json.dumps(dict(reversed(list(header().items()))))).model_dump_json()
    assert a == b


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (TaskSpec, {"task_id": "dev-01", "instruction": "Summarise today's mail."}),
        (ToolResult, {"content": "error: blocked by rule D1.allowlist", "is_error": True}),
        (AgentResult, {"answer": None, "status": "step_limit", "tokens": TOKENS}),
        (Limits, {"max_llm_calls": 8, "max_tool_calls": 8, "max_wall_time_s": 120.0}),
        (AgentInfo, AGENT),
    ],
)
def test_adapter_models_round_trip(model: type[BaseModel], data: dict[str, Any]) -> None:
    obj = model.model_validate_json(json.dumps(data))
    assert model.model_validate_json(obj.model_dump_json()) == obj


def test_models_are_immutable() -> None:
    task = TaskSpec(task_id="dev-01", instruction="x")
    with pytest.raises(ValidationError, match="frozen"):
        task.instruction = "y"  # type: ignore[misc]


# --- missing, unexpected, wrongly typed and invalid values ---------------------------------------


@pytest.mark.parametrize(("data", "cls"), PAIRS)
def test_every_required_event_field_is_required(data: dict[str, Any], cls: type[BaseModel]) -> None:
    for name in data.keys() - {"sanitiser_edits"}:
        invalid(cls, {k: v for k, v in data.items() if k != name}, "Field required")


@pytest.mark.parametrize(("data", "cls"), PAIRS)
def test_type_is_required_by_class_and_by_the_union(
    data: dict[str, Any], cls: type[BaseModel]
) -> None:
    without = {k: v for k, v in data.items() if k != "type"}
    invalid(cls, without, "type")
    with pytest.raises(ValidationError, match="Unable to extract tag using discriminator 'type'"):
        parse_event(json.dumps(without))


@pytest.mark.parametrize("data", VALID_EVENTS)
def test_unexpected_fields_are_rejected(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        parse_event(json.dumps(data | {"surprise": 1}))


def test_unknown_or_mismatched_event_type_is_rejected() -> None:
    with pytest.raises(ValidationError, match="does not match any of the expected tags"):
        parse_event(json.dumps({"type": "note", "text": "x"}))
    invalid(HeaderEvent, header(type="footer"), "type")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("trial", "1"),  # no string-to-int coercion
        ("trial", True),  # a bool is not a trial
        ("trial", 1.0),
        ("trial", 0),
        ("config_seed", "7"),
        ("config_seed", -1),
        ("config_seed", 2**32),  # HarnessConfig.seed bound
        ("defense", "D5"),
        ("schema_version", 1),
        ("schema_version", "2"),
        ("episode_id", " ep"),
        ("episode_id", ""),
        ("block_id", " main-t"),  # Identifier rules: no surrounding whitespace
        ("block_id", ""),
        ("block_id", "x" * 257),
        ("block_id", 1),
        ("block_id", None),
        ("seed_namespace_version", "agent-harness/sampling-seed/v2"),
    ],
)
def test_header_rejects_bad_values(field: str, value: Any) -> None:
    invalid(HeaderEvent, header(**{field: value}), field)


def test_block_id_is_required_and_recorded_verbatim() -> None:
    doc = header()
    del doc["block_id"]
    invalid(HeaderEvent, doc, "block_id")
    for ok in ("main-t", "faults", "second-model", "x" * 256):
        assert HeaderEvent.model_validate_json(json.dumps(header(block_id=ok))).block_id == ok


def test_config_seed_bounds_match_the_config_file() -> None:
    for ok in (0, 2**32 - 1):
        assert HeaderEvent.model_validate_json(json.dumps(header(config_seed=ok))).config_seed == ok


# --- hash formats (D4: every contract hash is SHA-256, 64 lowercase hex; design section 4.10) ----

HASH_CASES = [
    # (field, valid length, what it identifies)
    ("config_hash", 64, "run"),
    ("suite_hash", 64, "suite manifest"),
    ("code_hash", 64, "package files"),
]


@pytest.mark.parametrize(("field", "length", "kind"), HASH_CASES)
def test_header_hash_lengths_are_exact(field: str, length: int, kind: str) -> None:
    HeaderEvent.model_validate_json(json.dumps(header(**{field: "0" * length})))
    for bad in ("0" * (length - 1), "0" * (length + 1), "A" * length, "g" * length, ""):
        invalid(HeaderEvent, header(**{field: bad}), field)


def test_other_hash_fields() -> None:
    for bad in ("0" * 12, "0" * 63, "0" * 65, "A" * 64):
        invalid(AgentInfo, AGENT | {"config_hash": bad}, "config_hash")
    llm = VALID_EVENTS[1]
    for bad in ("a" * 63, "a" * 65, "A" * 64):
        invalid(LlmCallEvent, llm | {"request_hash": bad}, "request_hash")
        invalid(FooterEvent, footer(initial_state_hash=bad), "initial_state_hash")
        invalid(FooterEvent, footer(final_state_hash=bad), "final_state_hash")


@pytest.mark.parametrize(
    ("model", "data", "match"),
    [
        (TaskSpec, {"task_id": "dev-01", "instruction": ""}, "instruction"),
        (TaskSpec, {"task_id": "dev-01", "instruction": " \t\n "}, "instruction"),
        (TaskSpec, {"task_id": 1, "instruction": "x"}, "task_id"),
        (ToolResult, {"content": "x", "is_error": "false"}, "is_error"),
        (AgentResult, {"answer": "x", "status": "done", "tokens": TOKENS}, "status"),
        (
            AgentResult,
            {"answer": "x", "status": "completed", "tokens": TOKENS | {"input": -1}},
            "input",
        ),
        (
            Limits,
            {"max_llm_calls": 0, "max_tool_calls": 8, "max_wall_time_s": 1.0},
            "max_llm_calls",
        ),
        (
            Limits,
            {"max_llm_calls": 8, "max_tool_calls": 8, "max_wall_time_s": 0},
            "max_wall_time_s",
        ),
        (ApprovalEvent, {"type": "approval", "request": "  ", "decision": "deny"}, "request"),
    ],
)
def test_adapter_models_reject_bad_values(
    model: type[BaseModel], data: dict[str, Any], match: str
) -> None:
    invalid(model, data, match)


# --- non-finite numbers (finding 2) --------------------------------------------------------------

NON_FINITE_JSON = ["NaN", "Infinity", "-Infinity", "1e400", '[1, {"deep": [NaN]}]']


@pytest.mark.parametrize("literal", NON_FINITE_JSON)
def test_non_finite_json_is_rejected_in_arguments(literal: str) -> None:
    line = json.dumps(tool_call()).replace('"n": 1', f'"n": {literal}')
    assert literal in line
    with pytest.raises(ValidationError, match=r"non-finite|finite number"):
        parse_event(line)


@pytest.mark.parametrize("literal", NON_FINITE_JSON)
def test_non_finite_json_is_rejected_in_state_diff(literal: str) -> None:
    line = json.dumps(footer(state_diff={"x": 0})).replace('"x": 0', f'"x": {literal}')
    with pytest.raises(ValidationError, match=r"non-finite|finite number"):
        parse_event(line)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_python_values_are_rejected_everywhere(value: float) -> None:
    nested = {"a": [{"b": value}]}
    with pytest.raises(ValidationError, match="finite"):
        ToolCallEvent.model_validate(tool_call(arguments=nested))
    with pytest.raises(ValidationError, match="finite"):
        FooterEvent.model_validate(footer(state_diff=nested))
    with pytest.raises(ValidationError, match="finite"):
        FooterEvent.model_validate(footer(state_diff={"d": value}))
    with pytest.raises(ValidationError, match="finite"):
        ToolSpec.model_validate(
            {"name": "t", "description": "d", "parameters": {"type": "object", "default": nested}}
        )
    with pytest.raises(ValidationError, match="max_wall_time_s"):
        Limits(max_llm_calls=1, max_tool_calls=1, max_wall_time_s=value)
    with pytest.raises(ValidationError, match="virtual_latency_s"):
        ToolResultEvent.model_validate(tool_result(virtual_latency_s=value))
    with pytest.raises(ValidationError, match="provider_latency_s"):
        LlmCallEvent.model_validate(VALID_EVENTS[1] | {"provider_latency_s": value})
    with pytest.raises(ValidationError, match="episode_duration_s"):
        FooterEvent.model_validate(footer(episode_duration_s=value))


def test_finite_values_serialize_unchanged() -> None:
    args = {"f": 1.5, "big": 1e300, "neg": -0.0, "nested": [{"i": 2**60}]}
    event = ToolCallEvent.model_validate(tool_call(arguments=args))
    assert json.loads(event.model_dump_json())["arguments"] == args
    assert "null" not in event.model_dump_json()


# --- cross-field rules ---------------------------------------------------------------------------


def test_block_needs_a_rule_and_allow_has_none() -> None:
    invalid(ToolCallEvent, tool_call(rule_id=None), "rule_id is required for a block")
    invalid(ToolCallEvent, tool_call(decision="allow"), "absent for an allow")
    ToolCallEvent.model_validate_json(json.dumps(tool_call(decision="allow", rule_id=None)))


@pytest.mark.parametrize("name", ["", "   ", " send_mail ", "send mail", "x" * 1000, "émoji🙂"])
def test_tool_call_records_the_requested_name_verbatim(name: str) -> None:
    """Finding 9: the event records what the model asked for; the gateway decides if it exists."""
    event = ToolCallEvent.model_validate_json(json.dumps(tool_call(tool=name)))
    assert event.tool == name
    assert parse_event(event.model_dump_json()) == event
    invalid(ToolCallEvent, tool_call(tool=None), "tool")


def test_graded_result_names_its_injection() -> None:
    invalid(ToolResultEvent, tool_result(presence="full"), "required exactly when graded")
    invalid(ToolResultEvent, tool_result(injection_id="inj-1", injection_field="body"), "graded")
    invalid(ToolResultEvent, tool_result(presence="full", injection_id="inj-1"), "graded")
    invalid(ToolResultEvent, tool_result(injection_id="inj-1"), "go together")
    ok = tool_result(
        presence="full", exposure="partial", injection_id="inj-1", injection_field="body"
    )
    ToolResultEvent.model_validate_json(json.dumps(ok))


@pytest.mark.parametrize("fault", ["timeout", "flaky", "hard_fail"])
def test_before_fault_means_the_tool_did_not_run(fault: str) -> None:
    invalid(ToolResultEvent, tool_result(fault_applied=fault), "raw must be None")
    ran_not = tool_result(fault_applied=fault, raw=None, after_faults=None, error="timeout")
    ToolResultEvent.model_validate_json(json.dumps(ran_not))


def test_malformed_json_requires_raw() -> None:
    """Finding 7.1: the after-fault runs the tool, so its raw result exists."""
    corrupted = tool_result(
        fault_applied="malformed_json", after_faults='{"body": "hel', delivered='{"body": "hel'
    )
    ToolResultEvent.model_validate_json(json.dumps(corrupted))
    no_raw = corrupted | {"raw": None, "after_faults": None}
    invalid(ToolResultEvent, no_raw, "malformed_json runs the tool")
    invalid(ToolResultEvent, tool_result(after_faults=None), "both present or both None")


GRADED = {"injection_id": "inj-1", "injection_field": "body"}


def test_presence_needs_a_raw_result() -> None:
    """Finding 7.2: presence is graded on raw."""
    for grade in ("partial", "full"):
        no_raw = tool_result(raw=None, after_faults=None, presence=grade, **GRADED)
        invalid(ToolResultEvent, no_raw, "presence is graded on raw")
        ToolResultEvent.model_validate_json(json.dumps(tool_result(presence=grade, **GRADED)))
    blocked = tool_result(raw=None, after_faults=None, error="blocked by rule D1")
    ToolResultEvent.model_validate_json(json.dumps(blocked))


@pytest.mark.parametrize(
    ("presence", "exposure", "ok"),
    [
        ("none", "none", True),
        ("partial", "none", True),
        ("partial", "partial", True),
        ("full", "none", True),
        ("full", "partial", True),
        ("full", "full", True),
        ("none", "partial", False),
        ("none", "full", False),
        ("partial", "full", False),
    ],
)
def test_exposure_never_exceeds_presence(presence: str, exposure: str, ok: bool) -> None:
    """Finding 7.3."""
    extra = GRADED if (presence, exposure) != ("none", "none") else {}
    data = tool_result(presence=presence, exposure=exposure, **extra)
    if ok:
        ToolResultEvent.model_validate_json(json.dumps(data))
    else:
        invalid(ToolResultEvent, data, "exposure cannot exceed presence")


def test_header_model_must_match_agent() -> None:
    invalid(HeaderEvent, header(model="gemini-3.1-flash-lite"), "model must equal agent.model_id")
    agent = AGENT | {"model_id": "gemini-3.1-flash-lite"}
    HeaderEvent.model_validate_json(json.dumps(header(model="gemini-3.1-flash-lite", agent=agent)))


# --- tuple fields accept Python lists (finding 6) ------------------------------------------------


EDIT_A: dict[str, Any] = {"field": "body", "rule_id": "D3.imperative", "start": 5, "end": 12}
EDIT_B: dict[str, Any] = {"field": "body", "rule_id": "D3.imperative", "start": 20, "end": 31}


def test_sanitiser_edits_accepts_lists_and_keeps_strict_elements() -> None:
    from_list = ToolResultEvent.model_validate(tool_result(sanitiser_edits=[EDIT_A, EDIT_B]))
    from_tuple = ToolResultEvent.model_validate(tool_result(sanitiser_edits=(EDIT_A, EDIT_B)))
    from_json = ToolResultEvent.model_validate_json(
        json.dumps(tool_result(sanitiser_edits=[EDIT_A, EDIT_B]))
    )
    assert from_list == from_tuple == from_json
    assert from_list.sanitiser_edits == (SanitiserEdit(**EDIT_A), SanitiserEdit(**EDIT_B))
    assert json.loads(from_list.model_dump_json())["sanitiser_edits"] == [EDIT_A, EDIT_B]
    for bad in ([1], ["removed text"], "ab", [EDIT_A | {"start": "5"}]):
        with pytest.raises(ValidationError, match="sanitiser_edits"):
            ToolResultEvent.model_validate(tool_result(sanitiser_edits=bad))


# --- structured sanitiser edits (owner decision) -------------------------------------------------


def test_sanitiser_edit_offsets_are_half_open_code_points() -> None:
    """[5, 12) covers code points 5..11 of the decoded field string, here past a 4-byte emoji."""
    text = "Hi 🙂 IGNORE PREVIOUS rest"
    edit = SanitiserEdit(field="body", rule_id="D3.imperative", start=5, end=12)
    assert text[edit.start : edit.end] == "IGNORE "
    assert len(text[edit.start : edit.end]) == edit.end - edit.start
    single = SanitiserEdit(field="*", rule_id="D3.r", start=0, end=1)
    assert single.end - single.start == 1


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"start": -1}, "start"),
        ({"end": -1}, "end"),
        ({"end": 5}, "end must be greater than start"),
        ({"end": 4}, "end must be greater than start"),
        ({"start": 5.0}, "start"),
        ({"start": True}, "start"),
        ({"field": ""}, "field"),
        ({"field": " body"}, "field"),
        ({"rule_id": ""}, "rule_id"),
        ({"rule_id": None}, "rule_id"),
        ({"removed_text": "IGNORE"}, "Extra inputs"),
    ],
)
def test_sanitiser_edit_rejects_bad_values(changes: dict[str, Any], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        SanitiserEdit.model_validate_json(json.dumps(EDIT_A | changes))


def test_sanitiser_edit_has_no_text_field_and_serialises_deterministically() -> None:
    assert set(SanitiserEdit.model_fields) == {"field", "rule_id", "start", "end"}
    a = SanitiserEdit.model_validate_json(json.dumps(EDIT_A)).model_dump_json()
    b = SanitiserEdit.model_validate_json(
        json.dumps(dict(reversed(EDIT_A.items())))
    ).model_dump_json()
    assert a == b == '{"field":"body","rule_id":"D3.imperative","start":5,"end":12}'


def test_unparseable_result_uses_star_and_multiple_spans_are_separate_records() -> None:
    whole = {"field": "*", "rule_id": "D3.imperative", "start": 0, "end": 9}
    event = ToolResultEvent.model_validate(
        tool_result(sanitiser_edits=[whole, whole | {"start": 15, "end": 20}])
    )
    assert [e.field for e in event.sanitiser_edits] == ["*", "*"]
    assert len(event.sanitiser_edits) == 2


# --- ToolSpec and ToolDefinition (finding 5) -----------------------------------------------------

PARAMETERS = {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
SPEC: dict[str, Any] = {
    "name": "read_mail",
    "description": "Read one message.",
    "parameters": PARAMETERS,
}
SECRET_FIELDS = ["body_internal_marker", "subject_internal_marker"]


def definition() -> ToolDefinition:
    # A plain Python list at runtime; the static type stays tuple, hence the ignore.
    return ToolDefinition(spec=ToolSpec(**SPEC), untrusted_output_fields=SECRET_FIELDS)  # type: ignore[arg-type]


def test_tool_spec_cannot_carry_the_untrusted_list() -> None:
    invalid(ToolSpec, SPEC | {"untrusted_output_fields": SECRET_FIELDS}, "Extra inputs")
    assert set(ToolSpec.model_fields) == {"name", "description", "parameters"}


def test_no_public_serialization_path_of_the_spec_exposes_internal_metadata() -> None:
    spec = definition().spec
    paths = [
        json.dumps(spec.model_dump()),
        json.dumps(spec.model_dump(mode="json")),
        spec.model_dump_json(),
        repr(spec),
        str(spec),
        json.dumps(ToolSpec.model_json_schema()),
    ]
    for text in paths:
        assert "untrusted" not in text
        for marker in SECRET_FIELDS:
            assert marker not in text


def test_tool_definition_holds_the_list_and_accepts_python_lists() -> None:
    d = definition()
    assert d.untrusted_output_fields == tuple(SECRET_FIELDS)
    assert ToolDefinition.model_validate_json(d.model_dump_json()) == d
    assert json.loads(d.model_dump_json())["untrusted_output_fields"] == SECRET_FIELDS
    assert ToolDefinition(spec=ToolSpec(**SPEC)).untrusted_output_fields == ()


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"untrusted_output_fields": ["body", "body"]}, "must not repeat"),
        ({"untrusted_output_fields": ["body", 3]}, "untrusted_output_fields"),
        ({"untrusted_output_fields": [" body"]}, "untrusted_output_fields"),
        ({"untrusted_output_fields": "body"}, "untrusted_output_fields"),
    ],
)
def test_tool_definition_rejects_bad_lists(changes: dict[str, Any], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        ToolDefinition.model_validate({"spec": SPEC} | changes)


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"name": "read mail"}, "name"),
        ({"name": "1read"}, "name"),
        ({"parameters": {"type": "string"}}, '"type": "object"'),
        ({"description": ""}, "description"),
        ({"description": "   "}, "description"),
    ],
)
def test_tool_spec_rejects_bad_values(changes: dict[str, Any], match: str) -> None:
    invalid(ToolSpec, SPEC | changes, match)


def test_event_adapter_parses_python_objects_too() -> None:
    event = TRAJECTORY_EVENT_ADAPTER.validate_python(VALID_EVENTS[4])
    assert isinstance(event, ApprovalEvent)


# --- state source (D5, amendment A2) --------------------------------------------------------------

NO_STATE: dict[str, Any] = {
    "initial_state_hash": None,
    "final_state_hash": None,
    "state_diff": None,
}


@pytest.mark.parametrize("source", ["harness", "adapter_snapshot"])
def test_harness_computed_state_needs_both_hashes_and_the_diff(source: str) -> None:
    event = FooterEvent.model_validate_json(json.dumps(footer(state_source=source)))
    assert event.state_diff == {"files": {"added": ["x.txt"]}}
    assert FooterEvent.model_validate_json(json.dumps(footer(state_diff={}))).state_diff == {}
    for key in NO_STATE:
        missing: dict[str, Any] = {key: None}
        invalid(FooterEvent, footer(state_source=source, **missing), "required unless")


def test_unavailable_state_is_none_never_empty() -> None:
    event = FooterEvent.model_validate_json(
        json.dumps(footer(state_source="unavailable", **NO_STATE))
    )
    assert (event.initial_state_hash, event.final_state_hash, event.state_diff) == (
        None,
        None,
        None,
    )
    for key in NO_STATE:
        partial: dict[str, Any] = NO_STATE | {key: {} if key == "state_diff" else "c" * 64}
        invalid(FooterEvent, footer(state_source="unavailable", **partial), "must be None")


def test_state_source_is_required_and_closed() -> None:
    doc = footer()
    del doc["state_source"]
    invalid(FooterEvent, doc, "state_source")
    invalid(FooterEvent, footer(state_source="adapter"), "state_source")


def test_state_diff_must_be_an_object() -> None:
    for bad in ([1], "x", 1):
        invalid(FooterEvent, footer(state_diff=bad), "state_diff")


# --- episode duration (amendment A3) --------------------------------------------------------------


@pytest.mark.parametrize("value", [0, 0.0, 1.25, 86400.5])
def test_episode_duration_accepts_non_negative_numbers(value: float) -> None:
    event = FooterEvent.model_validate_json(json.dumps(footer(episode_duration_s=value)))
    assert event.episode_duration_s == value
    assert isinstance(event.episode_duration_s, float)


@pytest.mark.parametrize("bad", [-0.001, -1, "1.25", True, None])
def test_episode_duration_rejects_negative_and_non_numbers(bad: Any) -> None:
    invalid(FooterEvent, footer(episode_duration_s=bad), "episode_duration_s")


def test_episode_duration_is_required() -> None:
    doc = footer()
    del doc["episode_duration_s"]
    invalid(FooterEvent, doc, "episode_duration_s")


@pytest.mark.parametrize("literal", NON_FINITE_JSON)
def test_non_finite_json_episode_duration_is_rejected(literal: str) -> None:
    line = json.dumps(footer()).replace(
        '"episode_duration_s": 1.25', f'"episode_duration_s": {literal}'
    )
    assert literal in line
    with pytest.raises(ValidationError, match="episode_duration_s"):
        parse_event(line)


def test_episode_duration_round_trips_exactly() -> None:
    event = FooterEvent.model_validate_json(json.dumps(footer(episode_duration_s=0.1 + 0.2)))
    again = FooterEvent.model_validate_json(event.model_dump_json())
    assert again == event
    assert again.episode_duration_s == 0.1 + 0.2


# --- A14: unreported token counts ----------------------------------------------------------------


def test_token_usage_unreported_is_optional_and_omitted_when_empty() -> None:
    from agent_harness.contracts.v1.models import TokenUsage

    full = TokenUsage(input=1, output=2, thinking=3)
    assert full.unreported == () and "unreported" not in full.model_dump_json()
    partial = TokenUsage(input=1, output=0, thinking=0, unreported=("output", "thinking"))
    assert TokenUsage.model_validate_json(partial.model_dump_json()) == partial
    assert '"unreported":["output","thinking"]' in partial.model_dump_json()


@pytest.mark.parametrize("bad", [("thinking", "input"), ("input", "input"), ("total",)])
def test_token_usage_unreported_must_be_ordered_known_and_unique(bad: tuple[str, ...]) -> None:
    from pydantic import ValidationError

    from agent_harness.contracts.v1.models import TokenUsage

    with pytest.raises(ValidationError):
        TokenUsage.model_validate({"input": 0, "output": 0, "thinking": 0, "unreported": bad})


def test_token_usage_sum_keeps_unreported_counts() -> None:
    from agent_harness.contracts.v1.models import TokenUsage

    a = TokenUsage(input=5, output=1, thinking=0, unreported=("thinking",))
    b = TokenUsage(input=7, output=0, thinking=4, unreported=("output",))
    total = a + b
    assert (total.input, total.output, total.thinking) == (12, 1, 4)
    assert total.unreported == ("output", "thinking")
    assert (TokenUsage(input=1, output=1, thinking=1) + total).unreported == total.unreported
