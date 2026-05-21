"""Incident endpoints — list, get, approve, reject, similar."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agents.vector_store import IncidentVectorStore
from core.audit import Actions, log_event
from core.database import get_session
from core.models import (
    Approval,
    ApprovalChannel,
    ApprovalDecision,
    Incident,
    IncidentStatus,
    Patch,
    PatchStatus,
    PullRequestRecord,
)
from integrations.github_client import open_pr

router = APIRouter(prefix="/incidents", tags=["incidents"])


# ----------------------------- Schemas ----------------------------- #


class ApprovalIn(BaseModel):
    approver: str
    channel: ApprovalChannel = ApprovalChannel.API
    patch_id: Optional[str] = None
    comment: Optional[str] = None


# ----------------------------- Helpers ----------------------------- #


def _incident_payload(session: Session, incident: Incident) -> dict:
    triages = sorted(incident.triages, key=lambda t: t.created_at, reverse=True)
    patches = sorted(incident.patches, key=lambda p: p.created_at, reverse=True)
    approvals = sorted(incident.approvals, key=lambda a: a.created_at, reverse=True)
    pr_records = (
        session.query(PullRequestRecord)
        .filter(PullRequestRecord.incident_id == incident.id)
        .order_by(PullRequestRecord.created_at.desc())
        .all()
    )

    return {
        "incident": incident.to_dict(),
        "triage": triages[0].to_dict() if triages else None,
        "blast_radius": incident.blast_radius.to_dict() if incident.blast_radius else None,
        "patches": [p.to_dict() for p in patches],
        "approvals": [a.to_dict() for a in approvals],
        "pull_requests": [pr.to_dict() for pr in pr_records],
    }


def _pick_patch(incident: Incident, patch_id: Optional[str]) -> Optional[Patch]:
    if patch_id:
        return next((p for p in incident.patches if p.id == patch_id), None)
    safe = [p for p in incident.patches if p.status == PatchStatus.VALIDATED]
    return safe[0] if safe else None


# ----------------------------- Routes ------------------------------ #


@router.get("")
def list_incidents(
    status: Optional[IncidentStatus] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    session: Session = Depends(get_session),
) -> dict:
    q = session.query(Incident)
    if status is not None:
        q = q.filter(Incident.status == status)
    rows = q.order_by(Incident.created_at.desc()).limit(limit).all()
    return {
        "count": len(rows),
        "incidents": [_incident_payload(session, r) for r in rows],
    }


@router.get("/{incident_id}")
def get_incident(
    incident_id: str,
    session: Session = Depends(get_session),
) -> dict:
    incident = session.get(Incident, incident_id)
    if not incident:
        raise HTTPException(404, "incident not found")
    return _incident_payload(session, incident)


@router.get("/{incident_id}/similar")
def similar_incidents(
    incident_id: str,
    k: int = Query(default=5, ge=1, le=20),
    session: Session = Depends(get_session),
) -> dict:
    incident = session.get(Incident, incident_id)
    if not incident:
        raise HTTPException(404, "incident not found")

    store = IncidentVectorStore()
    query_text = (
        f"Model: {incident.model_name}\nFailure: {incident.failure_message}"
    )
    matches = store.query(query_text, k=k)
    return {
        "backend": store.backend,
        "matches": [
            {
                "incident_id": m.incident_id,
                "score": m.score,
                "metadata": m.metadata,
            }
            for m in matches
            if m.incident_id != incident.id
        ],
    }


@router.post("/{incident_id}/approve")
def approve_incident(
    incident_id: str,
    body: ApprovalIn,
    session: Session = Depends(get_session),
) -> dict:
    incident = session.get(Incident, incident_id)
    if not incident:
        raise HTTPException(404, "incident not found")

    patch = _pick_patch(incident, body.patch_id)
    if not patch:
        raise HTTPException(400, "no patch available to approve")
    if patch.status != PatchStatus.VALIDATED:
        raise HTTPException(400, f"patch status {patch.status.value} not approvable")

    approval = Approval(
        incident_id=incident.id,
        patch_id=patch.id,
        approver=body.approver,
        channel=body.channel,
        decision=ApprovalDecision.APPROVED,
        comment=body.comment,
    )
    session.add(approval)

    incident.status = IncidentStatus.APPROVED
    log_event(
        session,
        action=Actions.APPROVAL_GRANTED,
        actor=body.approver,
        incident_id=incident.id,
        payload={
            "patch_id": patch.id,
            "channel": body.channel.value,
            "comment": body.comment,
        },
    )
    session.commit()

    # Open PR (dry-run if GitHub creds are missing).
    triage = sorted(incident.triages, key=lambda t: t.created_at, reverse=True)
    pr_res = open_pr(
        incident,
        triage[0] if triage else None,
        incident.blast_radius,
        patch,
    )

    if pr_res.ok and not pr_res.dry_run:
        record = PullRequestRecord(
            incident_id=incident.id,
            patch_id=patch.id,
            repo=__import__("os").getenv("GITHUB_REPO", ""),
            number=pr_res.number or 0,
            url=pr_res.url or "",
            branch=pr_res.branch or "",
            state="open",
        )
        session.add(record)
        incident.status = IncidentStatus.PR_OPENED
        patch.status = PatchStatus.APPLIED
        log_event(
            session,
            action=Actions.PR_OPENED,
            actor=body.approver,
            incident_id=incident.id,
            payload={"url": pr_res.url, "number": pr_res.number, "branch": pr_res.branch},
        )
    elif not pr_res.ok:
        log_event(
            session,
            action=Actions.PR_FAILED,
            actor=body.approver,
            incident_id=incident.id,
            payload={"error": pr_res.error, "branch": pr_res.branch},
            outcome="error",
        )
    session.commit()

    return {
        "approval": approval.to_dict(),
        "pr": pr_res.to_dict(),
        "incident_status": incident.status.value,
    }


@router.post("/{incident_id}/reject")
def reject_incident(
    incident_id: str,
    body: ApprovalIn,
    session: Session = Depends(get_session),
) -> dict:
    incident = session.get(Incident, incident_id)
    if not incident:
        raise HTTPException(404, "incident not found")

    patch = _pick_patch(incident, body.patch_id)

    approval = Approval(
        incident_id=incident.id,
        patch_id=patch.id if patch else None,
        approver=body.approver,
        channel=body.channel,
        decision=ApprovalDecision.REJECTED,
        comment=body.comment,
    )
    session.add(approval)

    if patch:
        patch.status = PatchStatus.REJECTED
    incident.status = IncidentStatus.REJECTED

    log_event(
        session,
        action=Actions.APPROVAL_DENIED,
        actor=body.approver,
        incident_id=incident.id,
        payload={
            "patch_id": patch.id if patch else None,
            "channel": body.channel.value,
            "comment": body.comment,
        },
    )
    session.commit()
    return {"approval": approval.to_dict(), "incident_status": incident.status.value}
