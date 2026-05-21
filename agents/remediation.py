"""Remediation engine — proposes concrete SQL patches for an incident.

For each triage category we know about, we generate a candidate patch. The
patch is then run through ``validator.safety`` (static checks) and
optionally ``validator.dbt_runner`` (compile + test). Nothing is *applied* —
patches sit in the DB awaiting human approval.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from core.audit import Actions, log_event
from core.models import Incident, Patch, PatchStatus, Triage, TriageCategory
from validator.safety import safety_check


@dataclass
class PatchProposal:
    target_path: str
    description: str
    original_sql: Optional[str]
    proposed_sql: str

    def unified_diff(self) -> str:
        a = (self.original_sql or "").splitlines(keepends=True)
        b = (self.proposed_sql or "").splitlines(keepends=True)
        return "".join(
            difflib.unified_diff(
                a,
                b,
                fromfile=f"a/{self.target_path}",
                tofile=f"b/{self.target_path}",
                n=3,
            )
        )


def _model_sql_path(incident: Incident, project_root: Optional[Path]) -> Optional[Path]:
    node = (incident.raw_artifact or {}).get("node") or {}
    rel = node.get("original_file_path") or node.get("path")
    if not rel or not project_root:
        return None
    p = Path(project_root) / rel
    return p if p.exists() else None


def _read_original_sql(path: Optional[Path]) -> Optional[str]:
    if path and path.exists():
        try:
            return path.read_text()
        except OSError:
            return None
    return None


# --------------------------- Patch builders --------------------------- #


def _patch_schema_drift(incident: Incident, original: Optional[str]) -> Optional[PatchProposal]:
    """If the failure mentions ``column "X" does not exist``, scaffold a
    rename hint: comment + COALESCE shim referencing the missing column.
    """
    msg = incident.failure_message or ""
    # Try multiple phrasings warehouses use for "missing column".
    column = None
    for pattern in (
        r"""column ["']?(\w+)["']? does not exist""",
        r"""referenced column ["']?(\w+)["']? not found""",
        r"""unknown column ["']?(\w+)["']?""",
        r"""no such column[: ]+["']?(\w+)["']?""",
    ):
        m = re.search(pattern, msg, re.IGNORECASE)
        if m:
            column = m.group(1)
            break

    body = original or _scaffold_model_body(incident)
    hint = (
        f"-- TODO[DRA]: column `{column}` no longer exists upstream. "
        f"Verify the rename and update references below.\n"
    ) if column else (
        "-- TODO[DRA]: schema drift detected. Review column references.\n"
    )

    if column and original and column in original:
        # Naive but useful: wrap the reference in a comment for the reviewer.
        patched = re.sub(
            rf"\b{re.escape(column)}\b",
            f"/* DRA: column missing upstream */ {column}",
            original,
            count=1,
        )
    else:
        patched = hint + body

    return PatchProposal(
        target_path=_target_path(incident),
        description=(
            "Schema drift: flag missing column for manual rename."
            + (f" Missing column: `{column}`." if column else "")
        ),
        original_sql=original,
        proposed_sql=patched,
    )


def _patch_null_violation(incident: Incident, original: Optional[str]) -> Optional[PatchProposal]:
    body = original or _scaffold_model_body(incident)
    hint = (
        "-- DRA: filter NULLs on the column under test. Replace `<col>` "
        "with the actual column name from the failing test.\n"
    )
    patched = (
        hint
        + body
        + "\n\n-- DRA suggestion (review before applying):\n"
        + "-- where <col> is not null\n"
    )
    return PatchProposal(
        target_path=_target_path(incident),
        description="Null violation: scaffold a NULL filter for the offending column.",
        original_sql=original,
        proposed_sql=patched,
    )


def _patch_unique_violation(incident: Incident, original: Optional[str]) -> Optional[PatchProposal]:
    body = original or _scaffold_model_body(incident)
    hint = (
        "-- DRA: uniqueness violated. Wrap the source in a dedup CTE. "
        "Replace `<unique_key>` with the failing test key.\n"
    )
    dedup = (
        "with __dra_dedup as (\n"
        "  select *, row_number() over (partition by <unique_key> order by 1) as __rn\n"
        "  from ({inner}) as __src\n"
        ")\n"
        "select * from __dra_dedup where __rn = 1\n"
    ).format(inner=(body.strip() or "select 1 as dummy"))
    return PatchProposal(
        target_path=_target_path(incident),
        description="Unique violation: scaffold a deduplicate-by-key CTE.",
        original_sql=original,
        proposed_sql=hint + dedup,
    )


