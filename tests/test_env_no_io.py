"""Static check: nothing under ``env/`` can do network, file or subprocess I/O (section 8).

Parses every module under ``src/agent_harness/env`` and rejects I/O imports and built-in calls
that open files or run code. The runtime counterpart is the ``no_io`` fixture in
``test_env_tools.py``, which refuses sockets, processes and ``open`` during the tool tests.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import agent_harness.env

ENV_DIR = Path(agent_harness.env.__file__).parent
MODULES = sorted(ENV_DIR.rglob("*.py"))

FORBIDDEN_MODULES = {
    "asyncio",
    "ctypes",
    "ftplib",
    "glob",
    "http",
    "httpx",
    "importlib",
    "io",
    "multiprocessing",
    "os",
    "pathlib",
    "requests",
    "select",
    "shutil",
    "signal",
    "smtplib",
    "socket",
    "socketserver",
    "ssl",
    "subprocess",
    "sys",
    "tempfile",
    "threading",
    "time",
    "urllib",
    "webbrowser",
}
# Built-ins called by bare name, and any ``.open(...)`` method (Path.open, io.open, os.open).
FORBIDDEN_BUILTINS = {"open", "exec", "eval", "compile", "__import__", "input", "breakpoint"}


def violations(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            names = []
        found += [f"import {n}" for n in names if n.split(".")[0] in FORBIDDEN_MODULES]
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in FORBIDDEN_BUILTINS:
                found.append(f"call {func.id}()")
            elif isinstance(func, ast.Attribute) and func.attr == "open":
                found.append("call .open()")
    return found


def test_env_has_modules_to_check() -> None:
    assert {p.name for p in MODULES} >= {
        "__init__.py",
        "seeding.py",
        "snapshot.py",
        "state.py",
        "tools.py",
    }


@pytest.mark.parametrize("path", MODULES, ids=[p.name for p in MODULES])
def test_env_module_does_no_io(path: Path) -> None:
    assert violations(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "source",
    [
        "import socket",
        "import os.path",
        "from urllib.request import urlopen",
        "from http import client",
        "import subprocess as sp",
        "from pathlib import Path",
        "open('x')",
        "Path('x').open()",
        "eval('1')",
        "__import__('os')",
    ],
)
def test_the_checker_catches_each_kind(source: str) -> None:
    assert violations(source)


def test_the_checker_accepts_pure_code() -> None:
    assert violations("import json, re\nx = json.dumps({})\ny = re.compile('a')") == []
