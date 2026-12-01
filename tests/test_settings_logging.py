"""Environment settings, secret handling and logging."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_harness.logging_config import configure_logging
from agent_harness.settings import LogFormat, LogLevel, Secrets, Settings

FAKE = "fake-value-not-a-key"


def test_defaults() -> None:
    assert Settings() == Settings(log_level=LogLevel.INFO, log_format=LogFormat.TEXT)
    assert Secrets().gemini_api_key is None


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEC_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("SEC_LOG_FORMAT", "json")
    assert Settings().log_level is LogLevel.DEBUG
    assert Settings().log_format is LogFormat.JSON


def test_invalid_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEC_LOG_LEVEL", "LOUD")
    with pytest.raises(ValidationError):
        Settings()


def test_secret_is_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEC_GEMINI_API_KEY", FAKE)
    secrets = Secrets()
    assert secrets.gemini_api_key is not None
    assert secrets.gemini_api_key.get_secret_value() == FAKE
    for text in (repr(secrets), str(secrets), secrets.model_dump_json(), repr(Settings())):
        assert FAKE not in text


def test_dotenv_file_is_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text(
        f"SEC_GEMINI_API_KEY={FAKE}\nSEC_LOG_LEVEL=DEBUG\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    assert Secrets().gemini_api_key is None
    assert Settings().log_level is LogLevel.INFO


def capture(fmt: LogFormat, monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    stream = io.StringIO()
    monkeypatch.setattr("sys.stderr", stream)
    configure_logging(LogLevel.INFO, fmt)
    configure_logging(LogLevel.INFO, fmt)  # idempotent: no duplicate lines
    return stream


def test_json_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = capture(LogFormat.JSON, monkeypatch)
    log = logging.getLogger("agent_harness.test")
    log.debug("hidden")
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("failed %s", "x\ny")
    lines = stream.getvalue().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["message"] == "failed x\ny"
    assert entry["level"] == "ERROR"
    assert "ValueError: boom" in entry["exception"]
    assert entry["ts"].endswith("Z")


def test_text_logging_leaves_root_logger_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    root_handlers = list(logging.getLogger().handlers)
    stream = capture(LogFormat.TEXT, monkeypatch)
    logging.getLogger("agent_harness.test").info("hello")
    assert stream.getvalue().count("INFO agent_harness.test: hello") == 1
    assert logging.getLogger().handlers == root_handlers