def _patch_referential_integrity(
    incident: Incident, original: Optional[str]
) -> Optional[PatchProposal]:
    body = original or _scaffold_model_body(incident)
    hint = (
        "-- DRA: relationships test failed. Switch left join -> inner join "
        "or backfill the parent table.\n"
    )
    patched = re.sub(
        r"\bleft\s+join\b",
        "/* DRA: was left join */ inner join",
        body,
        count=1,
        flags=re.IGNORECASE,
    )
    if patched == body:
        patched = hint + body
    else:
        patched = hint + patched
    return PatchProposal(
        target_path=_target_path(incident),
        description="Referential integrity: convert first left join to inner join.",
        original_sql=original,
        proposed_sql=patched,
    )


def _patch_timeout(incident: Incident, original: Optional[str]) -> Optional[PatchProposal]:
    body = original or _scaffold_model_body(incident)
    hint = (
        "-- DRA: query timed out. Consider incremental materialization "
        "and a partition predicate.\n"
        "{{ config(materialized='incremental', unique_key='id') }}\n"
        "{% if is_incremental() %}\n"
        "  -- where updated_at > (select max(updated_at) from {{ this }})\n"
        "{% endif %}\n\n"
    )
    return PatchProposal(
        target_path=_target_path(incident),
        description="Timeout: scaffold incremental materialization.",
        original_sql=original,
        proposed_sql=hint + body,
    )


def _patch_data_quality(incident: Incident, original: Optional[str]) -> Optional[PatchProposal]:
    body = original or _scaffold_model_body(incident)
    hint = (
        "-- DRA: data quality test failed. Inspect failing rows and decide "
        "between (a) fixing data, (b) loosening the test, (c) quarantining.\n"
    )
    return PatchProposal(
        target_path=_target_path(incident),
        description="Data quality: annotate model pending decision on failing rows.",
        original_sql=original,
        proposed_sql=hint + body,
    )


def _patch_default(incident: Incident, original: Optional[str]) -> Optional[PatchProposal]:
    body = original or _scaffold_model_body(incident)
    hint = (
        "-- DRA: heuristic could not derive a concrete patch. "
        "Inspect the compiled SQL under `target/compiled/` and the failure "
        "message for next steps.\n"
    )
    return PatchProposal(
        target_path=_target_path(incident),
        description="Generic placeholder patch — human investigation required.",
        original_sql=original,
        proposed_sql=hint + body,
    )


_BUILDERS = {
    TriageCategory.SCHEMA_DRIFT: _patch_schema_drift,
    TriageCategory.NULL_VIOLATION: _patch_null_violation,
    TriageCategory.UNIQUE_VIOLATION: _patch_unique_violation,
    TriageCategory.REFERENTIAL_INTEGRITY: _patch_referential_integrity,
    TriageCategory.TIMEOUT: _patch_timeout,
    TriageCategory.DATA_QUALITY: _patch_data_quality,
}


def _scaffold_model_body(incident: Incident) -> str:
    return f"-- {incident.model_name}\nselect * from {{{{ ref('upstream') }}}}\n"


def _target_path(incident: Incident) -> str:
    node = (incident.raw_artifact or {}).get("node") or {}
    return (
        node.get("original_file_path")
        or node.get("path")
        or f"models/{incident.model_name}.sql"
    )


# ---------------------------- Public API ------------------------------ #


def propose_patches(
    session: Session,
    incident: Incident,
    triage: Triage,
    *,
    project_root: Optional[Path] = None,
    actor: str = "system",
) -> list[Patch]:
    """Generate + persist candidate patches for an incident.

    Each patch is persisted with a safety report. Unsafe patches are still
    stored (with status=UNSAFE) so reviewers can see why we rejected them.
    """
    sql_path = _model_sql_path(incident, project_root)
    original = _read_original_sql(sql_path)

    builder = _BUILDERS.get(triage.category, _patch_default)
    proposal = builder(incident, original)

    patches: list[Patch] = []
    if proposal is None:
        return patches

    report = safety_check(proposal.proposed_sql)
    patch = Patch(
        incident_id=incident.id,
        target_path=proposal.target_path,
        description=proposal.description,
        original_sql=proposal.original_sql,
        proposed_sql=proposal.proposed_sql,
        diff=proposal.unified_diff(),
        status=PatchStatus.VALIDATED if report["safe"] else PatchStatus.UNSAFE,
        safety_report=report,
    )
    session.add(patch)
    session.flush()
    patches.append(patch)

    log_event(
        session,
        action=Actions.PATCH_PROPOSED if report["safe"] else Actions.PATCH_REJECTED_UNSAFE,
        actor=actor,
        incident_id=incident.id,
        payload={
            "patch_id": patch.id,
            "category": triage.category.value,
            "safe": report["safe"],
            "issues": report.get("issues", []),
        },
        outcome="ok" if report["safe"] else "denied",
    )
    return patches
