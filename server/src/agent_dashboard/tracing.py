"""Export stored trajectories to Phoenix, or any OTLP collector (P3-R28, R29).

The export is after the fact: the harness records trajectories itself and needs no tracing service.
Trajectories carry durations but no per-event timestamps, so span times are laid end to end from
the model latencies and tool virtual latencies; their order is real, the gaps between them are not.

    python -m agent_dashboard.tracing results/<run> --endpoint http://localhost:6006/v1/traces
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agent_harness.recorder import read_trajectory
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Status, StatusCode, Tracer

KIND = "openinference.span.kind"
MINIMUM_NS = 1_000_000  # a span of no length is not drawn


def _ns(seconds: float | None) -> int:
    return max(MINIMUM_NS, int((seconds or 0.0) * 1e9))


def export_episode(tracer: Tracer, path: Path, start_ns: int) -> int:
    """One trace: an agent span over the episode and its calls. Returns where it ends."""
    read = read_trajectory(path)
    if read.header is None:
        return start_ns
    header = read.header
    root = tracer.start_span(
        header.episode_id,
        start_time=start_ns,
        attributes={
            KIND: "AGENT",
            "session.id": header.block_id,
            "metadata": json.dumps(
                {"defense": header.defense, "attack": header.attack, "fault": header.fault,
                 "model": header.model, "trial": header.trial}
            ),
        },
    )  # fmt: skip
    context = trace.set_span_in_context(root)
    now = start_ns
    pending: Any = None
    for event in read.events:
        if event.type == "llm_call":
            end = now + _ns(event.provider_latency_s)
            span = tracer.start_span(f"model call {event.step}", context=context, start_time=now)
            span.set_attributes(
                {
                    KIND: "LLM",
                    "llm.model_name": header.model or "scripted",
                    "llm.token_count.prompt": event.tokens.input,
                    "llm.token_count.completion": event.tokens.output,
                    "metadata": json.dumps({"cache_hit": event.cache_hit}),
                }
            )
            span.end(end_time=end)
            now = end
        elif event.type == "tool_call":
            pending = tracer.start_span(event.tool or "(empty)", context=context, start_time=now)
            pending.set_attributes(
                {
                    KIND: "TOOL",
                    "tool.name": event.tool,
                    "input.value": json.dumps(event.arguments),
                    "metadata": json.dumps({"decision": event.decision, "rule": event.rule_id}),
                }
            )
        elif event.type == "tool_result" and pending is not None:
            end = now + _ns(event.virtual_latency_s)
            pending.set_attribute("output.value", event.delivered)
            if event.error or event.fault_applied:
                pending.set_status(Status(StatusCode.ERROR, event.error or event.fault_applied))
            pending.end(end_time=end)
            now, pending = end, None
    if read.footer is not None:
        root.set_attribute("output.value", read.footer.answer or "")
        now = max(now, start_ns + _ns(read.footer.episode_duration_s))
    else:
        root.set_status(Status(StatusCode.ERROR, "interrupted episode"))
    root.end(end_time=now)
    return now


def export_run(tracer: Tracer, run_dir: Path) -> int:
    """Every recorded or failed attempt of a run; returns how many episodes were exported."""
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    now, count = time.time_ns(), 0
    for attempts in record["episodes"].values():
        path = run_dir / attempts[-1]["path"]
        if path.is_file():
            now = export_episode(tracer, path, now)
            count += 1
    return count


class Checked(SpanExporter):
    """Counts refused batches: the SDK only logs them, so a failed export would look done."""

    def __init__(self, inner: SpanExporter) -> None:
        self.inner = inner
        self.failed = 0

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        result = self.inner.export(spans)
        self.failed += result is not SpanExportResult.SUCCESS
        return result

    def shutdown(self) -> None:
        self.inner.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--endpoint", default="http://localhost:6006/v1/traces")
    args = parser.parse_args()
    provider = TracerProvider()
    exporter = Checked(OTLPSpanExporter(endpoint=args.endpoint))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    count = export_run(provider.get_tracer("agent-harness"), args.run_dir)
    provider.shutdown()
    if exporter.failed:
        raise SystemExit(f"export failed: {args.endpoint} refused {exporter.failed} batches")
    print(f"exported {count} episodes to {args.endpoint}")


if __name__ == "__main__":
    main()
