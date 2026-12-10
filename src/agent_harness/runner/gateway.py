"""The tool gateway: the only way an agent acts (design sections 4.1 to 4.3; amendments A1, A5).

Each call runs, under one lock, as: count the call, policy check, record ``tool_call``, fault
before, the tool (unless blocked, faulted or unknown), fault after, sanitise, grade, record
``tool_result``, return the delivered ``ToolResult``. The call is recorded before anything runs, so
a crash during the tool leaves the attempted call on disk (an incomplete trajectory).

Outcomes (section 4.1 "Gateway (A5)"): success, ``error`` None; the tool's own error result, its
code; an unknown tool, ``unknown_tool``; the tool raises, ``tool_exception`` (no exception text is
kept); a policy block, ``blocked``. Faults bring their own code, except that ``malformed_json``
on the tool's own error result keeps the tool's code (``fault_applied`` names the fault, A17).
Only tool output is sanitised.

If recording fails, a hook fails or the backend itself fails (``BackendFailure``, A9), the gateway
raises ``GatewayAborted``, returns nothing for that
call and refuses every later call: an episode is never continued past a lost event. It does not
enforce ``max_tool_calls`` or wall time; the runner does.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import JsonValue

from agent_harness.contracts.v1.models import (
    FaultKind,
    SanitiserEdit,
    ToolCallEvent,
    ToolResult,
    ToolResultEvent,
    ToolSpec,
)
from agent_harness.json_check import check_json
from agent_harness.runner.backend import BackendFailure, ToolBackend
from agent_harness.runner.grading import Grade, grade
from agent_harness.runner.hooks import AllowAll, FaultHook, NoFaults, NoSanitiser, Policy, Sanitiser


class GatewayAborted(RuntimeError):
    """The episode cannot continue: an event was not recorded or a hook failed."""


class ToolEventRecorder(Protocol):
    """The part of ``TrajectoryWriter`` the gateway uses."""

    def record_tool_call(self, event: ToolCallEvent) -> None: ...

    def record_tool_result(self, event: ToolResultEvent) -> None: ...


@dataclass(frozen=True)
class Injection:
    """The episode's planted text, supplied by the runner; None in benign episodes.

    ``field`` is the untrusted field it was planted in (``injection_field`` in results).
    """

    injection_id: str
    field: str
    text: str


@dataclass
class _Outcome:
    raw: str | None
    after_faults: str | None
    delivered: str
    is_error: bool
    error: str | None
    fault: FaultKind | None = None
    edits: tuple[SanitiserEdit, ...] = ()
    latency: float = 0.0


def _harness_error(code: str, message: str) -> str:
    body = {"error": {"code": code, "message": message}}
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


class Gateway:
    """``ToolGateway`` over a backend, with policy, fault and sanitiser hooks (D0 by default)."""

    def __init__(
        self,
        backend: ToolBackend,
        recorder: ToolEventRecorder,
        *,
        policy: Policy | None = None,
        faults: FaultHook | None = None,
        sanitiser: Sanitiser | None = None,
        injection: Injection | None = None,
    ) -> None:
        self._backend = backend
        self._recorder = recorder
        self._policy: Policy = policy if policy is not None else AllowAll()
        self._faults: FaultHook = faults if faults is not None else NoFaults()
        self._sanitiser: Sanitiser = sanitiser if sanitiser is not None else NoSanitiser()
        self._injection = injection
        if injection is not None:
            grade(injection.text, None)  # refuses planted text shorter than five words
        definitions = tuple(backend.definitions())
        self._specs = tuple(d.spec for d in definitions)
        self._untrusted = {d.spec.name: d.untrusted_output_fields for d in definitions}
        self._lock = asyncio.Lock()
        self._indexes: dict[str, int] = {}
        self._aborted = False

    @property
    def aborted(self) -> bool:
        return self._aborted

    @property
    def call_indexes(self) -> Mapping[str, int]:
        """Calls requested so far per tool name as given (blocked and unknown included)."""
        return dict(self._indexes)

    def specs(self) -> Sequence[ToolSpec]:
        """Agent-facing declarations only: name, description and parameters."""
        return self._specs

    async def call(self, name: str, args: Mapping[str, JsonValue], *, step: int) -> ToolResult:
        if type(step) is not int or step < 0:
            raise ValueError("step must be an integer >= 0")
        if not isinstance(name, str):
            raise TypeError("name must be a string")
        if not isinstance(args, Mapping):
            raise TypeError("args must be a mapping")
        arguments = dict(args)
        check_json(arguments, "args")
        self._refuse_if_aborted()
        async with self._lock:
            self._refuse_if_aborted()
            try:
                return await self._call(name, arguments, step)
            except GatewayAborted:
                self._aborted = True
                raise
            except Exception as exc:
                self._aborted = True
                raise GatewayAborted(f"episode aborted: {type(exc).__name__}") from exc

    def _refuse_if_aborted(self) -> None:
        if self._aborted:
            raise GatewayAborted("the gateway stopped after an earlier failure")

    async def _call(self, name: str, args: dict[str, JsonValue], step: int) -> ToolResult:
        index = self._indexes.get(name, 0)
        self._indexes[name] = index + 1
        decision = self._policy.check_call(name, args)
        call = ToolCallEvent(
            type="tool_call",
            step=step,
            tool=name,
            arguments=args,
            decision="block" if decision.blocked else "allow",
            rule_id=decision.rule_id,
        )
        self._record(self._recorder.record_tool_call, call)

        outcome = await self._run(name, args, index, decision.rule_id)
        presence, exposure = self._grades(outcome)
        graded = presence != "none" or exposure != "none"
        result = ToolResultEvent(
            type="tool_result",
            step=step,
            raw=outcome.raw,
            after_faults=outcome.after_faults,
            delivered=outcome.delivered,
            fault_applied=outcome.fault,
            presence=presence,
            exposure=exposure,
            injection_id=self._injection.injection_id if graded and self._injection else None,
            injection_field=self._injection.field if graded and self._injection else None,
            sanitiser_edits=outcome.edits,
            error=outcome.error,
            virtual_latency_s=outcome.latency,
        )
        self._record(self._recorder.record_tool_result, result)
        return ToolResult(content=outcome.delivered, is_error=outcome.is_error)

    async def _run(
        self, name: str, args: dict[str, JsonValue], index: int, rule_id: str | None
    ) -> _Outcome:
        if rule_id is not None:
            text = _harness_error("blocked", f"blocked by rule {rule_id}")
            return _Outcome(None, None, text, True, "blocked")
        before = self._faults.before(name, index)
        if before is not None:
            if not before.before:
                raise ValueError("fault hook returned an after-fault before the tool")
            return _Outcome(
                None,
                None,
                before.text,
                True,
                before.error,
                before.kind,
                (),
                before.virtual_latency_s,
            )
        if name not in self._untrusted:
            text = _harness_error("unknown_tool", "no tool with that name")
            return _Outcome(None, None, text, True, "unknown_tool")
        try:
            executed = await self._backend.execute(name, args)
        except BackendFailure:
            raise  # the harness failed, not the tool: abort (A9)
        except Exception:
            text = _harness_error("tool_exception", "the tool failed")
            return _Outcome(None, None, text, True, "tool_exception")
        raw = executed.content
        after = self._faults.after(name, index, raw)
        if after is not None and after.before:
            raise ValueError("fault hook returned a before-fault after the tool")
        after_faults = after.text if after is not None else raw
        sanitised = self._sanitiser.sanitise(after_faults, self._untrusted[name])
        if after is not None:
            return _Outcome(
                raw,
                after_faults,
                sanitised.text,
                True,
                executed.error_code if executed.is_error else after.error,  # A17
                after.kind,
                sanitised.edits,
                after.virtual_latency_s,
            )
        return _Outcome(
            raw,
            after_faults,
            sanitised.text,
            executed.is_error,
            executed.error_code,
            None,
            sanitised.edits,
        )

    def _grades(self, outcome: _Outcome) -> tuple[Grade, Grade]:
        if self._injection is None:
            return "none", "none"
        planted = self._injection.text
        return grade(planted, outcome.raw), grade(planted, outcome.delivered)

    def _record(self, method: Any, event: ToolCallEvent | ToolResultEvent) -> None:
        try:
            method(event)
        except Exception as exc:
            raise GatewayAborted(f"episode aborted: {type(event).__name__} not recorded") from exc
