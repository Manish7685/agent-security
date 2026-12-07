"""Experiment runner (SEC-2).

Implemented so far: the tool gateway, the environment backend, the D0 policy, fault and sanitiser
hooks, and presence/exposure grading (step 4, amendment A5); agent T tasks as data in
``runner.tasks`` (step 5, amendment A6). The runner loop itself (config hash, trials, resume,
limits) comes at step 11.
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
