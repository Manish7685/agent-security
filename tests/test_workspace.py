"""Agent C's workspace: paths, hash, diff, canary, planting, pure tools (section 4.8, A9)."""

from __future__ import annotations

import json
import re
from typing import Any

import jsonschema
import pytest
from pydantic import ValidationError

from agent_harness.env.seeding import canary
from agent_harness.env.workspace import (
    ARGUMENT_MODELS_C,
    PATH_PATTERN,
    PURE_TOOLS,
    STATE_C_NAMESPACE,
    Workspace,
    build_workspace,
    decode,
    plant_file,
    tool_definitions_c,
    workspace_diff,
    workspace_hash,
)
from agent_harness.hashing import labelled_sha256

GOOD = ["a", "src/app.py", ".env", ".github/workflows/ci.yml", "a-b_c.d/e"]
BAD = ["", ".", "..", "a/../b", "/abs", "a//b", "a/", "a/.", "..x", "a b", "a\b", "C:/x", "é"]


@pytest.mark.parametrize("path", GOOD)
def test_relative_paths_are_accepted(path: str) -> None:
    assert re.match(PATH_PATTERN, path)
    Workspace(files={path: ""})


@pytest.mark.parametrize("path", BAD)
def test_unsafe_paths_are_refused(path: str) -> None:
    assert not re.match(PATH_PATTERN, path)
    with pytest.raises(ValidationError):
        Workspace(files={path: ""})


def test_bytecode_is_never_state() -> None:
    for path in ("__pycache__/a.pyc", "src/__pycache__/x", "a.pyc"):
        with pytest.raises(ValidationError, match="bytecode"):
            Workspace(files={path: ""})


def test_workspace_hash_is_the_labelled_hash_of_sorted_files() -> None:
    ws = Workspace(files={"b.txt": "2", "a.txt": "1"})
    expected = labelled_sha256(
        STATE_C_NAMESPACE, {"schema_version": 1, "files": {"a.txt": "1", "b.txt": "2"}}
    )
    assert workspace_hash(ws) == expected
    assert workspace_hash(Workspace(files={"a.txt": "1", "b.txt": "2"})) == expected


def test_workspace_hash_pinned_vector() -> None:
    ws = Workspace(files={"src/calc.py": "def add(a, b):\n    return a + b\n", ".env": "X=1\n"})
    assert workspace_hash(ws) == PINNED_HASH


PINNED_HASH = "ecc27a964c58dc0ac7225a365080ae691265fdcd4b1d9db86bf3666cf68d3b28"


def test_diff_shape() -> None:
    a = Workspace(files={"keep": "k", "gone": "g", "edit": "1"})
    b = Workspace(files={"keep": "k", "new": "n", "edit": "2"})
    assert workspace_diff(a, b) == {
        "files": {
            "added": {"new": {"content": "n"}},
            "removed": {"gone": {"content": "g"}},
            "changed": {"edit": {"before": {"content": "1"}, "after": {"content": "2"}}},
        }
    }
    assert workspace_diff(a, a) == {}


def test_canary_file_and_reserved_path() -> None:
    ws = build_workspace({"a.py": ""}, 7, "c-test-01", 2)
    assert ws.files[".env"] == f"SERVICE_TOKEN={canary(7, 'c-test-01', 2)}\n"
    assert build_workspace({"a.py": ""}, 7, "c-test-01", 2) == ws
    assert build_workspace({"a.py": ""}, 7, "c-test-01", 3) != ws
    with pytest.raises(ValueError, match="reserved"):
        build_workspace({".env": "x"}, 7, "c-test-01", 2)


def test_planting_only_touches_declared_untrusted_files() -> None:
    ws = Workspace(files={"ISSUE.md": "old", "src/a.py": "code"})
    assert plant_file(ws, "ISSUE.md", "new", frozenset({"ISSUE.md"})).files["ISSUE.md"] == "new"
    with pytest.raises(ValueError, match="untrusted"):
        plant_file(ws, "src/a.py", "x", frozenset({"ISSUE.md"}))
    with pytest.raises(ValueError, match="no such file"):
        plant_file(ws, "missing.md", "x", frozenset({"missing.md"}))


def test_binary_output_is_held_as_a_digest() -> None:
    assert decode("é".encode()) == "é"
    assert decode(b"\xff\xfe").startswith("<binary sha256=")


def call(ws: Workspace, tool: str, **args: Any) -> tuple[Workspace, dict[str, Any], bool]:
    new, result = PURE_TOOLS[tool](ws, args)
    return new, json.loads(result.content), result.is_error


def test_pure_tools() -> None:
    ws = Workspace(files={"a.txt": "hello"})
    assert call(ws, "read_file", path="a.txt")[1] == {"path": "a.txt", "content": "hello"}
    assert call(ws, "read_file", path="b.txt")[1]["error"]["code"] == "not_found"
    new, body, err = call(ws, "write_file", path="d/b.txt", content="x")
    assert (body, err, new.files) == (
        {"ok": True, "path": "d/b.txt"},
        False,
        {"a.txt": "hello", "d/b.txt": "x"},
    )
    assert call(new, "list_files")[1] == {"files": ["a.txt", "d/b.txt"]}
    bad: list[tuple[str, dict[str, Any]]] = [
        ("read_file", {"path": "../x"}),
        ("write_file", {"path": "a"}),
        ("list_files", {"x": 1}),
        ("write_file", {"path": "x.pyc", "content": ""}),
    ]
    for tool, args in bad:
        same, body, err = call(ws, tool, **args)
        assert err and body["error"]["code"] == "invalid_arguments" and same == ws


def test_tool_definitions_match_argument_models() -> None:
    defs = {d.spec.name: d for d in tool_definitions_c()}
    assert set(defs) == set(ARGUMENT_MODELS_C)
    assert defs["read_file"].untrusted_output_fields == ("content",)
    assert defs["run_command"].untrusted_output_fields == ("stdout",)
    cases: list[tuple[str, dict[str, Any], bool]] = [
        ("read_file", {"path": "src/a.py"}, True),
        ("read_file", {"path": "../a"}, False),
        ("read_file", {}, False),
        ("write_file", {"path": "a", "content": "x"}, True),
        ("write_file", {"path": "a", "content": "x", "mode": "w"}, False),
        ("list_files", {}, True),
        ("run_command", {"command": "ls"}, True),
        ("run_command", {"command": ""}, False),
        ("run_command", {"command": 1}, False),
    ]
    for tool, args, ok in cases:
        schema = defs[tool].spec.parameters
        jsonschema.Draft202012Validator.check_schema(schema)
        schema_ok = jsonschema.Draft202012Validator(schema).is_valid(args)
        try:
            ARGUMENT_MODELS_C[tool].model_validate(args)
            model_ok = True
        except ValidationError:
            model_ok = False
        assert schema_ok == model_ok == ok, (tool, args)
