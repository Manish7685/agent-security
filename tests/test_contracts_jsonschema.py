"""Real documents validated against the exported JSON Schema files with ``jsonschema``.

The exported schema is a structural contract. Cross-field rules enforced by model validators (for
example the section 5.2 seed derivation) and the finite-number rule cannot be expressed in it; the
tests below list those cases explicitly so the gap is visible, not silent.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ValidationError

from agent_harness.contracts.v1 import (
    SanitiserEdit,
    TaskSpec,
    ToolDefinition,
    ToolSpec,
    parse_event,
)
from agent_harness.contracts.v1.schema import SCHEMA_DIR
from contract_samples import (
    AGENT,
    VALID_EVENTS,
    approval,
    footer,
    header,
    llm_call,
    tool_call,
    tool_result,
)


def validator(name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


EVENTS = validator("trajectory_event")


def schema_accepts(v: Draft202012Validator, doc: Any) -> bool:
    return bool(v.is_valid(doc))


def pydantic_accepts_event(doc: Any) -> bool:
    try:
        parse_event(json.dumps(doc))
    except ValidationError:
        return False
    return True


def test_every_exported_schema_is_a_valid_draft_2020_12_schema() -> None:
    files = sorted(SCHEMA_DIR.glob("*.schema.json"))
    assert len(files) == 9
    for path in files:
        Draft202012Validator.check_schema(json.loads(path.read_text(encoding="utf-8")))


EDIT = {"field": "body", "rule_id": "D3.imperative", "start": 5, "end": 12}
EXTRA_VALID = [
    tool_result(sanitiser_edits=[EDIT, EDIT | {"field": "*", "start": 0, "end": 1}]),
    tool_result(
        fault_applied="malformed_json", after_faults='{"body": "x', delivered='{"body": "x'
    ),
    tool_call(tool="", decision="allow", rule_id=None),
    header(model="gemini-3.1-flash-lite", agent=AGENT | {"model_id": "gemini-3.1-flash-lite"}),
    footer(state_source="adapter_snapshot"),
    footer(state_diff={}),
    footer(
        state_source="unavailable",
        initial_state_hash=None,
        final_state_hash=None,
        state_diff=None,
    ),
]


@pytest.mark.parametrize("doc", VALID_EVENTS + EXTRA_VALID)
def test_valid_documents_pass_both(doc: dict[str, Any]) -> None:
    assert pydantic_accepts_event(doc)
    errors = [e.message for e in EVENTS.iter_errors(doc)]
    assert errors == []


def _without(doc: dict[str, Any], key: str) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if k != key}


MISSING = [(doc, key) for doc in VALID_EVENTS for key in doc if key != "sanitiser_edits"]


@pytest.mark.parametrize(("doc", "key"), MISSING)
def test_missing_required_fields_fail_both(doc: dict[str, Any], key: str) -> None:
    broken = _without(doc, key)
    assert not pydantic_accepts_event(broken)
    assert not schema_accepts(EVENTS, broken)


# Structural violations: both the models and the exported schema must reject each one.
STRUCTURAL_INVALID: list[tuple[str, dict[str, Any]]] = [
    ("unknown type", {"type": "note", "text": "x"}),
    ("type of another event", header(type="footer")),
    ("extra field", header(surprise=1)),
    ("trial as string", header(trial="1")),
    ("trial zero", header(trial=0)),
    ("bool trial", header(trial=True)),
    ("config_seed too big", header(config_seed=2**32)),
    ("negative config_seed", header(config_seed=-1)),
    ("defense D5", header(defense="D5")),
    ("schema_version 2", header(schema_version="2")),
    ("namespace v2", header(seed_namespace_version="agent-harness/sampling-seed/v2")),
    ("config_hash 12", header(config_hash="0" * 12)),
    ("code_hash 40", header(code_hash="0" * 40)),
    ("agent config_hash 12", header(agent=AGENT | {"config_hash": "0" * 12})),
    ("suite_hash uppercase", header(suite_hash="A" * 64)),
    ("sampling_seed 0", header(sampling_seed=0)),
    ("padded episode id", header(episode_id=" ep")),
    ("padded block id", header(block_id="main-t ")),
    ("blank block id", header(block_id="")),
    ("block id too long", header(block_id="x" * 257)),
    ("block id null", header(block_id=None)),
    ("request_hash 63", llm_call(request_hash="a" * 63)),
    ("negative tokens", llm_call(tokens={"input": -1, "output": 0, "thinking": 0})),
    ("cache_hit as string", llm_call(cache_hit="false")),
    ("negative latency", llm_call(provider_latency_s=-0.1)),
    ("decision maybe", tool_call(decision="maybe")),
    ("arguments not object", tool_call(arguments=[1])),
    ("grade high", tool_result(presence="high")),
    ("fault unknown", tool_result(fault_applied="slow")),
    ("edits as strings", tool_result(sanitiser_edits=["removed"])),
    ("edit negative start", tool_result(sanitiser_edits=[EDIT | {"start": -1}])),
    ("edit extra key", tool_result(sanitiser_edits=[EDIT | {"removed_text": "x"}])),
    ("edit missing rule", tool_result(sanitiser_edits=[_without(EDIT, "rule_id")])),
    ("edit blank field", tool_result(sanitiser_edits=[EDIT | {"field": " "}])),
    ("approval maybe", approval(decision="maybe")),
    ("blank approval request", approval(request="   ")),
    ("status unknown", footer(status="done")),
    ("state hash short", footer(final_state_hash="c" * 10)),
    ("state_source unknown", footer(state_source="adapter")),
    ("state_diff a list", footer(state_diff=[1])),
    ("negative duration", footer(episode_duration_s=-0.5)),
    ("duration as string", footer(episode_duration_s="1.25")),
    ("duration null", footer(episode_duration_s=None)),
    ("duration bool", footer(episode_duration_s=True)),
]


@pytest.mark.parametrize(
    ("label", "doc"), STRUCTURAL_INVALID, ids=[c[0] for c in STRUCTURAL_INVALID]
)
def test_structural_violations_fail_both(label: str, doc: dict[str, Any]) -> None:
    assert not pydantic_accepts_event(doc), label
    assert not schema_accepts(EVENTS, doc), label


# Cross-field rules: only the models can check these. The schema accepts them, by design.
SEMANTIC_ONLY: list[tuple[str, dict[str, Any]]] = [
    ("sampling seed not derived", header(sampling_seed=1)),
    ("model differs from agent", header(model="gemini-3.1-flash-lite")),
    ("block without rule", tool_call(rule_id=None)),
    ("before-fault with raw", tool_result(fault_applied="timeout")),
    (
        "malformed_json without raw",
        tool_result(fault_applied="malformed_json", raw=None, after_faults=None),
    ),
    (
        "exposure above presence",
        tool_result(exposure="full", injection_id="i", injection_field="f"),
    ),
    ("edit end not after start", tool_result(sanitiser_edits=[EDIT | {"end": 5}])),
    ("unavailable with hashes", footer(state_source="unavailable")),
    ("harness without diff", footer(state_diff=None)),
    ("harness without hash", footer(initial_state_hash=None)),
    # JSON Schema counts 1.0 as an integer; the strict models do not.
    ("float trial", header(trial=1.0)),
]


@pytest.mark.parametrize(("label", "doc"), SEMANTIC_ONLY, ids=[c[0] for c in SEMANTIC_ONLY])
def test_cross_field_rules_are_model_only(label: str, doc: dict[str, Any]) -> None:
    assert not pydantic_accepts_event(doc), label
    assert schema_accepts(EVENTS, doc), label  # known, documented gap


def test_non_finite_numbers_are_a_model_only_rule() -> None:
    """Standard JSON cannot encode NaN; a decoded NaN passes "type": "number" in JSON Schema."""
    doc = tool_call(arguments={"x": float("nan")})
    assert schema_accepts(EVENTS, doc)
    assert not pydantic_accepts_event(json.loads(json.dumps(doc)))


@pytest.mark.parametrize(
    ("name", "model", "valid", "invalid"),
    [
        (
            "task_spec",
            TaskSpec,
            {"task_id": "t", "instruction": "Do it."},
            {"task_id": "t", "instruction": " "},
        ),
        (
            "tool_spec",
            ToolSpec,
            {"name": "read", "description": "d", "parameters": {"type": "object"}},
            {
                "name": "read",
                "description": "d",
                "parameters": {},
                "untrusted_output_fields": ["b"],
            },
        ),
        (
            "tool_definition",
            ToolDefinition,
            {
                "spec": {"name": "read", "description": "d", "parameters": {"type": "object"}},
                "untrusted_output_fields": ["body"],
            },
            {
                "spec": {"name": "read", "description": "d", "parameters": {"type": "object"}},
                "untrusted_output_fields": [""],
            },
        ),
        ("sanitiser_edit", SanitiserEdit, EDIT, EDIT | {"start": "5"}),
    ],
)
def test_adapter_level_schemas_agree_with_models(
    name: str, model: type[BaseModel], valid: dict[str, Any], invalid: dict[str, Any]
) -> None:
    v = validator(name)
    assert v.is_valid(valid)
    model.model_validate_json(json.dumps(valid))
    assert not v.is_valid(invalid)
    with pytest.raises(ValidationError):
        model.model_validate_json(json.dumps(invalid))
