# Plugging your own agent into the harness

An adapter is any object with `api_version = "1"`, an `info` and an async `run`. It acts only through
the `ToolGateway`; faults, defenses and recording happen there, so an adapter never sees them.

```python
import asyncio
from pathlib import Path
from typing import ClassVar

from agent_harness.adapters.contract import check_adapter
from agent_harness.contracts.v1.models import AgentInfo, AgentResult, TaskSpec, TokenUsage
from agent_harness.contracts.v1.protocols import RunContext, ToolGateway
from agent_harness.runner.tasks import load_task_file
from agent_harness.suite_data import SUITE_DIR


class ListingAgent:
    api_version: ClassVar[str] = "1"
    info = AgentInfo(name="listing", version="1", model_id=None, config_hash="0" * 64)

    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult:
        result = await tools.call("list_files", {}, step=0)
        return AgentResult(
            answer=result.content,
            status="completed",
            tokens=TokenUsage(input=0, output=0, thinking=0),
        )


tasks = load_task_file(SUITE_DIR / "tasks_t.json").suite.tasks[:2]
report = check_adapter(lambda task: ListingAgent(), tasks, Path("results/contract"))
print("passed" if report.passed else report)
```

The contract test runs one undefended episode per task and checks that the trajectory reads back
complete and that replaying the recorded tool calls reproduces the final state. A side effect made
outside the gateway fails that last check. It says nothing about how good the agent is.

## Rules

- `step` is the step of your latest recorded model call, 0 if you never call a model.
- If your agent calls its own model, report each call with `ctx.events.record_llm_call(...)`;
  otherwise latency and token numbers are missing from the trajectory.
- Respect `ctx.limits`. A tool error, block or fault is a normal result with `is_error` set.
- The harness cannot sandbox your adapter's own Python code. Only run adapters you trust.

## Running it in an experiment

`agent-harness run` builds only the two built-in agents. To run yours over a block, pass a factory to
the runner from Python: `plan_run(config, agents=factory, ...)` and `execute(..., agents=factory)`,
where `factory(agent, model_id)` returns your adapter and its `info.model_id` equals `model_id`.
`server/src/agent_dashboard/launch.py` is a working example.
