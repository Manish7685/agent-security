"""Exported JSON Schema matches the models and is deterministic (design section 4.3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_harness.contracts.v1 import schema as schema_module
from agent_harness.contracts.v1.schema import SCHEMA_DIR, render, schemas, stale_files, write

EXPECTED = {
    "agent_info",
    "agent_result",
    "limits",
    "sanitiser_edit",
    "task_spec",
    "tool_definition",
    "tool_result",
    "tool_spec",
    "trajectory_event",
}


def test_committed_files_equal_the_models() -> None:
    """Fails if a model changed without regenerating, or a file was edited by hand."""
    assert stale_files() == []


def test_generation_is_deterministic(tmp_path: Path) -> None:
    write(tmp_path / "a")
    write(tmp_path / "b")
    for name in EXPECTED:
        a = (tmp_path / "a" / f"{name}.schema.json").read_bytes()
        assert a == (tmp_path / "b" / f"{name}.schema.json").read_bytes()
        assert a == (SCHEMA_DIR / f"{name}.schema.json").read_bytes()


def test_exported_names_and_metadata() -> None:
    out = schemas()
    assert set(out) == EXPECTED
    for name, s in out.items():
        assert s["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert s["$id"] == f"agent-harness/contracts/v1/{name}.schema.json"


def test_tool_spec_schema_has_only_agent_visible_fields() -> None:
    out = schemas()
    assert set(out["tool_spec"]["properties"]) == {"name", "description", "parameters"}
    assert "untrusted" not in json.dumps(out["tool_spec"])
    assert "untrusted_output_fields" in out["tool_definition"]["properties"]


def test_hash_patterns_are_exact_in_the_schema() -> None:
    p = schemas()["trajectory_event"]["$defs"]["HeaderEvent"]["properties"]
    for field in ("config_hash", "code_hash", "suite_hash"):
        assert p[field]["pattern"] == "^[0-9a-f]{64}$"
    agent = schemas()["trajectory_event"]["$defs"]["AgentInfo"]["properties"]
    assert agent["config_hash"]["pattern"] == "^[0-9a-f]{64}$"
    assert p["config_seed"]["exclusiveMaximum"] == 2**32


def test_stale_detection(tmp_path: Path) -> None:
    write(tmp_path)
    (tmp_path / "limits.schema.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "extra.schema.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "task_spec.schema.json").unlink()
    assert stale_files(tmp_path) == [
        "extra.schema.json",
        "limits.schema.json",
        "task_spec.schema.json",
    ]


def test_check_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert schema_module.main(["--check"]) == 0
    monkeypatch.setattr(schema_module, "SCHEMA_DIR", tmp_path)
    monkeypatch.setattr(schema_module, "stale_files", lambda: stale_files(tmp_path))
    assert schema_module.main(["--check"]) == 1


def test_render_is_canonical() -> None:
    text = render({"b": 1, "a": "é"})
    assert text == '{\n  "a": "\\u00e9",\n  "b": 1\n}\n'


def _event_defs() -> dict[str, Any]:
    s = schemas()["trajectory_event"]
    return {k: v for k, v in s["$defs"].items() if k.endswith("Event")}


def test_trajectory_union_is_discriminated_on_type() -> None:
    s = schemas()["trajectory_event"]
    mapping = s["discriminator"]["mapping"]
    assert set(mapping) == {"header", "llm_call", "tool_call", "tool_result", "approval", "footer"}
    assert len(s["oneOf"]) == 6


def test_every_event_forbids_extra_fields_and_lists_required_fields() -> None:
    defs = _event_defs()
    assert len(defs) == 6
    for d in defs.values():
        assert d["additionalProperties"] is False
        assert "type" in d["required"]  # finding 3: no default, so required in the schema
    header = defs["HeaderEvent"]
    assert {
        "block_id",
        "config_seed",
        "sampling_seed",
        "seed_namespace_version",
        "task_id",
        "trial",
    } <= set(header["required"])
    assert "seed" not in header["properties"]


def test_header_constraints_are_in_the_schema() -> None:
    p = _event_defs()["HeaderEvent"]["properties"]
    assert p["sampling_seed"]["minimum"] == 1
    assert p["sampling_seed"]["maximum"] == 2**31 - 1
    assert p["seed_namespace_version"]["const"] == "agent-harness/sampling-seed/v1"
    assert p["trial"]["minimum"] == 1
    assert p["config_seed"]["minimum"] == 0
    assert set(p["defense"]["enum"]) == {"D0", "D1", "D2", "D3", "D4", "DX"}
    same = {k: v for k, v in p["block_id"].items() if k != "title"}
    assert same == {k: v for k, v in p["episode_id"].items() if k != "title"}  # both Identifier
    assert (p["block_id"]["minLength"], p["block_id"]["maxLength"]) == (1, 256)


def test_footer_requires_episode_duration() -> None:
    footer = _event_defs()["FooterEvent"]
    assert "episode_duration_s" in footer["required"]
    assert footer["properties"]["episode_duration_s"]["type"] == "number"
    assert footer["properties"]["episode_duration_s"]["minimum"] == 0


def test_adapter_schemas() -> None:
    out = schemas()
    status = out["agent_result"]["properties"]["status"]["enum"]
    assert status == ["completed", "step_limit", "error", "refused", "awaiting_approval"]
    assert set(out["task_spec"]["required"]) == {"task_id", "instruction"}
    assert set(out["limits"]["required"]) == {"max_llm_calls", "max_tool_calls", "max_wall_time_s"}
    for name in EXPECTED - {"trajectory_event"}:
        assert out[name]["additionalProperties"] is False


def test_files_are_valid_json() -> None:
    for path in SCHEMA_DIR.glob("*.schema.json"):
        assert json.loads(path.read_text(encoding="utf-8"))
