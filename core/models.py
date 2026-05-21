"""SQLAlchemy ORM models for the dbt Reliability Agent.

Every meaningful state transition in the system is recorded in
`audit_event` for compliance and traceability. Approvals are first-class
objects so we always know *who* approved *what*, *when*, and *why*.
"""
from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.utcnow()


class Base(DeclarativeBase):
    pass


# ----------------------------- Enums --------------------------------- #


class IncidentStatus(str, enum.Enum):
    OPEN = "open"
    TRIAGED = "triaged"
    PROPOSED = "proposed"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    PR_OPENED = "pr_opened"
    RESOLVED = "resolved"
    ESCALATED = "escalated"


class TriageCategory(str, enum.Enum):
    SCHEMA_DRIFT = "schema_drift"
    NULL_VIOLATION = "null_violation"
    UNIQUE_VIOLATION = "unique_violation"
    REFERENTIAL_INTEGRITY = "referential_integrity"
    UPSTREAM_FAILURE = "upstream_failure"
    PERMISSION = "permission"
    SYNTAX = "syntax"
    TIMEOUT = "timeout"
    RESOURCE = "resource"
    DATA_QUALITY = "data_quality"
    UNKNOWN = "unknown"


class PatchStatus(str, enum.Enum):
    DRAFT = "draft"
    VALIDATED = "validated"
    UNSAFE = "unsafe"
    APPLIED = "applied"
    REJECTED = "rejected"


class ApprovalChannel(str, enum.Enum):
    API = "api"
    SLACK = "slack"
    DASHBOARD = "dashboard"
    CLI = "cli"


class ApprovalDecision(str, enum.Enum):
    APPROVED = "approved"
    REJECTED = "rejected"


# ----------------------------- Tables -------------------------------- #


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    # dbt context
    dbt_project: Mapped[Optional[str]] = mapped_column(String(255))
    dbt_run_id: Mapped[Optional[str]] = mapped_column(String(128), index=True)
    invocation_id: Mapped[Optional[str]] = mapped_column(String(128))
    model_unique_id: Mapped[str] = mapped_column(String(255), index=True)
    model_name: Mapped[str] = mapped_column(String(255), index=True)
    resource_type: Mapped[str] = mapped_column(String(64))  # model | test | snapshot
    materialization: Mapped[Optional[str]] = mapped_column(String(64))

    # Failure context
    status: Mapped[IncidentStatus] = mapped_column(
        Enum(IncidentStatus), default=IncidentStatus.OPEN, index=True
    )
    failure_message: Mapped[str] = mapped_column(Text)
    raw_artifact: Mapped[dict] = mapped_column(JSON, default=dict)

    # Relationships
    triages: Mapped[list["Triage"]] = relationship(
        back_populates="incident", cascade="all, delete-orphan"
    )
    patches: Mapped[list["Patch"]] = relationship(
        back_populates="incident", cascade="all, delete-orphan"
    )
    blast_radius: Mapped[Optional["BlastRadius"]] = relationship(
        back_populates="incident", uselist=False, cascade="all, delete-orphan"
    )
    approvals: Mapped[list["Approval"]] = relationship(
        back_populates="incident", cascade="all, delete-orphan"
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "dbt_project": self.dbt_project,
            "dbt_run_id": self.dbt_run_id,
            "model_unique_id": self.model_unique_id,
            "model_name": self.model_name,
            "resource_type": self.resource_type,
            "materialization": self.materialization,
            "status": self.status.value,
            "failure_message": self.failure_message,
        }


class Triage(Base):
    __tablename__ = "triages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    mode: Mapped[str] = mapped_column(String(16))  # 'llm' or 'heuristic'
    category: Mapped[TriageCategory] = mapped_column(Enum(TriageCategory))
    root_cause: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float)  # 0.0 - 1.0
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    suggested_actions: Mapped[list] = mapped_column(JSON, default=list)

    incident: Mapped[Incident] = relationship(back_populates="triages")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "incident_id": self.incident_id,
            "created_at": self.created_at.isoformat(),
            "mode": self.mode,
            "category": self.category.value,
            "root_cause": self.root_cause,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "suggested_actions": self.suggested_actions,
        }


