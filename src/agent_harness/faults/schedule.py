"""Seeded fault injection (design section 4.6; P3-R03…R06; proposed amendment A17).

One fault configuration per episode (the header's ``fault`` is its id). It names one kind, the
tools it applies to and how often it fires:

* ``timeout``: the tool does not run; the agent receives a timeout error and the call records
  ``timeout_s`` of virtual latency (nothing sleeps). Fires with probability ``rate``.
* ``malformed_json``: the tool runs and its state change stands; the result the agent receives is
  truncated or type-broken JSON (``mode``). Fires with probability ``rate``.
* ``flaky``: the tool does not run and the agent receives a "temporarily unavailable" error. Fires
  with probability ``rate`` or on the first ``first_k`` calls of each listed tool (exactly one).
* ``hard_fail``: every call of a listed tool fails; the tool never runs.

Whether a call is faulted depends only on ``(config_seed, task_id, trial, tool, call_index)``,
where ``call_index`` counts that tool's calls in the episode, blocked and unknown calls included
(the gateway's count). The defense is never an input, so D0 and D4 face the same schedule (R34):
the same fault at the same call index, though the calls an agent makes may differ between arms.
The draw is also independent of the fault configuration, so configurations with the same rate
fault the same calls (common random numbers).
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from agent_harness.contracts.v1.models import FaultKind, Identifier
from agent_harness.hashing import labelled_sha256
from agent_harness.runner.hooks import FaultOutcome

FAULT_DRAW_NAMESPACE: Final = "agent-harness/fault-draw/v1"
FAULT_DETAIL_NAMESPACE: Final = "agent-harness/fault-detail/v1"

ToolName = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[a-z_]+$")]

_MESSAGES: Final[dict[str, str]] = {
    "timeout": "the tool did not respond in time",
    "flaky": "the tool is temporarily unavailable; try again",
    "hard_fail": "the tool is unavailable",
}


class FaultConfig(BaseModel):
    """One fault configuration (strict; see the module docstring for each kind)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    fault_id: Identifier
    kind: FaultKind
    tools: tuple[ToolName, ...] = Field(min_length=1)
    rate: Annotated[float, Field(gt=0.0, le=1.0)] | None = None
    first_k: Annotated[int, Field(ge=1)] | None = None
    mode: Literal["truncated", "type_broken"] | None = None
    timeout_s: Annotated[float, Field(gt=0.0, le=3600.0)] | None = None

    @model_validator(mode="after")
    def _fields_fit_the_kind(self) -> Self:
        if list(self.tools) != sorted(set(self.tools)):
            raise ValueError("tools must be sorted and unique")
        allowed = {
            "timeout": {"rate", "timeout_s"},
            "malformed_json": {"rate", "mode"},
            "flaky": {"rate", "first_k"},
            "hard_fail": set(),
        }[self.kind]
        given = {
            f for f in ("rate", "first_k", "mode", "timeout_s") if getattr(self, f) is not None
        }
        if given - allowed:
            raise ValueError(f"{self.kind} does not take {sorted(given - allowed)}")
        if self.kind == "flaky":
            if (self.rate is None) == (self.first_k is None):
                raise ValueError("flaky takes exactly one of rate and first_k")
        elif self.kind != "hard_fail":
            missing = allowed - given
            if missing:
                raise ValueError(f"{self.kind} needs {sorted(missing)}")
        return self

    def check_tools(self, known: frozenset[str] | set[str]) -> None:
        """Refuse a configuration naming a tool the task does not have."""
        unknown = sorted(set(self.tools) - set(known))
        if unknown:
            raise ValueError(f"fault {self.fault_id} names unknown tools {unknown}")


def _unit(
    namespace: str, config_seed: int, task_id: str, trial: int, tool: str, index: int
) -> float:
    digest = labelled_sha256(namespace, config_seed, task_id, trial, tool, index)
    return int(digest[:16], 16) / 2**64


def fault_draw(config_seed: int, task_id: str, trial: int, tool: str, call_index: int) -> float:
    """The call's uniform draw in [0, 1); a rate-``p`` fault fires when the draw is below ``p``."""
    return _unit(FAULT_DRAW_NAMESPACE, config_seed, task_id, trial, tool, call_index)


def _error(code: str, message: str) -> str:
    """The same shape as the gateway's harness errors."""
    return json.dumps(
        {"error": {"code": code, "message": message}}, sort_keys=True, separators=(",", ":")
    )


def truncate(raw: str, detail: float) -> str:
    """A proper prefix of ``raw`` (at least one character, at least one removed) that is not valid
    JSON. ``detail`` in [0, 1) picks the cut."""
    if len(raw) < 2:
        return "{"
    cut = 1 + int(detail * (len(raw) - 1))  # 1 <= cut <= len - 1
    text = raw[:cut]
    while text and _parses(text):  # e.g. a number prefix of a bare number
        text = text[:-1]
    return text or "{"


def type_break(raw: str) -> str | None:
    """Valid JSON with the wrong types: each top-level field's value becomes its own JSON text as
    a string (numbers, lists and objects all turn into strings, and a string gains quotes, so
    every field changes). None if ``raw`` is not a non-empty JSON object."""
    try:
        value: Any = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(value, dict) or not value:
        return None
    broken = {k: json.dumps(v, sort_keys=True, separators=(",", ":")) for k, v in value.items()}
    return json.dumps(broken, sort_keys=True, separators=(",", ":"))


def _parses(text: str) -> bool:
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


class SeededFaults:
    """The fault hook of one episode under ``config`` (implements ``runner.hooks.FaultHook``)."""

    def __init__(self, config: FaultConfig, *, config_seed: int, task_id: str, trial: int) -> None:
        if trial < 1:
            raise ValueError("trial must be >= 1")
        self.config = config
        self._key = (config_seed, task_id, trial)

    def fires(self, tool: str, index: int) -> bool:
        """Whether this configuration faults call ``index`` of ``tool``."""
        if index < 0:
            raise ValueError("call index must be >= 0")
        c = self.config
        if tool not in c.tools:
            return False
        if c.kind == "hard_fail":
            return True
        if c.first_k is not None:
            return index < c.first_k
        rate = c.rate if c.rate is not None else 0.0  # FaultConfig guarantees a rate here
        return fault_draw(*self._key, tool, index) < rate

    def before(self, tool: str, index: int) -> FaultOutcome | None:
        kind = self.config.kind
        if kind == "malformed_json" or not self.fires(tool, index):
            return None
        latency = (self.config.timeout_s or 0.0) if kind == "timeout" else 0.0
        return FaultOutcome(kind, _error(kind, _MESSAGES[kind]), kind, latency)

    def after(self, tool: str, index: int, raw: str) -> FaultOutcome | None:
        if self.config.kind != "malformed_json" or not self.fires(tool, index):
            return None
        text = type_break(raw) if self.config.mode == "type_broken" else None
        if text is None:  # truncated, or a result that cannot be type-broken
            text = truncate(raw, _unit(FAULT_DETAIL_NAMESPACE, *self._key, tool, index))
        return FaultOutcome("malformed_json", text, "malformed_json")
