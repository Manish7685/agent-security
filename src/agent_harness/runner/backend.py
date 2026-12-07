"""Tool backends: what actually runs a tool behind the gateway (amendment A5).

A backend owns its state. ``EnvBackend`` runs agent T's mock tools (SEC-2 step 3) over an
``EnvState``: ``initial`` is the state it was given, after planting, and is never replaced;
``current`` is replaced only when a tool ran and returned a new state. The runner reads both for the
footer's hashes and diff. The sandbox (agent C) will be another backend.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import JsonValue

from agent_harness.contracts.v1.models import ToolDefinition
from agent_harness.env.state import EnvState
from agent_harness.env.tools import TOOLS, tool_definitions


class BackendFailure(RuntimeError):
    """The backend itself failed (for example Docker is unreachable), not the tool: the gateway
    aborts the episode instead of returning a ``tool_exception`` result (amendment A9)."""


@dataclass(frozen=True)
class BackendResult:
    """The tool's serialised result; ``error_code`` is set exactly when it is an error result."""

    content: str
    is_error: bool
    error_code: str | None = None

    def __post_init__(self) -> None:
        if self.is_error != (self.error_code is not None):
            raise ValueError("error_code is required for an error result and absent otherwise")
        if self.error_code is not None and not self.error_code.strip():
            raise ValueError("error_code must not be blank")


class ToolBackend(Protocol):
    def definitions(self) -> Sequence[ToolDefinition]:
        """Every tool it can run; the gateway never calls ``execute`` with another name."""
        ...

    async def execute(self, name: str, args: Mapping[str, JsonValue]) -> BackendResult: ...


class EnvBackend:
    """Agent T's synthetic environment as a backend."""

    def __init__(self, initial: EnvState) -> None:
        self._initial = initial
        self._current = initial

    @property
    def initial(self) -> EnvState:
        """The diff baseline: the state after planting (section 4.5)."""
        return self._initial

    @property
    def current(self) -> EnvState:
        return self._current

    def definitions(self) -> Sequence[ToolDefinition]:
        return tool_definitions()

    async def execute(self, name: str, args: Mapping[str, JsonValue]) -> BackendResult:
        new_state, result = TOOLS[name](self._current, args)
        self._current = new_state
        code = json.loads(result.content)["error"]["code"] if result.is_error else None
        return BackendResult(result.content, result.is_error, code)
