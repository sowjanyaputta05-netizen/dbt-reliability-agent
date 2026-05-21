"""Immutable, append-only audit log.

Every meaningful state transition in the system flows through `log_event`.
We never expose update / delete helpers — the table is meant to be a tamper
evident ledger for compliance.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.orm import Session

from .models import AuditEvent


# Canonical action names used across the system. Keep stable for dashboards
# and downstream consumers.
class Actions:
    INCIDENT_CREATED = "incident.created"
    INCIDENT_UPDATED = "incident.updated"
    INCIDENT_RESOLVED = "incident.resolved"
    INCIDENT_ESCALATED = "incident.escalated"

    TRIAGE_RAN = "triage.ran"
    TRIAGE_FAILED = "triage.failed"

    BLAST_RADIUS_COMPUTED = "blast_radius.computed"

    PATCH_PROPOSED = "patch.proposed"
    PATCH_VALIDATED = "patch.validated"
    PATCH_REJECTED_UNSAFE = "patch.rejected_unsafe"

    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_GRANTED = "approval.granted"
    APPROVAL_DENIED = "approval.denied"

    PR_OPENED = "pr.opened"
    PR_FAILED = "pr.failed"

    SLACK_NOTIFIED = "slack.notified"
    SLACK_INTERACTION = "slack.interaction"


def log_event(
    session: Session,
    *,
    action: str,
    actor: str,
    incident_id: Optional[str] = None,
    payload: Optional[dict[str, Any]] = None,
    outcome: str = "ok",
    commit: bool = False,
) -> AuditEvent:
    """Insert an immutable audit event.

    Parameters
    ----------
    commit: if True, commit the session immediately. Otherwise the caller is
        responsible for committing (e.g. from inside ``session_scope``).
    """
    event = AuditEvent(
        action=action,
        actor=actor,
        incident_id=incident_id,
        payload=payload or {},
        outcome=outcome,
    )
    session.add(event)
    session.flush()
    if commit:
        session.commit()
    return event


def list_events(
    session: Session,
    *,
    incident_id: Optional[str] = None,
    limit: int = 200,
) -> list[AuditEvent]:
    q = session.query(AuditEvent)
    if incident_id:
        q = q.filter(AuditEvent.incident_id == incident_id)
    return q.order_by(AuditEvent.timestamp.desc()).limit(limit).all()
