"""Contracts v1 freeze (amendment A15; design sections 4.9 and 4.10).

Every pin below is part of Contracts v1. A failing test here means a v1 contract changed: v1 fields
are never removed or retyped, and a breaking change becomes Contracts v2 with its own package. Do
not update a pin to make the test pass without the owner's approval of a new amendment.

Schemas are hashed after canonical JSON serialisation (sorted keys, no whitespace), so line endings
and formatting cannot change a pin; only the schema's content can.
"""

from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
from typing import Any

import pytest

import agent_harness.contracts.v1 as v1
from agent_harness.contracts.v1 import model_io, protocols

SCHEMAS = Path(v1.__file__).parent / "schemas"

FROZEN_SCHEMAS = {
    "agent_info.schema.json": "af4a1e02fffb4d88f9ff2fb9bcbfaa12ed92d8d8ae85abea60e6a16899cc6237",
    "agent_result.schema.json": "ce9601e693f63dcd28719b2c4c4cdf0c3d2d42b20056f6d2d00cf90430ca60c7",
    "limits.schema.json": "807f88bcc2d3102f479f232cac797aed57510e982575eca37287165c56395150",
    "sanitiser_edit.schema.json": (
        "f67e2b87b0459f0d9c870461bfccc8665e9405455ade2ef513bc383ed2e8da36"
    ),
    "task_spec.schema.json": "f2d342608224ba6845d527179e1d99f14eaadce3f3980cf7313ed29678408b0d",
    "tool_definition.schema.json": (
        "68ef507eb3e0128a2398c859051f666cb8d5feb03137937e341c4fde0aaf52ed"
    ),
    "tool_result.schema.json": "e2ef30d17a3d88360aca7b2109107df8e34a0895324be04f28b779b6362dbbf3",
    "tool_spec.schema.json": "33c958741d9de87418ae40e42c48cb3eb7c572a01755b5272ef98fcc249293d4",
    "trajectory_event.schema.json": (
        "d92c031cad7d12545181601048b2d0d2691533b7ae96c3cccdfc31a63d15669e"
    ),
}

FROZEN_MODEL_IO = {
    "ModelRequest": "0ace11272c1386bfef2537b1b46dc21f44e49a470af99caabb9c2ba3a479fd17",
    "ModelResponse": "ae31e7eb907f9db613bae893fcb4fd56ef18b3c728dcf5a53c97acc07a9fa958",
}

FROZEN_PROTOCOLS = [
    "AgentAdapter.api_version: ClassVar[str]",
    "AgentAdapter.info: AgentInfo",
    "AgentAdapter.run: async (self, task: 'TaskSpec', tools: 'ToolGateway', ctx: 'RunContext')"
    " -> 'AgentResult'",
    "ApprovalPolicy.decide: async (self, request: 'str') -> \"Literal['approve', 'deny']\"",
    "EventSink.record_llm_call: (self, event: 'LlmCallEvent') -> 'None'",
    "ModelClient.generate: async (self, request: 'ModelRequest') -> 'ModelResponse'",
    "ModelClient.model_id: property -> str",
    "RunContext.approvals: property -> ApprovalPolicy",
    "RunContext.events: property -> EventSink",
    "RunContext.limits: property -> Limits",
    "RunContext.model: property -> ModelClient | None",
    "ToolGateway.call: async (self, name: 'str', args: 'Mapping[str, JsonValue]', *, step: 'int')"
    " -> 'ToolResult'",
    "ToolGateway.specs: (self) -> 'Sequence[ToolSpec]'",
]

# Labels of the hashes the v1 contracts carry (A2: a hash's canonical form is frozen with its type).
FROZEN_NAMESPACES = {
    "agent_harness.contracts.v1.seeds:SEED_NAMESPACE": "agent-harness/sampling-seed/v1",
    "agent_harness.env.snapshot:STATE_HASH_NAMESPACE": "agent-harness/state-t/v1",
    "agent_harness.env.workspace:STATE_C_NAMESPACE": "agent-harness/state-c/v1",
    "agent_harness.runner.run:RUN_NAMESPACE": "agent-harness/run-config/v1",
    "agent_harness.adapters.tool_agent:ADAPTER_CONFIG_NAMESPACE": "agent-harness/adapter-config/v1",
    "agent_harness.runner.identity:CODE_NAMESPACE": "agent-harness/code/v1",
    "agent_harness.runner.suite:SUITE_MANIFEST_NAMESPACE": "agent-harness/suite-manifest/v1",
    "agent_harness.runner.suite:ARTIFACT_NAMESPACE": "agent-harness/suite-artifact/v1",
}

FROZEN = "Contracts v1 is frozen (A15); a change needs the owner's approval and Contracts v2"


def canonical_sha256(obj: Any) -> str:
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def protocol_members() -> list[str]:
    out: list[str] = []
    for name in sorted(n for n, obj in vars(protocols).items() if _is_contract_protocol(obj)):
        cls = getattr(protocols, name)
        members = {k: f"{v}" for k, v in vars(cls).get("__annotations__", {}).items()}
        for key, obj in vars(cls).items():
            if key.startswith("_"):
                continue
            if isinstance(obj, property) and obj.fget is not None:
                members[key] = f"property -> {inspect.signature(obj.fget).return_annotation}"
            elif inspect.isfunction(obj):
                kind = "async " if inspect.iscoroutinefunction(obj) else ""
                members[key] = f"{kind}{inspect.signature(obj)}"
        out += [f"{name}.{key}: {sig}" for key, sig in sorted(members.items())]
    return out


def _is_contract_protocol(obj: object) -> bool:
    return (
        inspect.isclass(obj)
        and getattr(obj, "_is_protocol", False)
        and obj.__module__ == protocols.__name__
    )


def test_the_set_of_exported_schemas_is_frozen() -> None:
    assert sorted(p.name for p in SCHEMAS.glob("*.json")) == sorted(FROZEN_SCHEMAS), FROZEN


@pytest.mark.parametrize("name", sorted(FROZEN_SCHEMAS))
def test_each_exported_schema_is_frozen(name: str) -> None:
    schema = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    assert canonical_sha256(schema) == FROZEN_SCHEMAS[name], FROZEN


@pytest.mark.parametrize("name", sorted(FROZEN_MODEL_IO))
def test_model_io_types_are_frozen(name: str) -> None:
    schema = getattr(model_io, name).model_json_schema()
    assert canonical_sha256(schema) == FROZEN_MODEL_IO[name], FROZEN


def test_protocol_members_and_signatures_are_frozen() -> None:
    assert protocol_members() == FROZEN_PROTOCOLS, FROZEN


@pytest.mark.parametrize("where", sorted(FROZEN_NAMESPACES))
def test_contract_hash_namespaces_are_frozen(where: str) -> None:
    import importlib

    module, name = where.split(":")
    assert getattr(importlib.import_module(module), name) == FROZEN_NAMESPACES[where], FROZEN


def test_a_changed_schema_is_detected() -> None:
    """The pin is sensitive to content: one changed description fails it."""
    name = "limits.schema.json"
    schema = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    schema["description"] = str(schema.get("description", "")) + " (changed)"
    assert canonical_sha256(schema) != FROZEN_SCHEMAS[name]
