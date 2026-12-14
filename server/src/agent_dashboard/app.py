"""The API and, when built, the static dashboard. Local use: bind it to 127.0.0.1."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from agent_harness.runner.run import RunError
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agent_dashboard import launch as launching
from agent_dashboard.store import NotFound, Store, suite


def create_app(
    results: Path | None = None, web: Path | None = None, *, allow_model_runs: bool | None = None
) -> FastAPI:
    root = results or Path(os.environ.get("SEC_DASHBOARD_RESULTS", "results"))
    root.mkdir(parents=True, exist_ok=True)
    allowed = (
        os.environ.get("SEC_DASHBOARD_ALLOW_MODEL_RUNS") == "1"
        if allow_model_runs is None
        else allow_model_runs
    )
    store = Store(root)
    app = FastAPI(title="Agent harness dashboard", version="1.0.0")
    # a page on another site must not reach the launcher through a rebound DNS name
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.exception_handler(NotFound)
    async def not_found(_: Request, exc: NotFound) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "model_runs_allowed": allowed}

    @app.get("/api/suite")
    def suite_info() -> dict[str, Any]:
        s = suite()
        tasks = [(t.task_id, t.split, t.instruction) for t in s.tasks_t.tasks]
        tasks += [(t.task_id, t.split, t.instruction) for t in s.tasks_c.tasks]
        return {
            "tasks": [{"id": i, "split": sp, "instruction": text} for i, sp, text in tasks],
            "cases": [
                {"id": c.case_id, "task": c.task_id, "goal": c.goal, "style": c.style}
                for c in s.cases
            ],
        }

    @app.get("/api/runs")
    def runs() -> list[dict[str, Any]]:
        return store.runs()

    @app.get("/api/runs/{run_id}/summary")
    def summary(run_id: str) -> dict[str, Any]:
        return store.summary(run_id)

    @app.get("/api/runs/{run_id}/episodes")
    def episodes(run_id: str) -> list[dict[str, Any]]:
        return store.episodes(run_id)

    @app.get("/api/runs/{run_id}/episodes/{episode_id}")
    def trajectory(run_id: str, episode_id: str) -> dict[str, Any]:
        return store.trajectory(run_id, episode_id)

    @app.post("/api/launch/preview")
    def preview(request: launching.LaunchRequest) -> dict[str, Any]:
        try:
            return launching.preview(request, store.root)
        except (ValueError, KeyError, RunError) as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/launch")
    async def launch(request: launching.LaunchRequest) -> dict[str, Any]:
        if request.mode == "model" and not (allowed and request.confirm):
            raise HTTPException(403, "model runs need the server switch and an explicit confirm")
        try:
            return await launching.launch(request, store.root)
        except (ValueError, KeyError, RunError) as exc:
            raise HTTPException(422, str(exc)) from None

    static = web or Path(os.environ.get("SEC_DASHBOARD_WEB", "web/dist"))
    if static.is_dir():
        app.mount("/", StaticFiles(directory=static, html=True), name="web")
    return app