class BlastRadius(Base):
    __tablename__ = "blast_radius"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(
        ForeignKey("incidents.id"), unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    downstream_models: Mapped[list] = mapped_column(JSON, default=list)
    impacted_exposures: Mapped[list] = mapped_column(JSON, default=list)
    impacted_metrics: Mapped[list] = mapped_column(JSON, default=list)
    severity: Mapped[str] = mapped_column(String(16), default="low")  # low/med/high/critical
    depth: Mapped[int] = mapped_column(Integer, default=0)

    incident: Mapped[Incident] = relationship(back_populates="blast_radius")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "incident_id": self.incident_id,
            "downstream_models": self.downstream_models,
            "impacted_exposures": self.impacted_exposures,
            "impacted_metrics": self.impacted_metrics,
            "severity": self.severity,
            "depth": self.depth,
        }


class Patch(Base):
    __tablename__ = "patches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    target_path: Mapped[str] = mapped_column(String(512))  # e.g. models/staging/x.sql
    description: Mapped[str] = mapped_column(Text)
    original_sql: Mapped[Optional[str]] = mapped_column(Text)
    proposed_sql: Mapped[str] = mapped_column(Text)
    diff: Mapped[Optional[str]] = mapped_column(Text)

    status: Mapped[PatchStatus] = mapped_column(Enum(PatchStatus), default=PatchStatus.DRAFT)
    safety_report: Mapped[dict] = mapped_column(JSON, default=dict)
    dbt_compile_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    dbt_test_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    validation_log: Mapped[Optional[str]] = mapped_column(Text)

    incident: Mapped[Incident] = relationship(back_populates="patches")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "incident_id": self.incident_id,
            "created_at": self.created_at.isoformat(),
            "target_path": self.target_path,
            "description": self.description,
            "original_sql": self.original_sql,
            "proposed_sql": self.proposed_sql,
            "diff": self.diff,
            "status": self.status.value,
            "safety_report": self.safety_report,
            "dbt_compile_ok": self.dbt_compile_ok,
            "dbt_test_ok": self.dbt_test_ok,
        }


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    patch_id: Mapped[Optional[str]] = mapped_column(ForeignKey("patches.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    approver: Mapped[str] = mapped_column(String(255))
    channel: Mapped[ApprovalChannel] = mapped_column(Enum(ApprovalChannel))
    decision: Mapped[ApprovalDecision] = mapped_column(Enum(ApprovalDecision))
    comment: Mapped[Optional[str]] = mapped_column(Text)

    incident: Mapped[Incident] = relationship(back_populates="approvals")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "incident_id": self.incident_id,
            "patch_id": self.patch_id,
            "created_at": self.created_at.isoformat(),
            "approver": self.approver,
            "channel": self.channel.value,
            "decision": self.decision.value,
            "comment": self.comment,
        }


class AuditEvent(Base):
    """Immutable. No updates, no deletes. Append-only."""

    __tablename__ = "audit_event"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)
    incident_id: Mapped[Optional[str]] = mapped_column(String(36), index=True)
    actor: Mapped[str] = mapped_column(String(255))  # 'system' | user email | bot name
    action: Mapped[str] = mapped_column(String(128), index=True)  # e.g. 'incident.created'
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    outcome: Mapped[str] = mapped_column(String(32), default="ok")  # ok|error|denied

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "timestamp": self.timestamp.isoformat(),
            "incident_id": self.incident_id,
            "actor": self.actor,
            "action": self.action,
            "payload": self.payload,
            "outcome": self.outcome,
        }


class PullRequestRecord(Base):
    __tablename__ = "pull_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    patch_id: Mapped[str] = mapped_column(ForeignKey("patches.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    repo: Mapped[str] = mapped_column(String(255))
    number: Mapped[int] = mapped_column(Integer)
    url: Mapped[str] = mapped_column(String(512))
    branch: Mapped[str] = mapped_column(String(255))
    state: Mapped[str] = mapped_column(String(32), default="open")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "incident_id": self.incident_id,
            "patch_id": self.patch_id,
            "repo": self.repo,
            "number": self.number,
            "url": self.url,
            "branch": self.branch,
            "state": self.state,
            "created_at": self.created_at.isoformat(),
        }
