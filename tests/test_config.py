"""Configuration schema, loader and hash."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_harness.config import ConfigError, HarnessConfig, load_config

ROOT = Path(__file__).resolve().parents[1]
VALID = "schema_version: 1\nname: demo\nseed: 7\n"


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "c.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_example_file_is_valid() -> None:
    assert load_config(ROOT / "experiments" / "example.yaml").name == "example"


def test_hash_ignores_formatting_and_output_dir_but_not_settings(tmp_path: Path) -> None:
    base = load_config(write(tmp_path, VALID)).config_hash()
    reordered = "# comment\nseed: 7\nname: demo\noutput_dir: elsewhere\nschema_version: 1\n"
    assert load_config(write(tmp_path, reordered)).config_hash() == base
    assert load_config(write(tmp_path, VALID.replace("7", "8"))).config_hash() != base


def test_hash_is_stable_across_releases() -> None:
    """Pinned: an accidental change would orphan stored results."""
    assert HarnessConfig(schema_version=1, name="demo", seed=7).config_hash() == "f35fa8e93fd6"


def test_unknown_key_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="extra"):
        load_config(write(tmp_path, VALID + "extra: 1\n"))


def test_duplicate_key_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="duplicate key"):
        load_config(write(tmp_path, VALID + "seed: 8\n"))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "- a\n",
        "name: [unclosed\n",
        "? [a]\n: 1\n",
        VALID.replace("1", "2", 1),
        VALID.replace("7", "-1"),
        VALID.replace("7", "'7'"),
        VALID.replace("7", "true"),
        VALID.replace("7", str(2**32)),
        VALID.replace("demo", "../x"),
        VALID + "output_dir: ''\n",
        VALID + "output_dir: ../x\n",
        VALID + "output_dir: a/../../x\n",
        VALID + "output_dir: /tmp/x\n",
        VALID + "output_dir: 'C:\\x'\n",
        VALID + "output_dir: 'C:x'\n",
        VALID + "output_dir: '..\\x'\n",
        VALID + "output_dir: '\\\\host\\share'\n",
        VALID + "a: !!python/object/apply:os.getcwd []\n",
    ],
)
def test_invalid_files_are_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, text))


def test_missing_and_undecodable_files(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(bad)


def test_errors_do_not_echo_values(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as err:
        load_config(write(tmp_path, VALID.replace("7", "pasted-by-mistake")))
    assert "pasted-by-mistake" not in str(err.value)
    assert err.value.__cause__ is None
