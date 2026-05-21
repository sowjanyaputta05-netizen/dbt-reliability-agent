"""Slack interactivity webhook.

Slack POSTs a URL-encoded ``payload`` field containing a JSON envelope when a
user clicks Approve / Reject. We verify the signature, parse the actions,
and call the same approve/reject flow the REST API uses.
"""
from __future__ import annotations

import json
import os
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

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
from integrations.slack_client import verify_slack_signature

router = APIRouter(prefix="/slack", tags=["slack"])


@router.post("/interactions")
async def slack_interactions(
    request: Request,
    session: Session = Depends(get_session),
) -> dict:
    body = await request.body()
    timestamp = request.headers.get("X-Slack-Request-Timestamp", "")
    signature = request.headers.get("X-Slack-Signature", "")
    signing_secret = os.getenv("SLACK_SIGNING_SECRET")

    # In tests / local demo we allow unsigned requests when no secret is set.
    if signing_secret:
        if not verify_slack_signature(signing_secret, timestamp, body, signature):
            raise HTTPException(status_code=401, detail="invalid slack signature")

    form = parse_qs(body.decode("utf-8"))
    raw_payload = form.get("payload", [""])[0]
    try:
        payload = json.loads(raw_payload)
    except json.JSONDecodeError:
        raise HTTPException(400, "invalid slack payload")

    user = (payload.get("user") or {}).get("username", "slack-user")
    actions = payload.get("actions") or []
    if not actions:
        return {"ok": True, "ignored": "no actions"}

    action = actions[0]
    action_id = action.get("action_id")
    value = action.get("value") or ""
    parts = value.split(":")
    incident_id = parts[0] if parts else ""
    patch_id = parts[1] if len(parts) > 1 else None

    log_event(
        session,
        action=Actions.SLACK_INTERACTION,
        actor=user,
        incident_id=incident_id or None,
        payload={"action_id": action_id, "value": value},
    )
    session.commit()

    incident = session.get(Incident, incident_id) if incident_id else None
    if incident is None:
        return {"ok": False, "error": "unknown incident"}

    patch: Patch | None = None
    if patch_id:
        patch = next((p for p in incident.patches if p.id == patch_id), None)

    if action_id == "dra_approve":
        if not patch or patch.status != PatchStatus.VALIDATED:
            return {"ok": False, "error": "no validated patch"}
        approval = Approval(
            incident_id=incident.id,
            patch_id=patch.id,
            approver=user,
            channel=ApprovalChannel.SLACK,
            decision=ApprovalDecision.APPROVED,
        )
        session.add(approval)
        incident.status = IncidentStatus.APPROVED
        log_event(
            session,
            action=Actions.APPROVAL_GRANTED,
            actor=user,
            incident_id=incident.id,
            payload={"channel": "slack", "patch_id": patch.id},
        )
        session.commit()

        triages = sorted(incident.triages, key=lambda t: t.created_at, reverse=True)
        pr_res = open_pr(
            incident, triages[0] if triages else None, incident.blast_radius, patch
        )
        if pr_res.ok and not pr_res.dry_run:
            session.add(
                PullRequestRecord(
                    incident_id=incident.id,
                    patch_id=patch.id,
                    repo=os.getenv("GITHUB_REPO", ""),
                    number=pr_res.number or 0,
                    url=pr_res.url or "",
                    branch=pr_res.branch or "",
                )
            )
            incident.status = IncidentStatus.PR_OPENED
            patch.status = PatchStatus.APPLIED
            log_event(
                session,
                action=Actions.PR_OPENED,
                actor=user,
                incident_id=incident.id,
                payload={"url": pr_res.url, "number": pr_res.number},
            )
        session.commit()
        return {"ok": True, "approved": True, "pr": pr_res.to_dict()}

    if action_id == "dra_reject":
        approval = Approval(
            incident_id=incident.id,
            patch_id=patch.id if patch else None,
            approver=user,
            channel=ApprovalChannel.SLACK,
            decision=ApprovalDecision.REJECTED,
        )
        session.add(approval)
        if patch:
            patch.status = PatchStatus.REJECTED
        incident.status = IncidentStatus.REJECTED
        log_event(
            session,
            action=Actions.APPROVAL_DENIED,
            actor=user,
            incident_id=incident.id,
            payload={"channel": "slack"},
        )
        session.commit()
        return {"ok": True, "rejected": True}

    return {"ok": True, "ignored": action_id}
