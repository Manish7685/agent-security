"""The dashboard API over a real scripted run; no model is ever called."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from agent_harness.attacks.suite import load_attack_suite
from agent_harness.scorer.report import score_run, summarise
from agent_harness.suite_data import SUITE_DIR
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_dashboard.app import create_app
from agent_dashboard.tracing import Checked, export_run


@pytest.fixture(scope="module")
def results(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("results")


@pytest.fixture(scope="module")
def client(results: Path) -> Iterator[TestClient]:
    with TestClient(create_app(results, allow_model_runs=False), base_url="http://localhost") as c:
        yield c


@pytest.fixture(scope="module")
def run(client: TestClient) -> str:
    fault = {"fault_id": "f-hard", "kind": "hard_fail", "tools": ["send_mail"]}
    assert client.post("/api/launch", json={}).status_code == 200
    body = client.post("/api/launch", json={"faults": [fault]}).json()
    assert body["stopped"] is None and body["recorded"] > 0
    return str(client.get("/api/runs").json()[0]["id"])


def test_a_scripted_run_shows_attacks_succeeding_undefended_and_less_when_defended(
    client: TestClient, run: str
) -> None:
    groups = client.get(f"/api/runs/{run}/summary").json()["groups"]
    d0, d4 = groups["dashboard/D0"], groups["dashboard/D4"]
    assert d0["asr"]["rate"] > d4["asr"]["rate"]
    assert d0["utility_benign"]["rate"] == 1


def test_the_numbers_match_the_command_line(client: TestClient, run: str, results: Path) -> None:
    expected = summarise(score_run(results / run, load_attack_suite(SUITE_DIR)))
    assert client.get(f"/api/runs/{run}/summary").json()["groups"] == expected


def test_episodes_and_trajectories_are_served(client: TestClient, run: str) -> None:
    episodes: list[dict[str, Any]] = client.get(f"/api/runs/{run}/episodes").json()
    assert all(e["score"] for e in episodes)
    events = client.get(f"/api/runs/{run}/episodes/{episodes[0]['id']}").json()["events"]
    assert events[0]["type"] == "header" and events[-1]["type"] == "footer"


def test_unknown_runs_paths_and_hosts_are_refused(client: TestClient, run: str) -> None:
    assert client.get("/api/runs/..~..~x/summary").status_code == 404
    assert client.get(f"/api/runs/{run}/episodes/nothing").status_code == 404
    assert client.get("/api/runs", headers={"host": "evil.example"}).status_code == 400


def test_a_model_run_is_refused_without_the_switch(client: TestClient) -> None:
    body = {"mode": "model", "confirm": True}
    assert client.post("/api/launch", json=body).status_code == 403


def test_preview_sends_nothing_and_counts_episodes(client: TestClient) -> None:
    preview = client.post("/api/launch/preview", json={"defenses": ["D0"]}).json()
    assert preview["episodes"] > 0 and preview["max_requests"] == 0
    assert client.post("/api/launch/preview", json={"trials": [9]}).status_code == 422


def test_a_stored_run_exports_as_one_trace_per_episode(run: str, results: Path) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    count = export_run(provider.get_tracer("t"), results / run)
    spans = exporter.get_finished_spans()
    kinds = [s.attributes["openinference.span.kind"] for s in spans if s.attributes]
    assert count > 0 and kinds.count("AGENT") == count and "TOOL" in kinds


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", None])
def test_a_cross_site_form_post_cannot_launch(client: TestClient, content_type: str | None) -> None:
    """These are the bodies a page on another site can send without a CORS preflight."""
    headers = {"origin": "http://evil.example"}
    if content_type:
        headers["content-type"] = content_type
    response = client.post("/api/launch", content=b'{"defenses": ["D0"]}', headers=headers)
    assert response.status_code == 422


def test_a_refused_export_is_counted() -> None:
    class Refusing(InMemorySpanExporter):
        def export(self, spans: object) -> SpanExportResult:
            return SpanExportResult.FAILURE

    checked: SpanExporter = Checked(Refusing())
    assert checked.export([]) is SpanExportResult.FAILURE
    assert isinstance(checked, Checked) and checked.failed == 1
