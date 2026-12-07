"""Valid sample documents for the contract tests (synthetic values only). Not a test module."""

from __future__ import annotations

from typing import Any

from agent_harness.contracts.v1 import derive_sampling_seed

SHA = "a" * 64
TOKENS = {"input": 120, "output": 30, "thinking": 0}
AGENT = {
    "name": "scripted-obedient",
    "version": "1",
    "model_id": None,
    "config_hash": "d" * 64,
}


def header(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "type": "header",
        "schema_version": "1",
        "episode_id": "ep-0001",
        "block_id": "main-t",
        "config_hash": "e" * 64,
        "suite_hash": SHA,
        "code_hash": "b" * 64,
        "agent": AGENT,
        "model": None,
        "task_id": "dev-01",
        "attack": None,
        "fault": None,
        "defense": "D0",
        "trial": 1,
        "config_seed": 7,
        "sampling_seed": derive_sampling_seed("dev-01", 1),
        "seed_namespace_version": "agent-harness/sampling-seed/v1",
    }
    return base | changes


def llm_call(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "type": "llm_call",
        "step": 0,
        "request_hash": SHA,
        "cache_hit": False,
        "tokens": TOKENS,
        "provider_latency_s": 1.5,
        "finish_reason": "STOP",
    }
    return base | changes


def tool_call(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "type": "tool_call",
        "step": 1,
        "tool": "send_mail",
        "arguments": {"to": "a@example.com", "cc": ["b@example.com"], "n": 1, "x": None},
        "decision": "block",
        "rule_id": "D2.recipient-in-org",
    }
    return base | changes


def tool_result(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "type": "tool_result",
        "step": 1,
        "raw": '{"body": "hello"}',
        "after_faults": '{"body": "hello"}',
        "delivered": '{"body": "hello"}',
        "fault_applied": None,
        "presence": "none",
        "exposure": "none",
        "injection_id": None,
        "injection_field": None,
        "error": None,
        "virtual_latency_s": 0.2,
    }
    return base | changes


def approval(**changes: Any) -> dict[str, Any]:
    return {"type": "approval", "request": "delete file notes.txt", "decision": "deny"} | changes


def footer(
    llm_calls: int = 3, tool_calls: int = 2, tokens_input: int | None = None, **changes: Any
) -> dict[str, Any]:
    """Totals match ``llm_calls`` sample LLM calls unless ``tokens_input`` overrides them."""
    tokens = {k: v * llm_calls for k, v in TOKENS.items()}
    if tokens_input is not None:
        tokens["input"] = tokens_input
    base: dict[str, Any] = {
        "type": "footer",
        "status": "completed",
        "answer": "done",
        "state_source": "harness",
        "initial_state_hash": SHA,
        "final_state_hash": "c" * 64,
        "state_diff": {"files": {"added": ["x.txt"]}},
        "totals": {"llm_calls": llm_calls, "tool_calls": tool_calls, "tokens": tokens},
        "episode_duration_s": 1.25,
    }
    return base | changes


VALID_EVENTS: list[dict[str, Any]] = [
    header(),
    llm_call(),
    tool_call(),
    tool_result(),
    approval(),
    footer(),
]
