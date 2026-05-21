"""Read-only audit endpoints."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from core.audit import list_events
from core.database import get_session

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("")
def get_audit(
    incident_id: Optional[str] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    session: Session = Depends(get_session),
) -> dict:
    rows = list_events(session, incident_id=incident_id, limit=limit)
    return {
        "count": len(rows),
        "events": [e.to_dict() for e in rows],
    }
