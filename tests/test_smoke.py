"""Fresh-clone checks: install, import, entry points, isolation."""

from __future__ import annotations

import json
import pkgutil
import socket
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import agent_harness

pytestmark = pytest.mark.smoke

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = ("langgraph", "langchain", "google.genai", "openai", "anthropic", "fastapi", "phoenix")
# Modules that exist to use an extra (A10); every other module imports without any of FORBIDDEN.
EXTRA_MODULES = {"agent_harness.adapters.tool_agent": ("langgraph", "langchain")}


def test_version_matches_pyproject() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert agent_harness.__version__ == project["version"]


def test_every_module_imports_without_agent_frameworks_or_model_sdks() -> None:
    """P3-R01: run in a fresh interpreter, so other tests cannot hide an import."""
    code = (
        "import importlib, json, pkgutil, sys, agent_harness as a\n"
        "names = [m.name for m in pkgutil.walk_packages(a.__path__, 'agent_harness.')]\n"
        f"skip = {sorted(EXTRA_MODULES)!r}\n"
        "[importlib.import_module(n) for n in names\n"
        " if not n.endswith('__main__') and n not in skip]\n"
        "print(json.dumps([names, sorted(sys.modules)]))"
    )
    out = subprocess.run(  # noqa: S603 - fixed argv, own interpreter
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    names, loaded = json.loads(out.stdout)
    assert len(names) > 10
    assert not [m for m in loaded if any(m == f or m.startswith(f + ".") for f in FORBIDDEN)]
    assert set(EXTRA_MODULES) <= set(names)


def test_extra_modules_import_only_their_own_extra() -> None:
    for module, allowed in EXTRA_MODULES.items():
        code = f"import json, sys, {module}\nprint(json.dumps(sorted(sys.modules)))"
        out = subprocess.run(  # noqa: S603 - fixed argv, own interpreter
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        others = [f for f in FORBIDDEN if f not in allowed]
        loaded = json.loads(out.stdout)
        assert not [m for m in loaded if any(m == f or m.startswith(f + ".") for f in others)]


def test_expected_subpackages_exist() -> None:
    found = {m.name for m in pkgutil.iter_modules(agent_harness.__path__) if m.ispkg}
    assert found == {
        "adapters",
        "attacks",
        "contracts",
        "defenses",
        "env",
        "faults",
        "llm",
        "recorder",
        "runner",
        "scorer",
        "stats",
    }


def test_dependencies_are_the_approved_core_only() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = {d.split(">")[0] for d in project["dependencies"]}
    assert names == {"pydantic", "pydantic-settings", "pyyaml", "typer"}
    # Extras are only those design section 3 approves, added by the step that needs them.
    extras = {
        name: {d.split(">")[0] for d in deps}
        for name, deps in project.get("optional-dependencies", {}).items()
    }
    assert extras == {"agents": {"langgraph"}, "gemini": {"google-genai", "tzdata"}}


def test_python_dash_m_runs() -> None:
    out = subprocess.run(
        [sys.executable, "-m", "agent_harness", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == f"agent-harness {agent_harness.__version__}"


def test_network_is_blocked_in_tests() -> None:
    with pytest.raises(RuntimeError, match="blocked"):
        socket.create_connection(("192.0.2.1", 443), timeout=1)  # RFC 5737 documentation address
    with pytest.raises(RuntimeError, match="blocked"), socket.socket() as s:
        s.connect(("192.0.2.1", 443))
    with pytest.raises(RuntimeError, match="blocked"):
        socket.getaddrinfo("example.com", 443)
