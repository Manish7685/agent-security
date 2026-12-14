"""``python -m agent_dashboard``: serve on 127.0.0.1 (``SEC_DASHBOARD_HOST`` in a container)."""

from __future__ import annotations

import os

import uvicorn

from agent_dashboard.app import create_app

uvicorn.run(
    create_app(),
    host=os.environ.get("SEC_DASHBOARD_HOST", "127.0.0.1"),
    port=int(os.environ.get("SEC_DASHBOARD_PORT", "8000")),
)
