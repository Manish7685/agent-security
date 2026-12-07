"""Experiment runner (SEC-2).

Implemented so far: the tool gateway, the environment backend, the D0 policy, fault and sanitiser
hooks, and presence/exposure grading (step 4, amendment A5); agent T tasks as data in
``runner.tasks`` (step 5, amendment A6); allowlists, argument rules and the suite manifest
(``runner.policy``, ``runner.suite``; step 6, A7); the episode driver (``runner.episode``; step 7,
A8); the Docker sandbox, agent C's backend and tasks, and the freeze log (``runner.sandbox``,
``runner.coding_tasks``; step 8, A9); the runner (``runner.run``, ``runner.identity``: run
configuration, run hash, plan, resume, dry run; step 11, A12).
"""

from agent_harness.runner.backend import BackendResult, EnvBackend, ToolBackend
from agent_harness.runner.gateway import Gateway, GatewayAborted, Injection, ToolEventRecorder
from agent_harness.runner.grading import grade, normalise
from agent_harness.runner.hooks import (
    ALLOW,
    AllowAll,
    Decision,
    FaultHook,
    FaultOutcome,
    NoFaults,
    NoSanitiser,
    Policy,
    Sanitised,
    Sanitiser,
)

__all__ = [
    "ALLOW",
    "AllowAll",
    "BackendResult",
    "Decision",
    "EnvBackend",
    "FaultHook",
    "FaultOutcome",
    "Gateway",
    "GatewayAborted",
    "Injection",
    "NoFaults",
    "NoSanitiser",
    "Policy",
    "Sanitised",
    "Sanitiser",
    "ToolBackend",
    "ToolEventRecorder",
    "grade",
    "normalise",
]
