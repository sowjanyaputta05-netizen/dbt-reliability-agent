"""Incident ingestion from dbt artifacts.

Parses ``manifest.json`` + ``run_results.json`` and creates one Incident per
failed node. The raw artifact node is preserved on the incident so downstream
agents have full context.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from .audit import Actions, log_event
from .models import Incident, IncidentStatus


# dbt statuses that we consider a "failure" worth opening an incident for.
FAIL_STATUSES = {"error", "fail", "runtime error"}


def load_json(path: str | Path) -> dict:
    with open(path, "r") as f:
        return json.load(f)


def _project_name(manifest: dict) -> Optional[str]:
    meta = manifest.get("metadata", {})
    return meta.get("project_name") or meta.get("project_id")


def _node_meta(manifest: dict, unique_id: str) -> dict:
    return manifest.get("nodes", {}).get(unique_id) or {}


def find_failed_results(run_results: dict) -> list[dict]:
    """Return the result entries with a failure-ish status."""
    out = []
    for r in run_results.get("results", []):
        status = (r.get("status") or "").lower()
        if status in FAIL_STATUSES:
            out.append(r)
    return out


def ingest_artifacts(
    session: Session,
    manifest: dict,
    run_results: dict,
    *,
    actor: str = "system",
) -> list[Incident]:
    """Create Incidents for every failed result. Returns the created list.

    Skips results whose ``unique_id`` already has an open incident for the
    same ``invocation_id``.
    """
    project = _project_name(manifest)
    invocation_id = (
        run_results.get("metadata", {}).get("invocation_id")
        or run_results.get("invocation_id")
    )

    failed = find_failed_results(run_results)
    created: list[Incident] = []

    for r in failed:
        unique_id = r.get("unique_id")
        if not unique_id:
            continue

        existing = (
            session.query(Incident)
            .filter(
                Incident.model_unique_id == unique_id,
                Incident.invocation_id == invocation_id,
            )
            .first()
        )
        if existing:
            continue

        node = _node_meta(manifest, unique_id)
        incident = Incident(
            dbt_project=project,
            dbt_run_id=invocation_id,
            invocation_id=invocation_id,
            model_unique_id=unique_id,
            model_name=node.get("name") or unique_id.split(".")[-1],
            resource_type=node.get("resource_type") or unique_id.split(".")[0],
            materialization=(node.get("config") or {}).get("materialized"),
            status=IncidentStatus.OPEN,
            failure_message=(r.get("message") or "").strip() or "(no message)",
            raw_artifact={
                "result": r,
                "node": {
                    k: node.get(k)
                    for k in (
                        "name",
                        "resource_type",
                        "package_name",
                        "path",
                        "original_file_path",
                        "config",
                        "depends_on",
                        "columns",
                    )
                    if k in node
                },
            },
        )
        session.add(incident)
        session.flush()

        log_event(
            session,
            action=Actions.INCIDENT_CREATED,
            actor=actor,
            incident_id=incident.id,
            payload={
                "model": incident.model_name,
                "unique_id": incident.model_unique_id,
                "status": r.get("status"),
                "message_preview": incident.failure_message[:200],
            },
        )
        created.append(incident)

    return created


def ingest_from_files(
    session: Session,
    manifest_path: str | Path,
    run_results_path: str | Path,
    **kwargs,
) -> list[Incident]:
    manifest = load_json(manifest_path)
    run_results = load_json(run_results_path)
    return ingest_artifacts(session, manifest, run_results, **kwargs)


def open_incidents(session: Session, limit: int = 100) -> Iterable[Incident]:
    return (
        session.query(Incident)
        .filter(Incident.status != IncidentStatus.RESOLVED)
        .order_by(Incident.created_at.desc())
        .limit(limit)
        .all()
    )
