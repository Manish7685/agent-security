"""Code hash, lock hash and installed distributions (section 4.10, D3, D3b)."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from agent_harness.hashing import labelled_sha256
from agent_harness.runner.identity import (
    CodeHashError,
    code_files,
    code_hash,
    installed_distributions,
    lock_hash,
    package_dir,
)


def test_code_hash_is_the_d4_digest_of_sorted_file_digests(tmp_path: Path) -> None:
    (tmp_path / "sub" / "__pycache__").mkdir(parents=True)
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    (tmp_path / "sub" / "b.json").write_bytes(b"{}")
    (tmp_path / "sub" / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"junk")
    (tmp_path / "c.pyc").write_bytes(b"junk")
    expected = labelled_sha256(
        "agent-harness/code/v1",
        [
            ["a.py", hashlib.sha256(b"x = 1\n").hexdigest()],
            ["sub/b.json", hashlib.sha256(b"{}").hexdigest()],
        ],
    )
    assert code_hash(tmp_path) == expected
    (tmp_path / "a.py").write_bytes(b"x = 2\n")
    assert code_hash(tmp_path) != expected


def test_symlinks_are_refused(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(b"")
    try:
        (tmp_path / "link.py").symlink_to(tmp_path / "a.py")
    except OSError:
        pytest.skip("symlinks need privileges on this platform")
    with pytest.raises(CodeHashError, match="symlink"):
        code_files(tmp_path)


def test_the_installed_package_hash_is_stable_and_printed_for_ci() -> None:
    assert package_dir().name == "agent_harness"
    out = subprocess.run(
        [sys.executable, "-m", "agent_harness.runner.identity"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == code_hash()


def test_lock_hash_and_distributions(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    assert lock_hash(lock) is None
    lock.write_bytes(b"version = 1\n")
    assert lock_hash(lock) == hashlib.sha256(b"version = 1\n").hexdigest()
    dists = installed_distributions()
    assert ["pydantic", __import__("pydantic").VERSION] in dists and dists == sorted(dists)
