"""What a run is made of: code hash, lock hash and installed distributions (section 4.10, D3, D3b).

* ``code_hash``: D4 of ``["agent-harness/code/v1", sorted [POSIX relative path, SHA-256]]`` over
  every regular file under the directory of the imported ``agent_harness``, excluding
  ``__pycache__/`` and ``*.py[cod]``; a symlink or special file is an error. Distribution metadata
  is outside the package directory, so it is excluded. CI checks that a wheel install gives the
  same digest as the checkout.
* ``lock_hash``: SHA-256 of the exact bytes of ``uv.lock``, or None when there is no lock file (such
  a run can never be a test run).
* ``installed_distributions``: sorted ``[name, version]`` of the environment, recorded at start
  and at every resume, not hashed (it differs by operating system).
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import stat
from pathlib import Path
from typing import Final

import agent_harness
from agent_harness.hashing import labelled_sha256

CODE_NAMESPACE: Final = "agent-harness/code/v1"


class CodeHashError(RuntimeError):
    """The package directory holds a symlink or a special file."""


def package_dir() -> Path:
    return Path(agent_harness.__file__).resolve().parent


def code_files(root: Path) -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if "__pycache__" in rel.parts:
            continue
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise CodeHashError(f"symlink in the package: {rel.as_posix()}")
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise CodeHashError(f"special file in the package: {rel.as_posix()}")
        if path.suffix in (".pyc", ".pyo", ".pyd"):
            continue
        files.append((rel.as_posix(), path))
    return files


def code_hash(root: Path | None = None) -> str:
    pairs = [
        [rel, hashlib.sha256(path.read_bytes()).hexdigest()]
        for rel, path in code_files(root or package_dir())
    ]
    return labelled_sha256(CODE_NAMESPACE, sorted(pairs))


def lock_hash(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def installed_distributions() -> list[list[str]]:
    found = {
        (str(d.metadata["Name"]).lower().replace("_", "-"), d.version)
        for d in importlib.metadata.distributions()
        if d.metadata["Name"]
    }
    return [list(pair) for pair in sorted(found)]


if __name__ == "__main__":  # used by CI to compare a wheel install with the checkout
    print(code_hash())
