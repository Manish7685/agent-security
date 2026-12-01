"""CLI behaviour through the real Typer app."""

from __future__ import annotations

import json
from importlib.metadata import entry_points
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agent_harness import __version__
from agent_harness.cli import app, main

ROOT = Path(__file__).resolve().parents[1]
FAKE = "fake-value-not-a-key"
runner = CliRunner()


def test_entry_point_is_registered() -> None:
    (entry,) = entry_points(group="console_scripts", name="agent-harness")
    assert entry.load() is main


def test_main_runs(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.argv", ["agent-harness", "--version"])
    with pytest.raises(SystemExit) as done:
        main()
    assert done.value.code == 0
    assert capsys.readouterr().out.strip() == f"agent-harness {__version__}"


def test_info_shows_settings_but_never_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEC_GEMINI_API_KEY", FAKE)
    result = runner.invoke(app, ["info"])
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["version"] == __version__
    assert set(data["settings"]) == {"log_level", "log_format"}
    assert FAKE not in result.output


def test_validate_ok() -> None:
    result = runner.invoke(app, ["config", "validate", str(ROOT / "experiments" / "example.yaml")])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["valid"] is True


def test_validate_failure_exits_1_without_traceback(tmp_path: Path) -> None:
    result = runner.invoke(app, ["config", "validate", str(tmp_path / "missing.yaml")])
    assert result.exit_code == 1
    assert "error: cannot read" in result.stderr
    assert "Traceback" not in result.output


def test_schema_forbids_unknown_keys() -> None:
    result = runner.invoke(app, ["config", "schema"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["additionalProperties"] is False


def test_bad_environment_exits_2_without_echoing_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEC_LOG_LEVEL", FAKE)
    result = runner.invoke(app, ["info"])
    assert result.exit_code == 2
    assert "SEC_LOG_LEVEL" in result.stderr
    assert FAKE not in result.output


def test_unknown_command_is_a_usage_error() -> None:
    assert runner.invoke(app, ["run"]).exit_code == 2
