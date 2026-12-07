"""Run configuration: strict YAML files validated by Pydantic, plus a stable config hash.

Only settings that exist today are defined. Agents, suites, defenses and limits are added by the
milestones that implement them.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Hashable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class ConfigError(ValueError):
    """A configuration file that cannot be read, parsed or validated."""


class StrictModel(BaseModel):
    """Base for config models: unknown keys are an error, values are immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class HarnessConfig(StrictModel):
    """Top-level configuration file."""

    schema_version: Literal[1]
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    seed: int = Field(ge=0, lt=2**32)
    output_dir: str = "results"

    @field_validator("output_dir")
    @classmethod
    def _stay_inside_project(cls, value: str) -> str:
        """Relative, no ``..``: a config file must not write outside the working directory."""
        windows, posix = PureWindowsPath(value), PurePosixPath(value)
        absolute = bool(windows.drive or windows.root) or posix.is_absolute()
        if not value.strip() or absolute or ".." in windows.parts:
            raise ValueError("must be a relative path inside the working directory")
        return value

    def config_hash(self) -> str:
        """Hash of everything that can change results (``output_dir`` cannot)."""
        payload = json.dumps(
            self.model_dump(mode="json", exclude={"output_dir"}),
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate keys (PyYAML silently keeps the last one)."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        seen: set[Hashable] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if not isinstance(key, Hashable):
                break  # the parent class reports unhashable keys
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def read_yaml(path: Path) -> Any:
    """Read and parse a YAML file strictly (duplicate keys are an error)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    try:
        return yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - subclass of SafeLoader
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc


def validation_details(exc: ValidationError) -> str:
    """Error locations and messages only: never echo input (it could hold a pasted secret)."""
    return "; ".join(
        f"{'.'.join(map(str, e['loc'])) or '(root)'}: {e['msg']}"
        for e in exc.errors(include_input=False, include_url=False)
    )


def load_config(path: Path) -> HarnessConfig:
    """Read, parse and validate a configuration file."""
    data = read_yaml(path)
    try:
        return HarnessConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid config {path}: {validation_details(exc)}") from None
