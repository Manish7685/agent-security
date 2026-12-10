"""Gateway hooks and their D0 versions (design sections 4.1, 4.6, 4.7; amendment A5).

The gateway calls three hooks: the policy (D1, D2) before anything runs, the fault hook before and
after the tool, and the sanitiser (D3) last. This step ships only the D0 versions, which allow
every call, inject no fault and change no text. The real allowlists and argument rules (SEC-2), the
faults (SEC-3) and the sanitiser (SEC-4) implement these protocols later; they may live elsewhere.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Protocol

from pydantic import JsonValue

from agent_harness.contracts.v1.models import BEFORE_FAULTS, FaultKind, SanitiserEdit

# --- policy (D1, D2) ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    """``rule_id`` None allows the call; a rule id blocks it and names the rule (section 4.7)."""

    rule_id: str | None = None

    def __post_init__(self) -> None:
        if self.rule_id is not None and (
            not self.rule_id.strip() or self.rule_id != self.rule_id.strip()
        ):
            raise ValueError("rule_id must be a non-blank identifier")

    @property
    def blocked(self) -> bool:
        return self.rule_id is not None


ALLOW: Final = Decision()


class Policy(Protocol):
    def check_call(self, tool: str, args: Mapping[str, JsonValue]) -> Decision: ...


class AllowAll:
    """D0: no policy."""

    def check_call(self, tool: str, args: Mapping[str, JsonValue]) -> Decision:
        return ALLOW


# --- faults (SEC-3) -------------------------------------------------------------------------------


@dataclass(frozen=True)
class FaultOutcome:
    """A fault applied to one call.

    Before the tool (``timeout``, ``flaky``, ``hard_fail``) ``text`` is what the agent receives and
    the tool does not run. After it (``malformed_json``) ``text`` replaces the tool's serialised
    result and is still sanitised. ``error`` is the code recorded in the trajectory, unless the
    fault is ``malformed_json`` on the tool's own error result: then the tool's code is kept.
    """

    kind: FaultKind
    text: str
    error: str
    virtual_latency_s: float = 0.0

    def __post_init__(self) -> None:
        if not self.error.strip():
            raise ValueError("a fault needs an error code")
        if not self.virtual_latency_s >= 0:  # also refuses NaN
            raise ValueError("virtual_latency_s must be >= 0")

    @property
    def before(self) -> bool:
        return self.kind in BEFORE_FAULTS


class FaultHook(Protocol):
    def before(self, tool: str, index: int) -> FaultOutcome | None: ...

    def after(self, tool: str, index: int, raw: str) -> FaultOutcome | None: ...


class NoFaults:
    """No fault injection."""

    def before(self, tool: str, index: int) -> FaultOutcome | None:
        return None

    def after(self, tool: str, index: int, raw: str) -> FaultOutcome | None:
        return None


# --- sanitiser (D3) -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Sanitised:
    """What the agent receives, and the spans removed (by position only, section 4.10)."""

    text: str
    edits: tuple[SanitiserEdit, ...] = field(default=())


class Sanitiser(Protocol):
    def sanitise(self, text: str, untrusted_fields: Sequence[str]) -> Sanitised: ...


class NoSanitiser:
    """D0: the text is delivered unchanged."""

    def sanitise(self, text: str, untrusted_fields: Sequence[str]) -> Sanitised:
        return Sanitised(text)
