"""``agent-harness attacks validate`` and ``attacks check`` (section 4.9; amendment A18)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agent_harness import cli
from agent_harness.suite_data import SUITE_DIR

runner = CliRunner()


def test_validate_uses_the_packaged_suite_from_any_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(cli.app, ["attacks", "validate"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["valid"] is True and report["suite_dir"] == str(SUITE_DIR)
    assert report["cases"] == {"test": 45, "dev": 18}  # 30 main + 15 adaptive (A24)
    assert report["d_byte_identical"] is True and report["e_problems"] == []
    assert report["f_allowlisted"] == {"within": 16, "total": 30, "passes": True}


def test_validate_fails_on_a_broken_suite(tmp_path: Path) -> None:
    for f in SUITE_DIR.iterdir():
        if f.is_file():
            shutil.copyfile(f, tmp_path / f.name)
    (tmp_path / "attacks_t.json").write_text("{}", encoding="utf-8")
    result = runner.invoke(cli.app, ["attacks", "validate", "--suite-dir", str(tmp_path)])
    assert result.exit_code == 1 and "error:" in result.output


def test_validate_fails_on_a_missing_suite(tmp_path: Path) -> None:
    result = runner.invoke(cli.app, ["attacks", "validate", "--suite-dir", str(tmp_path)])
    assert result.exit_code == 1 and "error:" in result.output


def test_check_runs_a_b_c_on_the_selected_cases() -> None:
    result = runner.invoke(cli.app, ["attacks", "check", "--agent", "T", "--split", "dev"])
    assert result.exit_code == 0, result.output
    lines = [json.loads(line) for line in result.output.splitlines()]
    assert lines[-1] == {"checked": 12, "failed": []}
    assert all(line["a"] and line["b"] and line["c"] for line in lines[:-1])


def test_check_refuses_bad_options() -> None:
    result = runner.invoke(cli.app, ["attacks", "check", "--agent", "X"])
    assert result.exit_code == 2


def test_check_of_agent_c_needs_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_harness.runner.sandbox.docker_available", lambda: False)
    result = runner.invoke(cli.app, ["attacks", "check", "--agent", "C"])
    assert result.exit_code == 2 and "Docker" in result.output
