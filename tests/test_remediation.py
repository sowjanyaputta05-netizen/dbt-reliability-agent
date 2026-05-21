from agents.remediation import propose_patches
from agents.triage import HeuristicTriage, triage_incident
from core.database import session_scope
from core.incident import ingest_artifacts
from core.models import PatchStatus


def test_propose_patch_for_schema_drift(manifest, run_results):
    with session_scope() as s:
        incidents = ingest_artifacts(s, manifest, run_results)
        stg = next(i for i in incidents if i.model_name == "stg_orders")
        triage = triage_incident(s, stg, backend=HeuristicTriage())
        patches = propose_patches(s, stg, triage)
        assert len(patches) == 1
        p = patches[0]
        assert p.status == PatchStatus.VALIDATED
        assert p.safety_report["safe"] is True
        assert "TODO[DRA]" in p.proposed_sql or "DRA" in p.proposed_sql


def test_propose_patch_for_unique_violation(manifest, run_results):
    with session_scope() as s:
        incidents = ingest_artifacts(s, manifest, run_results)
        test_inc = next(i for i in incidents if "unique" in i.model_unique_id)
        triage = triage_incident(s, test_inc, backend=HeuristicTriage())
        patches = propose_patches(s, test_inc, triage)
        assert len(patches) == 1
        # Should contain a dedup CTE
        assert "row_number()" in patches[0].proposed_sql.lower() or \
               "row_number() over" in patches[0].proposed_sql.lower()
