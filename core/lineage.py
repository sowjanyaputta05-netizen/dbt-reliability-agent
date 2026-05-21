"""Lineage-aware blast radius engine.

dbt's manifest carries the full DAG (``child_map`` / ``parent_map`` and the
``depends_on`` lists on each node). We do a BFS from the failed node along
``child_map`` to enumerate every downstream model, exposure, and metric.

Severity is a rough function of the size + the resource types touched:
  * any impacted exposure       -> at least 'high'
  * any impacted metric         -> at least 'high'
  * >= 20 downstream models     -> 'critical'
  * >= 5 downstream models      -> 'high'
  * >= 1 downstream models      -> 'medium'
  * otherwise                   -> 'low'
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from .audit import Actions, log_event
from .models import BlastRadius, Incident


@dataclass
class BlastRadiusReport:
    root: str
    downstream_models: list[dict] = field(default_factory=list)
    impacted_exposures: list[dict] = field(default_factory=list)
    impacted_metrics: list[dict] = field(default_factory=list)
    depth: int = 0
    severity: str = "low"

    def summary(self) -> str:
        return (
            f"{len(self.downstream_models)} models, "
            f"{len(self.impacted_exposures)} exposures, "
            f"{len(self.impacted_metrics)} metrics "
            f"(severity={self.severity})"
        )


def _children_map(manifest: dict) -> dict[str, list[str]]:
    if "child_map" in manifest:
        return manifest["child_map"]
    # Fall back to building it from depends_on
    children: dict[str, list[str]] = {k: [] for k in manifest.get("nodes", {})}
    for unique_id, node in manifest.get("nodes", {}).items():
        for parent in (node.get("depends_on") or {}).get("nodes", []) or []:
            children.setdefault(parent, []).append(unique_id)
    return children


def _resource_type(unique_id: str) -> str:
    # unique_id like model.proj.name, exposure.proj.name, metric.proj.name, ...
    return unique_id.split(".", 1)[0] if "." in unique_id else "unknown"


def _node_info(manifest: dict, unique_id: str) -> Optional[dict]:
    for bucket in ("nodes", "exposures", "metrics", "sources"):
        if unique_id in (manifest.get(bucket) or {}):
            node = manifest[bucket][unique_id]
            return {
                "unique_id": unique_id,
                "name": node.get("name"),
                "resource_type": node.get("resource_type") or _resource_type(unique_id),
                "package": node.get("package_name"),
                "path": node.get("original_file_path") or node.get("path"),
            }
    return None


def compute_blast_radius(
    manifest: dict, root_unique_id: str
) -> BlastRadiusReport:
    """BFS from ``root_unique_id`` along child edges."""
    report = BlastRadiusReport(root=root_unique_id)
    children = _children_map(manifest)
    if root_unique_id not in children and not any(
        root_unique_id in v for v in children.values()
    ):
        return report

    seen: set[str] = set()
    queue: deque[tuple[str, int]] = deque([(root_unique_id, 0)])

    while queue:
        node_id, depth = queue.popleft()
        for child in children.get(node_id, []) or []:
            if child in seen:
                continue
            seen.add(child)
            report.depth = max(report.depth, depth + 1)

            info = _node_info(manifest, child) or {
                "unique_id": child,
                "resource_type": _resource_type(child),
            }
            rt = info["resource_type"]
            if rt == "exposure":
                report.impacted_exposures.append(info)
            elif rt == "metric":
                report.impacted_metrics.append(info)
            else:
                report.downstream_models.append(info)

            queue.append((child, depth + 1))

    # Severity
    if report.impacted_exposures or report.impacted_metrics:
        report.severity = "high"
    if len(report.downstream_models) >= 20:
        report.severity = "critical"
    elif len(report.downstream_models) >= 5 and report.severity == "low":
        report.severity = "high"
    elif len(report.downstream_models) >= 1 and report.severity == "low":
        report.severity = "medium"

    return report


def persist_blast_radius(
    session: Session,
    incident: Incident,
    report: BlastRadiusReport,
    *,
    actor: str = "system",
) -> BlastRadius:
    """Write (or overwrite) the BlastRadius row for an incident."""
    existing = (
        session.query(BlastRadius)
        .filter(BlastRadius.incident_id == incident.id)
        .first()
    )
    if existing is None:
        existing = BlastRadius(incident_id=incident.id)
        session.add(existing)

    existing.downstream_models = report.downstream_models
    existing.impacted_exposures = report.impacted_exposures
    existing.impacted_metrics = report.impacted_metrics
    existing.severity = report.severity
    existing.depth = report.depth
    session.flush()

    log_event(
        session,
        action=Actions.BLAST_RADIUS_COMPUTED,
        actor=actor,
        incident_id=incident.id,
        payload={
            "downstream_models": len(report.downstream_models),
            "exposures": len(report.impacted_exposures),
            "metrics": len(report.impacted_metrics),
            "severity": report.severity,
        },
    )
    return existing


def run_for_incident(
    session: Session,
    manifest: dict,
    incident: Incident,
    *,
    actor: str = "system",
) -> BlastRadius:
    report = compute_blast_radius(manifest, incident.model_unique_id)
    return persist_blast_radius(session, incident, report, actor=actor)
