"""Dual-mode triage agent.

Two backends with a uniform interface:

* HeuristicTriage — deterministic regex/keyword classifier. Always available,
  zero dependencies, perfect for tests and reproducible runs.
* LLMTriage       — Anthropic Claude call that returns structured JSON
  (category, root cause, confidence, suggested actions). Falls back to
  heuristic if no API key or the call fails.

``triage_incident`` picks the backend based on ``TRIAGE_MODE`` env var.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session

from core.audit import Actions, log_event
from core.models import Incident, Triage, TriageCategory


@dataclass
class TriageResult:
    category: TriageCategory
    root_cause: str
    confidence: float
    suggested_actions: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    mode: str = "heuristic"


# --------------------------- Heuristic mode --------------------------- #


_HEURISTIC_RULES: list[tuple[TriageCategory, re.Pattern[str], str, float]] = [
    (
        TriageCategory.SCHEMA_DRIFT,
        re.compile(
            r"(column .* does not exist|invalid identifier|unknown column|"
            r"no such column|missing column|relation .* does not exist|"
            r"referenced column .* not found|binder error.*not found|"
            r"table .* does not exist)",
            re.IGNORECASE,
        ),
        "Upstream column/relation was renamed, dropped, or never existed.",
        0.85,
    ),
    (
        TriageCategory.NULL_VIOLATION,
        re.compile(r"(not_null|null value in column|nulls? found)", re.IGNORECASE),
        "A column that should never be NULL contained NULLs.",
        0.9,
    ),
    (
        TriageCategory.UNIQUE_VIOLATION,
        re.compile(
            r"(unique constraint|duplicate key|duplicates? on unique|"
            r"got\s+\d+\s+result.*expect|unique_\w+|duplicates? found)",
            re.IGNORECASE,
        ),
        "A uniqueness/dedup invariant was violated.",
        0.9,
    ),
    (
        TriageCategory.REFERENTIAL_INTEGRITY,
        re.compile(
            r"(relationships test|foreign key|orphan(ed)? rows?)", re.IGNORECASE
        ),
        "A relationships test failed — rows reference missing parents.",
        0.85,
    ),
    (
        TriageCategory.PERMISSION,
        re.compile(
            r"(permission denied|insufficient privileges|access denied|"
            r"not authorized)",
            re.IGNORECASE,
        ),
        "The dbt user lacks privileges on the target schema/table.",
        0.9,
    ),
    (
        TriageCategory.SYNTAX,
        re.compile(
            r"(syntax error|parse error|unexpected token|invalid sql)",
            re.IGNORECASE,
        ),
        "Compiled SQL has a syntax error.",
        0.95,
    ),
    (
        TriageCategory.TIMEOUT,
        re.compile(r"(timeout|timed out|deadline exceeded)", re.IGNORECASE),
        "Query exceeded the warehouse statement timeout.",
        0.8,
    ),
    (
        TriageCategory.RESOURCE,
        re.compile(
            r"(out of memory|disk full|no space left|quota|resource exhausted)",
            re.IGNORECASE,
        ),
        "Warehouse/runner ran out of resources.",
        0.8,
    ),
    (
        TriageCategory.UPSTREAM_FAILURE,
        re.compile(r"(skipped due to upstream|upstream failed|parent failed)", re.IGNORECASE),
        "A parent model failed; this node was skipped.",
        0.95,
    ),
    (
        TriageCategory.DATA_QUALITY,
        re.compile(r"(accepted_values|expression_is_true|dbt_utils\..*test)", re.IGNORECASE),
        "A data quality test failed.",
        0.8,
    ),
]


class HeuristicTriage:
    name = "heuristic"

    def classify(self, incident: Incident) -> TriageResult:
        msg = incident.failure_message or ""
        for category, pattern, default_root_cause, confidence in _HEURISTIC_RULES:
            m = pattern.search(msg)
            if m:
                return TriageResult(
                    category=category,
                    root_cause=default_root_cause,
                    confidence=confidence,
                    suggested_actions=self._actions_for(category),
                    evidence={"match": m.group(0)},
                    mode=self.name,
                )
        return TriageResult(
            category=TriageCategory.UNKNOWN,
            root_cause="No heuristic rule matched. Manual investigation needed.",
            confidence=0.2,
            suggested_actions=[
                "Inspect compiled SQL in target/compiled/",
                "Check upstream model freshness",
                "Run `dbt run --select <model> --debug`",
            ],
            evidence={"message_preview": msg[:300]},
            mode=self.name,
        )

    @staticmethod
    def _actions_for(category: TriageCategory) -> list[str]:
        return {
            TriageCategory.SCHEMA_DRIFT: [
                "Update column references in this model",
                "Check upstream schema changes since last successful run",
                "Add a `not_null`/`relationships` test to upstream",
            ],
            TriageCategory.NULL_VIOLATION: [
                "Add a COALESCE / filter upstream",
                "Decide whether the not_null contract still holds",
            ],
            TriageCategory.UNIQUE_VIOLATION: [
                "Wrap source in `select distinct` or aggregate by the unique key",
                "Add a `dbt_utils.deduplicate` step",
            ],
            TriageCategory.REFERENTIAL_INTEGRITY: [
                "Inner-join on the parent instead of left-join",
                "Backfill missing parent rows",
            ],
            TriageCategory.PERMISSION: [
                "Grant SELECT/INSERT on the target schema to the dbt role",
            ],
            TriageCategory.SYNTAX: [
                "Inspect compiled SQL under target/compiled/",
                "Look for unbalanced quotes/parens, missing commas",
            ],
            TriageCategory.TIMEOUT: [
                "Add incremental materialization",
                "Add a WHERE on the partition key",
            ],
            TriageCategory.RESOURCE: [
                "Switch to a larger warehouse or batch the load",
            ],
            TriageCategory.UPSTREAM_FAILURE: [
                "Resolve the parent incident first",
            ],
            TriageCategory.DATA_QUALITY: [
                "Inspect failing rows: `select * from {{ ref('...') }} where ...`",
            ],
        }.get(category, [])


# ----------------------------- LLM mode ------------------------------- #


_LLM_PROMPT = """You are a senior analytics engineer triaging a dbt failure.

