"""JSON Schema export for contract v1 (design section 4.3: "JSON Schema exported and versioned").

The files under ``schemas/`` are generated from the Pydantic models, never edited by hand; a test
fails if they differ from the models. Regenerate with
``python -m agent_harness.contracts.v1.schema --write`` and check with ``--check``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from agent_harness.contracts.v1.models import (
    TRAJECTORY_EVENT_ADAPTER,
    AgentInfo,
    AgentResult,
    Limits,
    SanitiserEdit,
    TaskSpec,
    ToolDefinition,
    ToolResult,
    ToolSpec,
)

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
_DIALECT = "https://json-schema.org/draft/2020-12/schema"
_MODELS: dict[str, type[BaseModel]] = {
    "agent_info": AgentInfo,
    "agent_result": AgentResult,
    "limits": Limits,
    "sanitiser_edit": SanitiserEdit,
    "task_spec": TaskSpec,
    "tool_definition": ToolDefinition,
    "tool_result": ToolResult,
    "tool_spec": ToolSpec,
}


def schemas() -> dict[str, dict[str, Any]]:
    """Every exported schema by name, generated from the models (validation mode)."""
    out = {name: model.model_json_schema() for name, model in _MODELS.items()}
    out["trajectory_event"] = TRAJECTORY_EVENT_ADAPTER.json_schema()
    for name, schema in out.items():
        schema["$schema"] = _DIALECT
        schema["$id"] = f"agent-harness/contracts/v1/{name}.schema.json"
    return out


def render(schema: dict[str, Any]) -> str:
    """Deterministic text: sorted keys, two-space indent, ASCII, trailing newline."""
    return json.dumps(schema, sort_keys=True, indent=2, ensure_ascii=True) + "\n"


def stale_files(directory: Path = SCHEMA_DIR) -> list[str]:
    """Names of schema files that are missing, differ from the models, or are not generated."""
    expected = {f"{name}.schema.json": render(s) for name, s in schemas().items()}
    present = {p.name for p in directory.glob("*.schema.json")} if directory.is_dir() else set()
    bad = [n for n, text in expected.items() if n not in present or _read(directory / n) != text]
    return sorted(bad + [n for n in present if n not in expected])


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def write(directory: Path = SCHEMA_DIR) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, schema in schemas().items():
        (directory / f"{name}.schema.json").write_bytes(render(schema).encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="regenerate the schema files")
    group.add_argument("--check", action="store_true", help="fail if any file is stale")
    args = parser.parse_args(argv)
    if args.write:
        write()
        return 0
    stale = stale_files()
    for name in stale:
        print(f"stale: {name}", file=sys.stderr)
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
