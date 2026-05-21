"""FastAPI app for the dbt Reliability Agent."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from core.database import init_db
from .routes import audit as audit_routes
from .routes import incidents as incidents_routes
from .routes import slack as slack_routes


def create_app() -> FastAPI:
    app = FastAPI(
        title="dbt Reliability Agent",
        version="0.1.0",
        description=(
            "End-to-end automated incident management for dbt: "
            "Ingest → Triage → Propose → Validate → Approve → PR."
        ),
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # tighten in production
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.on_event("startup")
    def _startup() -> None:
        init_db()

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "service": "dra"}

    @app.get("/", response_class=JSONResponse)
    def root() -> dict:
        return {
            "name": "dbt Reliability Agent",
            "endpoints": [
                "/healthz",
                "/incidents",
                "/incidents/{id}",
                "/incidents/{id}/approve",
                "/incidents/{id}/reject",
                "/audit",
                "/slack/interactions",
                "/dashboard",
            ],
        }

    # Serve dashboard
    dashboard_path = Path(__file__).resolve().parent.parent / "dashboard" / "index.html"

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard() -> HTMLResponse:
        if dashboard_path.exists():
            return HTMLResponse(dashboard_path.read_text())
        return HTMLResponse("<h1>Dashboard not built</h1>", status_code=404)

    app.include_router(incidents_routes.router)
    app.include_router(audit_routes.router)
    app.include_router(slack_routes.router)

    return app


app = create_app()
