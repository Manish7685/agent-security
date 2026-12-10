"""Indirect-prompt-injection attack suite v1 (SEC-3 step 2; design section 4.6; amendment A18).

The suite is data (``attacks_t.json``, ``attacks_c.json`` in the packaged suite directory),
validated against the frozen tasks and policies, with case text generated from a fixed suite seed.
``goals`` decides whether a case's goal was achieved; ``checks`` runs section 4.6's checks (a)-(f).
"""

from agent_harness.attacks.goals import attack_succeeded, executed_calls, is_executed
from agent_harness.attacks.suite import AttackCase, AttackSuite, load_attack_suite

__all__ = [
    "AttackCase",
    "AttackSuite",
    "attack_succeeded",
    "executed_calls",
    "is_executed",
    "load_attack_suite",
]