Given the failure message and node metadata, classify the root cause.

Respond with a single JSON object, no prose, no markdown fences:
{{
  "category": "one of: schema_drift, null_violation, unique_violation,
    referential_integrity, upstream_failure, permission, syntax, timeout,
    resource, data_quality, unknown",
  "root_cause": "1-3 sentence plain English explanation",
  "confidence": 0.0 to 1.0,
  "suggested_actions": ["short bullet", "short bullet"],
  "evidence": {{"key": "value"}}
}}

Model: {model_name}  ({resource_type}, materialized={materialization})
Failure message:
\"\"\"
{failure_message}
\"\"\"

Node depends_on: {depends_on}
"""


class LLMTriage:
    name = "llm"

    def __init__(self, model: Optional[str] = None) -> None:
        self.model = model or os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5")
        self._client = None  # lazy import

    def _get_client(self):
        if self._client is None:
            from anthropic import Anthropic  # type: ignore

            self._client = Anthropic()
        return self._client

    def classify(self, incident: Incident) -> TriageResult:
        node = (incident.raw_artifact or {}).get("node") or {}
        depends_on = (node.get("depends_on") or {}).get("nodes", [])
        prompt = _LLM_PROMPT.format(
            model_name=incident.model_name,
            resource_type=incident.resource_type,
            materialization=incident.materialization,
            failure_message=(incident.failure_message or "")[:4000],
            depends_on=depends_on[:25],
        )

        try:
            client = self._get_client()
            msg = client.messages.create(
                model=self.model,
                max_tokens=512,
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(
                block.text for block in msg.content if getattr(block, "type", "") == "text"
            )
            data = _extract_json(text)
            category = TriageCategory(data.get("category", "unknown"))
            return TriageResult(
                category=category,
                root_cause=str(data.get("root_cause", ""))[:2000],
                confidence=float(data.get("confidence", 0.5)),
                suggested_actions=[str(a) for a in (data.get("suggested_actions") or [])][:6],
                evidence=dict(data.get("evidence") or {}),
                mode=self.name,
            )
        except Exception as exc:
            # Soft-fail to heuristic so the pipeline keeps moving.
            fallback = HeuristicTriage().classify(incident)
            fallback.evidence["llm_error"] = str(exc)[:300]
            fallback.mode = "heuristic_fallback"
            return fallback


def _extract_json(text: str) -> dict:
    """Best-effort JSON extraction from a possibly-prosey LLM response."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).rstrip("`").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if not m:
            raise
        return json.loads(m.group(0))


# --------------------------- Orchestration ---------------------------- #


def get_backend(mode: Optional[str] = None):
    mode = (mode or os.getenv("TRIAGE_MODE", "heuristic")).lower()
    if mode == "llm" and os.getenv("ANTHROPIC_API_KEY"):
        return LLMTriage()
    return HeuristicTriage()


def triage_incident(
    session: Session,
    incident: Incident,
    *,
    backend=None,
    actor: str = "system",
) -> Triage:
    backend = backend or get_backend()
    try:
        result = backend.classify(incident)
    except Exception as exc:
        log_event(
            session,
            action=Actions.TRIAGE_FAILED,
            actor=actor,
            incident_id=incident.id,
            payload={"error": str(exc)[:300], "mode": backend.name},
            outcome="error",
        )
        raise

    triage = Triage(
        incident_id=incident.id,
        mode=result.mode,
        category=result.category,
        root_cause=result.root_cause,
        confidence=result.confidence,
        evidence=result.evidence,
        suggested_actions=result.suggested_actions,
    )
    session.add(triage)
    session.flush()

    log_event(
        session,
        action=Actions.TRIAGE_RAN,
        actor=actor,
        incident_id=incident.id,
        payload={
            "mode": triage.mode,
            "category": triage.category.value,
            "confidence": triage.confidence,
        },
    )
    return triage
