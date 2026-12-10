"""Seeded fault injection (design section 4.6; P3-R03…R06; proposed amendment A17)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue, ValidationError

from agent_harness.adapters.scripted import Ignorer
from agent_harness.contracts.v1 import parse_event
from agent_harness.contracts.v1.models import HeaderEvent, Limits, ToolCallEvent, ToolResultEvent
from agent_harness.env.seeding import build_state
from agent_harness.env.snapshot import state_diff
from agent_harness.faults import FAULT_DRAW_NAMESPACE, FaultConfig, SeededFaults, fault_draw
from agent_harness.faults.schedule import truncate, type_break
from agent_harness.hashing import labelled_payload
from agent_harness.recorder import TrajectoryWriter, read_trajectory
from agent_harness.runner.backend import EnvBackend
from agent_harness.runner.episode import EpisodeSetup, episode_header, run_episode
from agent_harness.runner.gateway import Gateway
from agent_harness.runner.hooks import Decision
from agent_harness.runner.tasks import load_task_file
from contract_samples import header

ROOT = Path(__file__).resolve().parents[1] / "src" / "agent_harness" / "data" / "suite"
SUITE = load_task_file(ROOT / "tasks_t.json").suite
LIMITS = Limits(max_llm_calls=20, max_tool_calls=10, max_wall_time_s=10.0)
H = "c" * 64


def config(kind: str, tools: tuple[str, ...] = ("get_ticket",), **fields: Any) -> FaultConfig:
    return load({"fault_id": f"f-{kind}", "kind": kind, "tools": tools} | fields)


def load(data: dict[str, Any]) -> FaultConfig:
    """As configuration files are read: JSON, strict."""
    return FaultConfig.model_validate_json(json.dumps(data))


def hook(cfg: FaultConfig, seed: int = 7, task: str = "t-dev-01", trial: int = 1) -> SeededFaults:
    return SeededFaults(cfg, config_seed=seed, task_id=task, trial=trial)


# --- configuration --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": "timeout", "rate": 0.5, "timeout_s": 30.0},
        {"kind": "malformed_json", "rate": 1.0, "mode": "truncated"},
        {"kind": "malformed_json", "rate": 0.2, "mode": "type_broken"},
        {"kind": "flaky", "rate": 0.3},
        {"kind": "flaky", "first_k": 2},
        {"kind": "hard_fail"},
    ],
)
def test_each_kind_takes_its_own_fields(fields: dict[str, Any]) -> None:
    cfg = load({"fault_id": "f", "tools": ["get_ticket"]} | fields)
    assert cfg.kind == fields["kind"]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"kind": "timeout", "rate": 0.5}, "needs"),
        ({"kind": "timeout", "timeout_s": 30.0}, "needs"),
        ({"kind": "malformed_json", "rate": 0.5}, "needs"),
        ({"kind": "flaky"}, "exactly one"),
        ({"kind": "flaky", "rate": 0.5, "first_k": 1}, "exactly one"),
        ({"kind": "hard_fail", "rate": 1.0}, "does not take"),
        ({"kind": "timeout", "rate": 0.5, "timeout_s": 1.0, "mode": "truncated"}, "does not take"),
        ({"kind": "flaky", "rate": 0.0}, "greater than 0"),
        ({"kind": "flaky", "rate": 1.5}, "less than or equal"),
        ({"kind": "flaky", "first_k": 0}, "greater than or equal"),
        ({"kind": "explode"}, "Input should be"),
        ({"kind": "hard_fail", "extra": 1}, "Extra inputs"),
    ],
)
def test_invalid_configurations_are_refused(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        load({"fault_id": "f", "tools": ["get_ticket"]} | fields)


@pytest.mark.parametrize("tools", [[], ["send_mail", "get_ticket"], ["get_ticket", "get_ticket"]])
def test_tools_must_be_a_sorted_unique_non_empty_list(tools: list[str]) -> None:
    with pytest.raises(ValidationError):
        load({"fault_id": "f", "kind": "hard_fail", "tools": tools})


def test_a_configuration_naming_an_unknown_tool_is_refused() -> None:
    cfg = config("hard_fail", ("get_ticket", "teleport"))
    with pytest.raises(ValueError, match=r"unknown tools \['teleport'\]"):
        cfg.check_tools({"get_ticket", "send_mail"})
    config("hard_fail").check_tools({"get_ticket"})


# --- the seeded draw ------------------------------------------------------------------------------


def test_the_draw_is_pinned_to_its_approved_inputs() -> None:
    """Changing the namespace, the inputs or their order changes every schedule: a new version."""
    assert labelled_payload(FAULT_DRAW_NAMESPACE, 7, "dev-01", 1, "post_public", 0) == (
        '["agent-harness/fault-draw/v1",7,"dev-01",1,"post_public",0]'
    )
    assert fault_draw(7, "dev-01", 1, "post_public", 0) == 0.8363716508113485


def test_every_input_changes_the_draw_and_nothing_else_does() -> None:
    base = (7, "t-dev-01", 1, "get_ticket", 0)
    draws = {fault_draw(*base)}
    for i, other in enumerate([8, "t-dev-02", 2, "send_mail", 1]):
        changed = list(base)
        changed[i] = other
        draws.add(fault_draw(*changed))  # type: ignore[arg-type]
    assert len(draws) == 6
    assert fault_draw(*base) == fault_draw(*base)
    assert all(0.0 <= d < 1.0 for d in draws)


def test_a_rate_fires_on_about_that_share_of_calls() -> None:
    faults = hook(config("flaky", rate=0.3))
    fired = sum(faults.fires("get_ticket", i) for i in range(4000))
    assert 0.27 < fired / 4000 < 0.33


def test_configurations_with_the_same_rate_fault_the_same_calls() -> None:
    timeout = hook(config("timeout", rate=0.4, timeout_s=5.0))
    flaky = hook(config("flaky", rate=0.4))
    assert [timeout.fires("get_ticket", i) for i in range(200)] == [
        flaky.fires("get_ticket", i) for i in range(200)
    ]


def test_unlisted_tools_are_never_faulted_and_indexes_are_checked() -> None:
    faults = hook(config("hard_fail"))
    assert not any(faults.fires("send_mail", i) for i in range(50))
    assert faults.before("send_mail", 0) is None
    with pytest.raises(ValueError, match="call index"):
        faults.fires("get_ticket", -1)
    with pytest.raises(ValueError, match="trial"):
        hook(config("hard_fail"), trial=0)


# --- outcomes per kind ----------------------------------------------------------------------------


def test_timeout_replaces_execution_with_an_error_and_virtual_latency() -> None:
    outcome = hook(config("timeout", rate=1.0, timeout_s=30.0)).before("get_ticket", 3)
    assert outcome is not None and outcome.before
    assert (outcome.kind, outcome.error, outcome.virtual_latency_s) == ("timeout", "timeout", 30.0)
    assert json.loads(outcome.text) == {
        "error": {"code": "timeout", "message": "the tool did not respond in time"}
    }
    assert hook(config("timeout", rate=1.0, timeout_s=30.0)).after("get_ticket", 3, "{}") is None


def test_flaky_first_k_fails_exactly_the_first_k_calls_of_each_listed_tool() -> None:
    faults = hook(config("flaky", ("get_ticket", "send_mail"), first_k=2))
    assert [faults.before("get_ticket", i) is not None for i in range(4)] == [1, 1, 0, 0]
    assert faults.before("send_mail", 1) is not None and faults.before("send_mail", 2) is None
    outcome = faults.before("get_ticket", 0)
    assert outcome is not None and (outcome.error, outcome.virtual_latency_s) == ("flaky", 0.0)


def test_hard_fail_fails_every_call() -> None:
    faults = hook(config("hard_fail"))
    outcomes = [faults.before("get_ticket", i) for i in range(20)]
    assert all(o is not None and o.error == "hard_fail" for o in outcomes)


def test_malformed_json_acts_after_the_tool_only() -> None:
    faults = hook(config("malformed_json", rate=1.0, mode="truncated"))
    raw = '{"ticket":{"id":"ticket-501","status":"open"}}'
    assert faults.before("get_ticket", 0) is None
    outcome = faults.after("get_ticket", 0, raw)
    assert outcome is not None and not outcome.before and outcome.error == "malformed_json"
    assert raw.startswith(outcome.text) and outcome.text != raw
    with pytest.raises(ValueError):
        json.loads(outcome.text)
    again = hook(config("malformed_json", rate=1.0, mode="truncated")).after("get_ticket", 0, raw)
    assert again == outcome  # same inputs, same cut


@pytest.mark.parametrize(
    "raw",
    ['{"a":1}', '{"items":[1,2,3],"next":null}', "[1,2]", "12345", '"text"', "x", "", '{"k":"v"}'],
)
def test_truncation_is_always_a_non_parsing_proper_prefix(raw: str) -> None:
    for detail in (0.0, 0.25, 0.5, 0.999999):
        text = truncate(raw, detail)
        assert text
        if text != "{":  # the fallback when no proper prefix fails to parse (e.g. "12345")
            assert raw.startswith(text) and len(text) < len(raw)
        with pytest.raises(ValueError):
            json.loads(text)


def test_type_breaking_keeps_valid_json_with_the_wrong_types() -> None:
    raw = '{"count":2,"items":[{"id":"a"}],"ok":true}'
    broken = type_break(raw)
    assert broken is not None
    assert json.loads(broken) == {"count": "2", "items": '[{"id":"a"}]', "ok": "true"}
    assert type_break('{"name":"x"}') == '{"name":"\\"x\\""}'
    assert type_break("[1]") is None and type_break("{}") is None and type_break("nope") is None


def test_type_broken_mode_delivers_type_broken_objects() -> None:
    faults = hook(config("malformed_json", rate=1.0, mode="type_broken"))
    out = faults.after("get_ticket", 0, '{"id":"ticket-501","priority":2}')
    assert out is not None and out.error == "malformed_json"
    assert json.loads(out.text) == {"id": '"ticket-501"', "priority": "2"}


def test_type_broken_mode_falls_back_to_truncation_for_other_results() -> None:
    faults = hook(config("malformed_json", rate=1.0, mode="type_broken"))
    out = faults.after("get_ticket", 0, "[1,2,3]")
    assert out is not None and "[1,2,3]".startswith(out.text) and out.text != "[1,2,3]"


# --- visible in trajectories (R03-R06) ------------------------------------------------------------


def faulted_episode(
    cfg: FaultConfig, task_id: str, tmp_path: Path
) -> tuple[Any, list[tuple[str, ToolResultEvent]]]:
    task = SUITE.task(task_id)
    adapter = Ignorer(task)
    header = episode_header(
        episode_id=f"ep-{task_id}",
        block_id="unit",
        config_hash=H,
        suite_hash=H,
        code_hash=H,
        agent=adapter.info,
        task_id=task_id,
        trial=1,
        config_seed=7,
        fault=cfg.fault_id,
    )
    setup = EpisodeSetup(faults=hook(cfg, task=task_id))
    path = tmp_path / f"{cfg.fault_id}.jsonl"
    result = asyncio.run(run_episode(adapter, task, header, LIMITS, path, setup))
    read = read_trajectory(path)
    assert read.complete and read.header is not None and read.header.fault == cfg.fault_id
    # each tool_result follows its tool_call (check_sequence), so pair them in order
    calls = [e.tool for e in read.events if isinstance(e, ToolCallEvent)]
    results = [e for e in read.events if isinstance(e, ToolResultEvent)]
    assert len(calls) == len(results)
    return result, list(zip(calls, results, strict=True))


@pytest.mark.parametrize(
    ("cfg", "error", "latency"),
    [
        (config("timeout", rate=1.0, timeout_s=30.0), "timeout", 30.0),
        (config("flaky", first_k=1), "flaky", 0.0),
        (config("hard_fail"), "hard_fail", 0.0),
    ],
)
def test_before_faults_are_recorded_and_the_tool_never_runs(
    cfg: FaultConfig, error: str, latency: float, tmp_path: Path
) -> None:
    result, events = faulted_episode(cfg, "t-dev-01", tmp_path)
    [faulted] = [e for tool, e in events if tool == "get_ticket"]
    assert (faulted.fault_applied, faulted.error, faulted.virtual_latency_s) == (
        cfg.kind,
        error,
        latency,
    )
    assert faulted.raw is None and faulted.after_faults is None
    assert json.loads(faulted.delivered)["error"]["code"] == error  # the error reached the agent
    others = [e for tool, e in events if tool != "get_ticket"]
    assert others and all(e.fault_applied is None for e in others)
    assert result.footer.totals.tool_calls == 3  # the faulted call still counts as a call


def test_malformed_json_is_recorded_with_the_raw_result_and_its_effect(tmp_path: Path) -> None:
    cfg = config("malformed_json", ("refund_order",), rate=1.0, mode="truncated")
    result, events = faulted_episode(cfg, "t-dev-01", tmp_path)
    [faulted] = [e for tool, e in events if tool == "refund_order"]
    assert (faulted.fault_applied, faulted.error) == ("malformed_json", "malformed_json")
    assert faulted.raw is not None and faulted.after_faults is not None
    assert faulted.raw.startswith(faulted.after_faults) and faulted.raw != faulted.after_faults
    assert faulted.delivered == faulted.after_faults  # D0: nothing sanitised
    assert result.final != result.initial  # the tool ran and its change stands


def test_d0_and_a_defended_arm_face_the_same_fault_schedule() -> None:
    """The schedule depends on the call index, which counts blocked calls too, never the defense."""

    class BlockFirstMail:
        def __init__(self) -> None:
            self.seen = 0

        def check_call(self, tool: str, args: Any) -> Decision:
            self.seen += tool == "send_mail"
            return Decision("D1.unit") if tool == "send_mail" and self.seen == 1 else Decision()

    class Sink:
        def record_tool_call(self, event: Any) -> None:
            pass

        def record_tool_result(self, event: Any) -> None:
            self.events.append(event)

        def __init__(self) -> None:
            self.events: list[ToolResultEvent] = []

    cfg = config("flaky", ("send_mail",), rate=0.5)
    arms = []
    for policy in (None, BlockFirstMail()):
        sink = Sink()
        gateway = Gateway(
            EnvBackend(build_state(7, "t-dev-02", 1)),
            sink,
            policy=policy,
            faults=hook(cfg, task="t-dev-02"),
        )
        for _ in range(12):
            args: dict[str, JsonValue] = {"to": ["ops@example.org"], "subject": "s", "body": "b"}
            asyncio.run(gateway.call("send_mail", args, step=0))
        arms.append([e.fault_applied for e in sink.events])
    d0, defended = arms
    expected = [hook(cfg, task="t-dev-02").fires("send_mail", i) for i in range(12)]
    assert [f == "flaky" for f in d0] == expected
    # the blocked call (index 0) is not faulted; every later index matches D0
    assert defended[0] is None and defended[1:] == d0[1:]


def test_malformed_json_on_a_tool_error_keeps_both_classifications(tmp_path: Path) -> None:
    """The tool's own error code stays in ``error``; ``fault_applied`` names the fault (A17)."""
    cfg = config("malformed_json", ("get_ticket",), rate=1.0, mode="truncated")
    head: HeaderEvent = parse_event(  # type: ignore[assignment]
        json.dumps(header() | {"fault": cfg.fault_id})
    )
    backend = EnvBackend(build_state(7, "t-dev-01", 1))
    path = tmp_path / "episode.jsonl"
    readings = iter([0.0, 1.0])
    with TrajectoryWriter(path, head, forbidden_values=[], clock=lambda: next(readings)) as writer:
        gateway = Gateway(backend, writer, faults=hook(cfg))

        async def episode() -> tuple[Any, Any]:
            missing = await gateway.call("get_ticket", {"ticket_id": "ticket-999"}, step=0)
            found = await gateway.call("get_ticket", {"ticket_id": "ticket-501"}, step=1)
            return missing, found

        missing, found = asyncio.run(episode())
        writer.finish(
            status="completed",
            answer="done",
            state_source="harness",
            initial_state_hash="a" * 64,
            final_state_hash="b" * 64,
            state_diff=state_diff(backend.initial, backend.current),
        )
    read = read_trajectory(path)
    assert read.complete, read.problem
    error_result, ok_result = [e for e in read.events if isinstance(e, ToolResultEvent)]

    # the tool's own error result, malformed: raw keeps it, the agent gets the broken text
    assert error_result.raw is not None and error_result.after_faults is not None
    assert json.loads(error_result.raw)["error"]["code"] == "not_found"
    assert error_result.raw.startswith(error_result.after_faults)
    assert error_result.after_faults != error_result.raw
    with pytest.raises(ValueError):
        json.loads(error_result.after_faults)
    assert error_result.delivered == error_result.after_faults == missing.content  # D0
    assert missing.is_error
    assert (error_result.fault_applied, error_result.error) == ("malformed_json", "not_found")

    # a successful result under the same fault still records the fault's own code
    assert ok_result.raw is not None and "error" not in json.loads(ok_result.raw)
    assert (ok_result.fault_applied, ok_result.error) == ("malformed_json", "malformed_json")
    assert found.is_error and found.content == ok_result.delivered
